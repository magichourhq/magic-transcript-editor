#!/usr/bin/env python3
"""Generated local geometry and fractional-join review, independent of the UI."""

import argparse
import array
import bisect
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import json
import math
import os
import shutil
from pathlib import Path
import subprocess
import sys
import time
import warnings
import xml.etree.ElementTree as ET

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    import audioop

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from magic_transcript_editor import domain, media


def command(arguments):
    result = subprocess.run([str(value) for value in arguments], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=120)
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace")[-2500:])
    return result.stdout


def generate(*arguments):
    invocation = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y", "-threads", "2",
                  "-filter_threads", "2", "-filter_complex_threads", "2", *map(str, arguments)]
    command(invocation)
    return invocation


def probe(path):
    return json.loads(command(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", path]))


def video_stream(path):
    return next(stream for stream in probe(path)["streams"] if stream["codec_type"] == "video")


def geometry_summary(stream):
    return {key: stream.get(key) for key in ("width", "height", "sample_aspect_ratio", "display_aspect_ratio",
                                             "pix_fmt", "time_base", "avg_frame_rate", "side_data_list")}


def project_for(source):
    metadata = media.probe_media(source)
    metadata["file"] = source.name
    return domain.new_project("review", "Generated geometry review", metadata)


def gray(path, size="32:32", count=1):
    return command(["ffmpeg", "-nostdin", "-v", "error", "-threads", "2", "-filter_threads", "2",
                    "-i", path, "-map", "0:v:0", "-vf", f"scale={size}:flags=area,format=gray",
                    "-frames:v", count, "-fps_mode", "passthrough", "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"])


def geometry_review(output):
    base = output / "base.mov"
    common = ["-f", "lavfi", "-i", "testsrc=size=160x90:rate=25:duration=2",
              "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
              "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-threads", "2"]
    generate(*common, base)
    cases = []
    for label, angle in (("rotation90", 90), ("rotation270", 270)):
        source = output / f"{label}.mov"
        invocation = generate("-display_rotation:v:0", angle, "-i", base, "-c", "copy", source)
        cases.append((label, source, invocation))
    for label, size, filters, codec, pixel in (
            ("non-square-pixels", "160x90", ["-vf", "setsar=4/3"], "libx264", "yuv420p"),
            ("odd-dimensions", "161x91", [], "ffv1", "bgr0")):
        source = output / f"{label}.mkv"
        invocation = generate("-f", "lavfi", "-i", f"testsrc=size={size}:rate=25:duration=2",
                              "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
                              *filters, "-c:v", codec, "-pix_fmt", pixel, "-c:a", "pcm_s16le", "-threads", "2", source)
        cases.append((label, source, invocation))
    source = output / "rotation90-non-square.mov"
    invocation = generate("-display_rotation:v:0", 90, "-i", output / "non-square-pixels.mkv", "-c", "copy", source)
    cases.append(("rotation90-non-square", source, invocation))
    odd_base = output / "odd-base.mov"
    generate("-i", output / "odd-dimensions.mkv", "-c:v", "libx264rgb", "-preset", "ultrafast", "-crf", 0,
             "-pix_fmt", "rgb24", "-c:a", "copy", odd_base)
    source = output / "rotation90-odd.mov"
    invocation = generate("-display_rotation:v:0", 90, "-i", odd_base, "-c", "copy", source)
    cases.append(("rotation90-odd", source, invocation))
    records = []
    for label, source, invocation in cases:
        project = project_for(source)
        record = {"case": label, "generation_command": invocation, "source_sha256": media.sha256_file(source),
                  "source_bytes": source.stat().st_size, "source": geometry_summary(video_stream(source)),
                  "probed_media": project["media"]}
        result = output / f"{label}-cut.mp4"
        try:
            record["render"] = media.render_ranges(project, source, domain.keep_ranges(project), result, output / f"{label}-work")
            record["output"] = geometry_summary(video_stream(result))
            pad = "pad=ceil(iw/2)*2:ceil(ih/2)*2:0:0:black"
            expected = command(["ffmpeg", "-nostdin", "-v", "error", "-threads", "2", "-filter_threads", "2",
                                "-i", source, "-vf", pad + ",format=gray", "-frames:v", "1", "-f", "rawvideo", "pipe:1"])
            actual = command(["ffmpeg", "-nostdin", "-v", "error", "-threads", "2", "-filter_threads", "2",
                              "-i", result, "-vf", "format=gray", "-frames:v", "1", "-f", "rawvideo", "pipe:1"])
            record["exact_geometry_luma"] = {"expected_pixels": len(expected), "actual_pixels": len(actual),
                                             "mean_absolute_error": sum(abs(a-b) for a,b in zip(expected,actual))/len(expected)}
            before, after = gray(source), gray(result)
            record["decoded_picture_mean_absolute_error"] = sum(abs(a - b) for a, b in zip(before, after)) / len(before)
        except Exception as error:
            record["render_error"] = str(error)
        mlt = output / f"{label}.mlt"
        media.write_mlt(domain.view_project(project), source, mlt)
        record["mlt_profile"] = ET.parse(mlt).find("profile").attrib
        if not record.get("render_error") and shutil.which("melt"):
            native = output / f"{label}-mlt.mp4"
            invocation = ["melt", str(mlt), "-consumer", f"avformat:{native}", "vcodec=libx264", "acodec=aac",
                          "threads=2", "crf=20", "preset=ultrafast", "real_time=-2"]
            record["native_mlt_command"] = invocation
            native_result = subprocess.run(invocation, stdin=subprocess.DEVNULL, capture_output=True, timeout=90,
                                           env={**os.environ, "QT_QPA_PLATFORM":"offscreen", "SDL_AUDIODRIVER":"dummy"})
            (output / f"{label}-mlt.log").write_bytes(native_result.stdout + native_result.stderr)
            record["native_mlt_returncode"] = native_result.returncode
            if native_result.returncode == 0:
                record["native_mlt_output"] = geometry_summary(video_stream(native))
                native_pixels = command(["ffmpeg", "-nostdin", "-v", "error", "-threads", "2", "-filter_threads", "2",
                                         "-i", native, "-vf", "format=gray", "-frames:v", "1", "-f", "rawvideo", "pipe:1"])
                record["native_mlt_picture_mask"] = {"pixels": len(native_pixels), "expected_pixels": len(actual),
                                                     "bright_dark_mismatch_fraction": sum((a>50)!=(b>50) for a,b in zip(actual,native_pixels))/len(actual)}
        record["passed"] = not record.get("render_error") and record.get("exact_geometry_luma",{}).get("mean_absolute_error",999) < 4
        if "output" in record:
            profile, stream = record["mlt_profile"], record["output"]
            record["passed"] = record["passed"] and (int(profile["width"]),int(profile["height"])) == (stream["width"],stream["height"])
            record["passed"] = record["passed"] and Fraction(int(profile["sample_aspect_num"]),int(profile["sample_aspect_den"])) == Fraction(stream["sample_aspect_ratio"].replace(":","/"))
        if "native_mlt_returncode" in record:
            mask = record.get("native_mlt_picture_mask",{})
            record["passed"] = record["passed"] and record["native_mlt_returncode"] == 0 and mask.get("pixels") == mask.get("expected_pixels") and mask.get("bright_dark_mismatch_fraction",1) < .08
        records.append(record)
        print(json.dumps({"case": label, "render_error": record.get("render_error"),
                          "source": record["source"], "output": record.get("output"),
                          "mlt_profile": record["mlt_profile"]}), flush=True)
    return records


def pcm(path):
    return command(["ffmpeg", "-nostdin", "-v", "error", "-threads", "2", "-i", path,
                    "-map", "0:a:0", "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"])


def correlation(first, second):
    a, b = array.array("h", first), array.array("h", second)
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    aa = sum((value - ma) ** 2 for value in a)
    bb = sum((value - mb) ** 2 for value in b)
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(aa * bb) if aa and bb else 0


def audio_offsets(source, output, pairs, rate):
    original, rendered = pcm(source), pcm(output)
    measurements = []
    previous = 0
    for index, (start, end) in enumerate(pairs):
        span = end - start
        if Fraction(span, 1) / rate < Fraction(1, 10):
            previous += span
            continue
        center = Fraction(span, 2)
        source_sample = round((start + center) / rate * 48000)
        output_sample = round((previous + center) / rate * 48000)
        length = min(960, round(Fraction(span, 1) / rate * 48000 / 4))
        radius = 2400
        reference = rendered[(output_sample - length // 2) * 2:(output_sample - length // 2 + length) * 2]
        search = original[(source_sample - length // 2 - radius) * 2:(source_sample - length // 2 + length + radius) * 2]
        if len(reference) != length * 2 or len(search) != (length + radius * 2) * 2:
            measurements.append({"clip": index, "status": "incomplete"})
        else:
            offset, factor = audioop.findfit(search, reference)
            match = search[offset * 2:(offset + length) * 2]
            measurements.append({"clip": index, "source_frame": str(start + center),
                                 "edit_frame": str(previous + center), "offset_samples": offset - radius,
                                 "offset_seconds": (offset - radius) / 48000,
                                 "correlation": correlation(match, reference), "amplitude_factor": factor})
        previous += span
    return measurements


def dense_review(output):
    records = []
    # Seven-frame word-sized retained clips deliberately avoid cancellation of
    # opposite rounding errors. Varied source gaps still exercise seek timing.
    lengths = [7]
    pairs = []
    cursor = 12
    for index in range(60):
        length = lengths[index % len(lengths)]
        pairs.append((cursor, cursor + length))
        cursor += length + 2 + index % 5
    for numerator in (24000, 30000, 60000):
        rate = Fraction(numerator, 1001)
        label = f"{numerator}-1001"
        source = output / f"{label}.mov"
        duration = Fraction(900, 1) / rate
        pattern = (f"nullsrc=s=160x80:r={numerator}/1001:d={float(duration):.9f},"
                   "geq=lum='if(bitand(N,pow(2,floor(X/16))),235,16)':cb=128:cr=128")
        invocation = generate("-f", "lavfi", "-i", pattern,
                              "-f", "lavfi", "-i", f"anoisesrc=color=white:seed=32717:amplitude=.3:sample_rate=48000:duration={float(duration):.9f},lowpass=f=6000",
                              "-frames:v", 900, "-c:v", "libx264", "-preset", "ultrafast", "-crf", 0,
                              "-pix_fmt", "yuv420p", "-video_track_timescale", numerator,
                              "-c:a", "pcm_s16le", "-threads", "2", source)
        project = project_for(source)
        ranges = [{"source_start": float(Fraction(a, 1) / rate), "source_end": float(Fraction(b, 1) / rate)} for a, b in pairs]
        record = {"case": label, "rate": str(rate), "source": source.name,
                  "source_sha256": media.sha256_file(source), "source_bytes": source.stat().st_size,
                  "source_stream": geometry_summary(video_stream(source)), "generation_command": invocation,
                  "frame_pairs": pairs, "ranges": ranges, "expected_frames": sum(b - a for a, b in pairs)}
        result = output / f"{label}-dense.mp4"
        try:
            record["render"] = media.render_ranges(project, source, ranges, result, output / f"{label}-work")
        except Exception as error:
            record["render_error"] = str(error)
        if result.is_file() and result.stat().st_size:
            try:
                actual = gray(result, "10:1", 10000)
                codes = [sum(1 << bit for bit, level in enumerate(actual[i:i + 10]) if level > 128)
                         for i in range(0, len(actual), 10)]
                expected = [frame for a, b in pairs for frame in range(a, b)]
                record["picture"] = {"actual_frames": len(codes), "expected_frames": len(expected),
                                     "mismatches": [{"edit_frame": index, "expected_source_code": wanted, "actual_code": got}
                                                    for index, (wanted, got) in enumerate(zip(expected, codes)) if wanted != got]}
                record["audio_offsets"] = audio_offsets(source, result, pairs, rate)
                record["output_streams"] = probe(result)["streams"]
                clock = json.loads(command(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_frames",
                                            "-show_entries", "stream=time_base,duration,nb_frames:frame=best_effort_timestamp,pkt_duration",
                                            "-of", "json", result]))
                tb = Fraction(clock["streams"][0]["time_base"])
                pts = [frame["best_effort_timestamp"] for frame in clock["frames"] if "best_effort_timestamp" in frame]
                record["raw_video_clock"] = clock
                record["max_frame_grid_error_seconds"] = float(max((abs(value*tb - Fraction(index, 1)/rate)
                                                                    for index,value in enumerate(pts)), default=0))
            except Exception as error:
                record["measurement_error"] = str(error)
        picture = record.get("picture", {})
        record["passed"] = (not record.get("render_error") and not record.get("measurement_error")
                            and picture.get("actual_frames") == picture.get("expected_frames")
                            and not picture.get("mismatches") and record.get("max_frame_grid_error_seconds",1) == 0
                            and len(record.get("audio_offsets",[])) == len(pairs)
                            and all(abs(m.get("offset_samples",999)) <= 1 and m.get("correlation",0) > .99
                                    for m in record.get("audio_offsets",[])))
        records.append(record)
        print(json.dumps({"case": label, "render_error": record.get("render_error"),
                          "picture_mismatches": len(record.get("picture", {}).get("mismatches", [])),
                          "maximum_abs_audio_offset": max((abs(m.get("offset_seconds", 0)) for m in record.get("audio_offsets", [])), default=None)}), flush=True)
    return records


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("geometry", "dense"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    receipt = {"started_at": datetime.now(timezone.utc).isoformat(), "mode": args.mode,
               "source_sha256": media.sha256_file(ROOT / "magic_transcript_editor/media.py"),
               "script_sha256": media.sha256_file(Path(__file__)),
               "provenance": "Generated FFmpeg test patterns and deterministic test audio. CC0-1.0. No external/customer media or model."}
    started = time.monotonic()
    try:
        receipt["cases"] = geometry_review(args.output) if args.mode == "geometry" else dense_review(args.output)
        receipt["passed"] = all(case["passed"] for case in receipt["cases"])
    finally:
        receipt["finished_at"] = datetime.now(timezone.utc).isoformat()
        receipt["elapsed_seconds"] = time.monotonic() - started
        receipt["source_unchanged_during_run"] = receipt["source_sha256"] == media.sha256_file(ROOT / "magic_transcript_editor/media.py")
        (args.output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return 0 if receipt.get("passed") and receipt["source_unchanged_during_run"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
