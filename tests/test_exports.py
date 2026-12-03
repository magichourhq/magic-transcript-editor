"""Caption/export tests. Synthetic A/V checks are not interview quality proof."""

import array
import copy
import math
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from magic_transcript_editor import domain, media

try:
    from .test_edits import SyntheticProjectCase
except ImportError:
    from test_edits import SyntheticProjectCase


class CaptionTests(SyntheticProjectCase):
    def test_caption_override_retimes_with_its_words_after_earlier_cut(self):
        original = self.view(self.project)
        cue = next(item for item in original["caption_cues"] if 4 in item["word_ids"])
        captioned = self.edit(
            self.project, "caption", cue_id=cue["id"], text="Anchored caption",
            start=cue["start"], end=cue["end"]
        )
        cut = self.edit(captioned, "cut", word_ids=[0, 1])
        view = self.view(cut)
        moved = next(item for item in view["caption_cues"] if item["id"] == cue["id"])
        self.assertEqual(moved["text"], "Anchored caption")
        self.assertAlmostEqual(moved["start"], cue["start"] - 2)
        self.assertAlmostEqual(moved["end"], cue["end"] - 2)
        self.assertLessEqual(moved["end"], view["duration"])
        self.assertFalse(view["caption_warnings"])

    def test_invalidated_caption_offset_falls_back_with_visible_warning(self):
        cue = next(item for item in self.view(self.project)["caption_cues"] if 4 in item["word_ids"])
        captioned = self.edit(
            self.project, "caption", cue_id=cue["id"], text="Keep my text",
            start=3.95, end=7.8
        )
        cut = self.edit(captioned, "cut", word_ids=[0, 1, 2, 3])
        view = self.view(cut)
        adjusted = next(item for item in view["caption_cues"] if item["id"] == cue["id"])
        self.assertEqual(adjusted["text"], "Keep my text")
        self.assertGreaterEqual(adjusted["start"], 0)
        self.assertLessEqual(adjusted["end"], view["duration"])
        self.assertTrue(adjusted["timing_override_inactive"])
        self.assertTrue(view["caption_warnings"])
        restored = self.edit(cut, "undo")
        restored_cue = next(item for item in self.view(restored)["caption_cues"] if item["id"] == cue["id"])
        self.assertAlmostEqual(restored_cue["start"], 3.95)
        self.assertAlmostEqual(restored_cue["end"], 7.8)

    def test_captions_exclude_cut_words_and_use_edited_time(self):
        project = self.edit(self.project, "cut", word_ids=[2, 3])
        project = self.edit(project, "correct", word_ids=[4], text="Écho 世界 🌍")
        view = self.view(project)
        cues = view["caption_cues"]
        text = "\n".join(cue["text"] for cue in cues)
        self.assertNotIn("γάμμα", text)
        self.assertNotIn("delta", text)
        self.assertIn("Écho 世界 🌍", text)
        self.assertEqual({word_id for cue in cues for word_id in cue["word_ids"]}, {0, 1, 4, 5, 6, 7})
        echo = next(cue for cue in cues if 4 in cue["word_ids"])
        self.assertAlmostEqual(echo["start"], 2.1)
        for cue in cues:
            self.assertGreaterEqual(cue["start"], 0)
            self.assertLess(cue["start"], cue["end"])
            self.assertLessEqual(cue["end"], 6.0)
            # A cue may not mix anchors from opposite sides of a media cut.
            self.assertFalse(set(cue["word_ids"]) & {0, 1} and set(cue["word_ids"]) & {4, 5, 6, 7})

    def test_caption_override_changes_neither_media_nor_source_words(self):
        project = self.edit(self.project, "cut", word_ids=[2, 3])
        before = self.view(project)
        cue = before["caption_cues"][0]
        changed = self.edit(
            project, "caption", cue_id=cue["id"],
            text="Caption only: naïve / 中文 🌍", start=cue["start"], end=cue["end"]
        )
        after = self.view(changed)
        for key in ("ranges", "cuts", "duration", "words"):
            self.assertEqual(after[key], before[key], key)
        edited_cue = next(item for item in after["caption_cues"] if item["id"] == cue["id"])
        self.assertEqual(edited_cue["text"], "Caption only: naïve / 中文 🌍")
        self.assertTrue(edited_cue["overridden"])

    def test_srt_is_utf8_ordered_and_excludes_deleted_media(self):
        project = self.edit(self.project, "cut", word_ids=[2, 3])
        project = self.edit(project, "correct", word_ids=[4], text="Café → 世界 🌍")
        with tempfile.TemporaryDirectory(prefix="mte-srt-") as temporary:
            path = Path(temporary) / "captions.srt"
            media.write_srt(self.view(project), path)
            content = path.read_text(encoding="utf-8")
        self.assertIn("Café → 世界 🌍", content)
        self.assertNotIn("γάμμα", content)
        self.assertNotIn("delta", content)
        blocks = [block.splitlines() for block in re.split(r"\n\s*\n", content.strip())]
        self.assertGreater(len(blocks), 0)
        for index, lines in enumerate(blocks, 1):
            self.assertEqual(lines[0], str(index))
            self.assertRegex(lines[1], r"^\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}$")
            self.assertTrue("".join(lines[2:]).strip())

    def test_srt_millisecond_rounding_carries_into_minutes_and_hours(self):
        view = {"caption_cues": [{
            "id": "format-test", "start": 59.9996, "end": 3600.0156,
            "text": "Formatting fixture only", "word_ids": [0], "overridden": False,
        }]}
        with tempfile.TemporaryDirectory(prefix="mte-srt-clock-") as temporary:
            path = Path(temporary) / "clock.srt"
            media.write_srt(view, path)
            content = path.read_text(encoding="utf-8")
        self.assertIn("00:01:00,000 --> 01:00:00,016", content)


class MLTTests(SyntheticProjectCase):
    @staticmethod
    def frame_number(value, fps=25):
        if re.fullmatch(r"\d+", value):
            return int(value)
        hours, minutes, seconds = value.split(":")
        return round((int(hours) * 3600 + int(minutes) * 60 + float(seconds)) * fps)

    def test_mlt_has_editable_source_clips_and_escaped_path(self):
        project = self.edit(self.project, "cut", word_ids=[1, 4])
        view = self.view(project)
        with tempfile.TemporaryDirectory(prefix="mte-mlt-") as temporary:
            directory = Path(temporary)
            source = directory / "spoken & café <source>.mp4"
            source.touch()
            target = directory / "editable.mlt"
            media.write_mlt(view, source, target)
            tree = ET.parse(target)

        resource_nodes = tree.findall(".//property[@name='resource']")
        source_ids = {
            node.attrib["id"]
            for node in tree.getroot()
            if node.tag in ("producer", "chain")
            and any(prop.attrib.get("name") == "resource" and prop.text == str(source) for prop in node)
        }
        self.assertIn(str(source), [item.text for item in resource_nodes])
        self.assertTrue(source_ids, "MLT must reference the uncut media, not only a baked MP4")
        expected = [
            (round(item["source_start"] * 25), round(item["source_end"] * 25) - 1)
            for item in view["ranges"]
        ]
        source_playlists = []
        for playlist in tree.findall(".//playlist"):
            entries = [
                entry for entry in playlist.findall("entry")
                if entry.attrib.get("producer") in source_ids and "in" in entry.attrib and "out" in entry.attrib
            ]
            if entries:
                source_playlists.append([
                    (self.frame_number(entry.attrib["in"]), self.frame_number(entry.attrib["out"]))
                    for entry in entries
                ])
        self.assertIn(expected, source_playlists)
        self.assertGreaterEqual(len(expected), 2)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg/ffprobe unavailable")
class RealSyntheticExportTests(SyntheticProjectCase):
    """Decode actual local media; never substitute this for real-interview QA."""

    def test_export_preserves_synchronized_audio_video_pulses_across_cuts(self):
        with tempfile.TemporaryDirectory(prefix="mte-av-sync-") as temporary:
            directory = Path(temporary)
            source = directory / self.media["name"]
            # Both source signals turn on for the first .2 seconds of every second.
            # Known signal timing lets the test detect dropped/shifted audio or video.
            subprocess.run([
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i",
                "color=c=black:s=160x90:r=25,drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='lt(mod(t,1),0.2)'",
                "-f", "lavfi", "-i",
                "aevalsrc=exprs='0.5*sin(2*PI*440*t)*lt(mod(t,1),0.2)':s=48000",
                "-t", "8", "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2", "-ar", "48000",
                "-movflags", "+faststart", str(source),
            ], check=True, capture_output=True)
            project = self.edit(self.project, "cut", word_ids=[1, 4])
            project["media"]["file"] = source.name
            project["media"]["sha256"] = media.sha256_file(source)
            attribution = "Synthetic sync fixture. CC0 test signal. No customer media."
            (directory / "ATTRIBUTION.txt").write_text(attribution, encoding="utf-8")
            output = directory / "exports"
            output.mkdir()
            cancelled = threading.Event()
            cancelled.set()
            with self.assertRaises(media.Cancelled):
                media.export_project(project, directory, output, cancel=cancelled)
            self.assertEqual(list(output.glob("*.mp4")), [])
            self.assertEqual(list(output.glob("*-export.json")), [])
            # The same saved project and output destination can be retried.
            media.export_project(project, directory, output)
            mp4_files = list(output.glob("*.mp4"))
            self.assertEqual(len(mp4_files), 1)
            exported = mp4_files[0]
            probe = subprocess.run([
                "ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,start_time,duration",
                "-of", "json", str(exported),
            ], check=True, capture_output=True, text=True)
            import json
            metadata = json.loads(probe.stdout)
            self.assertAlmostEqual(float(metadata["format"]["duration"]), 6.0, delta=0.04)
            for stream in metadata["streams"]:
                self.assertAlmostEqual(float(stream["duration"]), 6.0, delta=0.04)
                self.assertAlmostEqual(float(stream.get("start_time", 0)), 0.0, delta=0.04)

            gray = subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-i", str(exported), "-map", "0:v:0",
                "-vf", "scale=1:1,format=gray", "-vsync", "0", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
            ], check=True, capture_output=True).stdout
            audio_data = subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-i", str(exported), "-map", "0:a:0",
                "-ac", "1", "-ar", "48000", "-f", "f32le", "pipe:1",
            ], check=True, capture_output=True).stdout
            samples = array.array("f")
            samples.frombytes(audio_data)
            self.assertAlmostEqual(len(gray), 150, delta=1)
            for second in range(6):
                with self.subTest(output_second=second):
                    self.assertGreater(gray[second * 25 + 2], 160)
                    self.assertLess(gray[second * 25 + 12], 60)
                    on = samples[round((second + .04) * 48000):round((second + .12) * 48000)]
                    off = samples[round((second + .50) * 48000):round((second + .60) * 48000)]
                    on_rms = math.sqrt(sum(value * value for value in on) / len(on))
                    off_rms = math.sqrt(sum(value * value for value in off) / len(off))
                    self.assertGreater(on_rms, 0.10)
                    self.assertLess(off_rms, 0.02)
            self.assertEqual(len(list(output.glob("*.srt"))), 1)
            self.assertEqual(len(list(output.glob("*.mlt"))), 1)
            self.assertEqual(len(list(output.glob("*.wav"))), 1)
            attribution_files = list(output.glob("*-attribution.txt"))
            self.assertEqual(len(attribution_files), 1)
            self.assertEqual(attribution_files[0].read_text(), attribution)
            tags = json.loads(subprocess.run([
                "ffprobe", "-v", "error", "-show_entries", "format_tags=comment", "-of", "json", str(exported),
            ], check=True, capture_output=True, text=True).stdout)
            self.assertEqual(tags["format"]["tags"]["comment"], attribution)

    def test_cancel_stops_owned_worker_and_retains_diagnostic_log(self):
        with tempfile.TemporaryDirectory(prefix="mte-worker-cancel-") as temporary:
            directory = Path(temporary)
            pid_path = directory / "owned.pid"
            log_path = directory / "cancel.log"
            cancelled = threading.Event()
            timer = threading.Timer(.35, cancelled.set)
            timer.start()
            try:
                with self.assertRaises(media.Cancelled):
                    media.run_command([
                        sys.executable, "-c",
                        "import os,pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); print('owned worker ready', flush=True); time.sleep(30)",
                        str(pid_path),
                    ], log_path=log_path, cancel=cancelled)
            finally:
                timer.cancel()
            self.assertTrue(pid_path.is_file(), "The cancellation must interrupt a started worker")
            import os
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid_path.read_text()), 0)
            self.assertIn("owned worker ready", log_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
