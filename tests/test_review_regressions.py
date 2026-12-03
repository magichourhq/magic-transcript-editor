"""Independent review regressions. Synthetic signals, no model inference.

Fixtures live only in TemporaryDirectory. These tests never contact the running
editor, change the benchmark, or use customer media.
"""

import array
import json
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from magic_transcript_editor import domain, media, transcription


ROOT = Path(__file__).resolve().parents[1]


def checked_run(command):
    result = subprocess.run(command, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=30)
    if result.returncode:
        raise AssertionError(result.stderr.decode(errors="replace"))
    return result.stdout


def audio_onset(path):
    payload = checked_run([
        "ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-i", str(path),
        "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-f", "f32le", "pipe:1",
    ])
    values = array.array("f")
    values.frombytes(payload)
    for offset in range(0, len(values), 160):
        block = values[offset:offset + 160]
        rms = math.sqrt(sum(value * value for value in block) / len(block))
        if rms > .1:
            return offset / 16000, len(values) / 16000
    raise AssertionError("Synthetic tone was not found")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class DelayedAudioReviewTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="mte-core-review-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.source = self.directory / "delayed-audio.mkv"
        # The video flashes at source second 1.0. The audio stream begins at
        # source .2 and emits a tone .8 seconds into the stream, also at 1.0.
        checked_run([
            "ffmpeg", "-nostdin", "-v", "error", "-threads", "1",
            "-filter_threads", "1", "-filter_complex_threads", "1",
            "-f", "lavfi", "-i",
            "color=c=black:s=160x90:r=25:d=3,drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='between(t,1,1.2)'",
            "-itsoffset", "0.2", "-f", "lavfi", "-i",
            "aevalsrc=exprs='0.5*sin(2*PI*440*t)*between(t,0.8,1.0)':s=48000:d=2.8",
            "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1",
            "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", str(self.source),
        ])
        self.metadata = media.probe_media(self.source)
        self.metadata["file"] = self.source.name

    def test_extracted_audio_keeps_source_time_and_initial_silence(self):
        destination = self.directory / "audio16k.wav"
        media.extract_audio(self.source, destination, duration=self.metadata["duration"])
        onset, duration = audio_onset(destination)
        self.assertAlmostEqual(onset, 1.0, delta=.02,
                               msg="Recognition times must share the source playback clock")
        self.assertAlmostEqual(duration, 3.0, delta=.01,
                               msg="Keep source-relative leading silence in the recognition WAV")

    def test_render_keeps_audio_video_alignment_with_delayed_audio(self):
        project = domain.new_project("review-offset", "Review offset", self.metadata)
        destination = self.directory / "render.mp4"
        media.render_ranges(project, self.source, domain.keep_ranges(project),
                            destination, self.directory / "work")
        onset, duration = audio_onset(destination)
        gray = checked_run([
            "ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-i", str(destination),
            "-map", "0:v:0", "-vf", "scale=1:1,format=gray", "-vsync", "0",
            "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
        ])
        flash = next(index / 25 for index, value in enumerate(gray) if value > 160)
        self.assertAlmostEqual(flash, 1.0, delta=.04)
        self.assertAlmostEqual(onset, flash, delta=.04,
                               msg="Rendering must preserve relative audio/video stream timestamps")
        self.assertAlmostEqual(duration, 3.0, delta=.04)

    def test_retained_ranges_before_and_after_audio_stream_start(self):
        project = domain.new_project("review-range-offset", "Review range offset", self.metadata)
        for start, end in ((.08, 1.28), (.4, 1.4)):
            with self.subTest(source_start=start):
                destination = self.directory / f"range-{start}.mp4"
                media.render_ranges(project, self.source,
                                    [{"source_start": start, "source_end": end}],
                                    destination, self.directory / f"work-{start}")
                onset, duration = audio_onset(destination)
                self.assertAlmostEqual(onset, 1.0 - start, delta=.04)
                self.assertAlmostEqual(duration, end - start, delta=.04)

    def test_render_keeps_delayed_video_in_audio_source_clock(self):
        source = self.directory / "delayed-video.mkv"
        checked_run([
            "ffmpeg", "-nostdin", "-v", "error", "-threads", "1",
            "-filter_threads", "1", "-filter_complex_threads", "1",
            "-itsoffset", "0.2", "-f", "lavfi", "-i",
            "color=c=black:s=160x90:r=25:d=2.8,drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='between(t,0.8,1.0)'",
            "-f", "lavfi", "-i",
            "aevalsrc=exprs='0.5*sin(2*PI*440*t)*between(t,1.0,1.2)':s=48000:d=3",
            "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1",
            "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", str(source),
        ])
        metadata = media.probe_media(source)
        metadata["file"] = source.name
        project = domain.new_project("review-video-offset", "Review video offset", metadata)
        destination = self.directory / "video-offset.mp4"
        media.render_ranges(project, source, domain.keep_ranges(project),
                            destination, self.directory / "video-work")
        onset, duration = audio_onset(destination)
        gray = checked_run([
            "ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-i", str(destination),
            "-map", "0:v:0", "-vf", "scale=1:1,format=gray", "-vsync", "0",
            "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
        ])
        flash = next(index / 25 for index, value in enumerate(gray) if value > 160)
        self.assertAlmostEqual(onset, 1.0, delta=.02)
        self.assertAlmostEqual(flash, onset, delta=.04)
        self.assertAlmostEqual(duration, 3.0, delta=.04)

    def test_positive_common_container_origin_is_rejected_clearly(self):
        destination = self.directory / "common-start-offset.mkv"
        checked_run([
            "ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-i", str(self.source),
            "-map", "0", "-c", "copy", "-output_ts_offset", "5", str(destination),
        ])
        # Three seconds of content receives timestamps 5 through 8. The
        # supported policy must not silently import it as eight seconds.
        with self.assertRaisesRegex(domain.ProjectError, "(?i)start|origin|timestamp|normaliz"):
            media.probe_media(destination)


class CollapsedWordCutReviewTests(unittest.TestCase):
    def setUp(self):
        raw = json.loads((ROOT / "evidence/model-sample-standard.json").read_text())
        self.words = transcription.parse_whisper_json(raw, 30)
        self.project = domain.set_transcript(
            domain.new_project("review-collapsed", "Review collapsed words",
                               {"duration": 30, "fps": 25, "has_video": True}),
            self.words, {"model": "retained actual sample, no new inference"},
        )

    def test_actual_collapsed_words_cannot_silently_cut_wrong_or_no_media(self):
        collapsed = [word for word in self.words if word["end"] <= word["start"]]
        self.assertTrue(collapsed, "Retained actual sample must cover this defect")
        for word in collapsed:
            with self.subTest(word=word["text"], word_id=word["id"]):
                try:
                    changed = domain.apply_edit(self.project, {
                        "revision": self.project["revision"], "action": "cut", "word_ids": [word["id"]],
                    })
                except domain.ProjectError as error:
                    self.assertRegex(str(error).lower(), "timing|boundary|range|neighbor|neighbour")
                    continue
                view = domain.view_project(changed)
                self.assertTrue(view["words"][word["id"]]["cut"],
                                "A successful Cut must visibly strike the selected word")
                self.assertLess(view["duration"], 30,
                                "A successful Cut cannot silently remove zero media")

    def test_rejection_preserves_actual_source_timing_and_saved_edit_state(self):
        before = json.loads(json.dumps(self.project))
        for word_id in (50, 51):
            with self.subTest(word_id=word_id), self.assertRaisesRegex(
                    domain.ProjectError, "Select neighboring words.*preview.*boundary"):
                domain.apply_edit(self.project, {
                    "revision": self.project["revision"], "action": "cut", "word_ids": [word_id],
                })
            self.assertEqual(self.project, before)

    def test_neighbor_selection_provides_reviewable_cut_without_new_word_times(self):
        changed = domain.apply_edit(self.project, {
            "revision": self.project["revision"], "action": "cut", "word_ids": [50, 51, 52],
        })
        view = domain.view_project(changed)
        self.assertEqual(changed["words"], self.project["words"])
        self.assertTrue(all(view["words"][index]["cut"] for index in (50, 51, 52)))
        self.assertLess(view["duration"], 30)
        self.assertEqual(len(view["cuts"]), 1)
        restored = domain.apply_edit(changed, {
            "revision": changed["revision"], "action": "restore_cut", "cut_id": view["cuts"][0]["id"],
        })
        self.assertEqual(domain.view_project(restored)["duration"], 30)
        self.assertEqual(restored["words"], self.project["words"])

    def test_duplicate_cut_reports_no_new_media_removed(self):
        command = {"action": "cut", "word_ids": [0], "revision": self.project["revision"]}
        changed = domain.apply_edit(self.project, command)
        with self.assertRaisesRegex(domain.ProjectError, "already cut"):
            domain.apply_edit(changed, {**command, "revision": changed["revision"]})


if __name__ == "__main__":
    unittest.main()
