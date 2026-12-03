#!/usr/bin/env python3
"""Measure actual fractional-rate pictures and audio against generated sources.

No browser, existing project, network, recognizer or customer media is used.
The generated signals and this test source use the repository MIT license.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from magic_transcript_editor import domain, media
from tests.test_media_formats import coded_video, coded_audio, ffmpeg, coded_picture_comparison, source_relative_audio_error, probe


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'evidence/fractional-rates/run1')
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    receipt = {'started_at': datetime.now(timezone.utc).isoformat(), 'cases': [],
               'source_hashes': {name: media.sha256_file(ROOT / name) for name in
                                 ('magic_transcript_editor/media.py', 'magic_transcript_editor/domain.py',
                                  'tests/test_media_formats.py', 'scripts/verify_fractional_rates.py')},
               'limitations': ['Generated coded pictures and chirps; no recognition, voice or lip-sync quality inference.',
                               'Matroska timestamp precision is measured from actual source frame PTS.']}
    start = time.monotonic()
    try:
        for rate in ('24000/1001', '30000/1001', '60000/1001'):
            label = rate.replace('/', '-')
            source = out / (label + '.mov')
            command = ffmpeg('-f', 'lavfi', '-i', coded_video(12).replace('r=25:', 'r=' + rate + ':'),
                             '-f', 'lavfi', '-i', coded_audio(12), '-c:v', 'libx264', '-preset', 'ultrafast',
                             '-crf', '0', '-c:a', 'pcm_s16le', source)
            metadata = media.probe_media(source)
            project = domain.new_project('fractional-' + label, label, {**metadata, 'file': source.name})
            fps = domain.frame_rate(project)
            # Independent integer-frame selections include one-frame ranges,
            # nonzero starts, multiple joins and the source's final picture.
            frame_count = len(coded_picture_comparison(source, source, [], fps)['source_frame_timestamps'])
            pairs = [(0, 1), (7, 19), (31, 68), (95, 96), (130, 181), (frame_count - 15, frame_count - 3)]
            ranges = [{'source_start': a / fps, 'source_end': b / fps} for a, b in pairs]
            output = out / (label + '-cut.mp4')
            record = {'rate': rate, 'probed_fps': fps, 'generation_command': command, 'ranges': ranges,
                      'source': {'file': source.name, 'sha256': media.sha256_file(source), 'bytes': source.stat().st_size}}
            receipt['cases'].append(record)
            render = media.render_ranges(project, source, ranges, output, out / (label + '-work'))
            pictures = coded_picture_comparison(source, output, ranges, fps)
            # Tiny one-frame clips are measured by picture count; use meaningful
            # multi-frame interiors for independent audio signal comparisons.
            all_audio = source_relative_audio_error(source, output, ranges)
            actual = probe(output)
            record.update(render=render, pictures=pictures, audio=all_audio,
                          output={'file': output.name, 'sha256': media.sha256_file(output), 'bytes': output.stat().st_size},
                          streams=actual['streams'])
            record['checks'] = {'all_pictures_match_source_clock': not pictures['mismatches'],
                                'exact_frame_count': pictures['actual_frame_count'] == sum(b-a for a,b in pairs),
                                'audio_signal_preserved': max(x['normalized_rms_error'] for x in all_audio) < .15,
                                'actual_audio_and_video_duration': all(abs(float(s['duration']) - render['duration']) <= .002
                                                                      for s in actual['streams'])}
            record['passed'] = all(record['checks'].values())
            print(json.dumps({'rate': rate, 'passed': record['passed'], 'checks': record['checks']}), flush=True)
        receipt['passed'] = all(case['passed'] for case in receipt['cases'])
    except Exception as error:
        receipt.update(passed=False, error=str(error))
        raise
    finally:
        receipt['elapsed_seconds'] = time.monotonic() - start
        receipt['finished_at'] = datetime.now(timezone.utc).isoformat()
        (out / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
    return 0 if receipt['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
