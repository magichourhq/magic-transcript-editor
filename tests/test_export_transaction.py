"""Actual generated-media export batches, staging failures and process crashes."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import wave
from unittest import mock
import xml.etree.ElementTree as ET

from magic_transcript_editor import domain, media


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg/ffprobe required")
class ExportTransactionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture_temp = tempfile.TemporaryDirectory(prefix="mte-export-batch-fixture-")
        cls.fixture = Path(cls.fixture_temp.name) / "source.mp4"
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-filter_threads", "1",
            "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25:duration=2",
            "-f", "lavfi", "-i", "aevalsrc=exprs='0.35*sin(2*PI*(203*t+17*t*t))':s=48000:d=2",
            "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", "-pix_fmt", "yuv420p",
            "-c:a", "aac", str(cls.fixture),
        ], stdin=subprocess.DEVNULL, check=True, capture_output=True, timeout=30)
        cls.metadata = media.probe_media(cls.fixture)
        cls.metadata["file"] = cls.fixture.name

    @classmethod
    def tearDownClass(cls):
        cls.fixture_temp.cleanup()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="mte-export-transaction-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        shutil.copyfile(self.fixture, self.directory / self.fixture.name)
        self.source = self.directory / self.fixture.name
        self.output = self.directory / "exports"
        self.project = domain.set_transcript(
            domain.new_project("batch-test", "Generated export batch", self.metadata),
            [{"id": 0, "text": "Generated", "start": .1, "end": .9, "speaker": "s1"},
             {"id": 1, "text": "signal", "start": 1.1, "end": 1.9, "speaker": "s1"}],
            {"model": "Synthetic anchors only, no recognition"})
        self.prefix = f"cut-r{self.project['revision']}"
        (self.directory / "ATTRIBUTION.txt").write_text("Generated test signals. CC0. No customer media.\n")

    def export(self, **arguments):
        return media.export_project(self.project, self.directory, self.output, **arguments)

    def visible(self):
        return media.completed_export_files(self.output, self.project)

    def final_bytes(self):
        return {path.name: path.read_bytes() for path in self.output.glob(self.prefix + "*") if path.is_file()}

    def test_normal_batch_has_verified_files_decode_and_final_mlt_root(self):
        result = self.export()
        expected = {entry["name"] for entry in result["files"]}
        self.assertEqual(self.visible(), expected)
        self.assertTrue(media.is_completed_export_file(self.output, self.prefix + ".mp4", self.project))
        self.assertEqual(list(self.output.glob(".export-cut-*")), [])
        for entry in result["files"]:
            path = self.output / entry["name"]
            self.assertEqual(path.stat().st_size, entry["bytes"])
            if "sha256" in entry:
                self.assertEqual(media.sha256_file(path), entry["sha256"])
        metadata = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json",
            str(self.output / (self.prefix + ".mp4")),
        ]))
        streams = {stream["codec_type"]: stream for stream in metadata["streams"]}
        self.assertEqual(int(streams["video"]["nb_frames"]), 50)
        self.assertAlmostEqual(float(streams["audio"]["duration"]), 2, delta=.001)
        # Exercise the actual decoder as well as container metadata.
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-i",
                        str(self.output / (self.prefix + ".mp4")), "-f", "null", "-"],
                       check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        mlt = ET.parse(self.output / (self.prefix + ".mlt"))
        self.assertEqual(mlt.getroot().attrib["root"], str(self.output.resolve()))
        self.assertIn(str(self.source.resolve()), [p.text for p in mlt.findall(".//property[@name='resource']")])
        self.assertNotIn(".export-cut-", (self.output / (self.prefix + ".mlt")).read_text())

    def test_video_wav_sidecar_has_exact_edited_samples_without_aac_padding(self):
        self.project = domain.apply_edit(self.project, {"revision": self.project["revision"],
                                                      "action": "cut", "word_ids": [1]})
        self.prefix = f"cut-r{self.project['revision']}"
        result = self.export()
        expected = round(result["expected_duration"] * 48000)
        with wave.open(str(self.output / (self.prefix + ".wav")), "rb") as audio:
            self.assertEqual(audio.getframerate(), 48000)
            self.assertEqual(audio.getnchannels(), 2)
            self.assertEqual(audio.getsampwidth(), 2)
            self.assertEqual(audio.getnframes(), expected)

    def test_cancel_after_real_render_and_srt_writes_exposes_no_batch(self):
        cancelled = threading.Event()
        original_write_srt = media.write_srt

        def staged_srt(view, path):
            result = original_write_srt(view, path)
            self.assertTrue((Path(path).parent / (self.prefix + ".mp4")).is_file())
            self.assertTrue(Path(path).parent.name.startswith(".export-cut-"))
            self.assertEqual(self.visible(), set())
            self.assertEqual(list(self.output.glob(self.prefix + "*")), [])
            cancelled.set()
            return result

        with mock.patch.object(media, "write_srt", side_effect=staged_srt):
            with self.assertRaises(media.Cancelled):
                self.export(cancel=cancelled)
        self.assertEqual(self.visible(), set())
        self.assertEqual(list(self.output.glob(self.prefix + "*")), [])
        self.assertEqual(list(self.output.glob(".export-cut-*")), [])

    def test_cancel_audio_sidecar_after_actual_render_hides_every_staged_file(self):
        cancelled = threading.Event()
        original_command = media.run_command
        seen_sidecar = []

        def interrupt(command, log_path=None, cancel=None, *arguments, **keywords):
            if log_path and Path(log_path).name == "audio.log":
                self.assertTrue((Path(log_path).parent.parent / (self.prefix + ".mp4")).is_file())
                self.assertEqual(self.visible(), set())
                seen_sidecar.append(True)
                cancelled.set()
            return original_command(command, log_path, cancel, *arguments, **keywords)

        with mock.patch.object(media, "run_command", side_effect=interrupt):
            with self.assertRaises(media.Cancelled):
                self.export(cancel=cancelled)
        self.assertEqual(seen_sidecar, [True])
        self.assertEqual(self.visible(), set())
        self.assertEqual(list(self.output.glob(self.prefix + "*")), [])
        self.assertEqual(list(self.output.glob(".export-cut-*")), [])

    def test_failed_same_revision_staging_preserves_completed_batch_and_retry(self):
        first = self.export()
        original = self.final_bytes()
        with mock.patch.object(media, "write_mlt", side_effect=OSError("Injected sidecar write failure")):
            with self.assertRaisesRegex(OSError, "Injected sidecar"):
                self.export()
        self.assertEqual(self.final_bytes(), original)
        self.assertEqual(self.visible(), {entry["name"] for entry in first["files"]})
        retried = self.export()
        self.assertEqual(self.visible(), {entry["name"] for entry in retried["files"]})
        self.assertEqual(list(self.output.glob(".export-cut-*")), [])

    def test_source_change_after_render_does_not_publish_a_batch(self):
        original_render = media.render_ranges

        def change_source(*args, **kwargs):
            result = original_render(*args, **kwargs)
            with self.source.open('ab') as handle:
                handle.write(b'changed after actual rendering')
            return result

        with mock.patch.object(media, 'render_ranges', side_effect=change_source):
            with self.assertRaisesRegex(domain.ProjectError, 'Source media changed during export'):
                self.export()
        self.assertEqual(self.visible(), set())
        self.assertEqual(list(self.output.glob(self.prefix + '*')), [])
        self.assertEqual(list(self.output.glob('.export-cut-*')), [])

    def test_source_change_during_retry_preserves_earlier_completed_batch(self):
        self.export()
        before = self.final_bytes()
        original_render = media.render_ranges

        def change_source(*args, **kwargs):
            result = original_render(*args, **kwargs)
            with self.source.open('ab') as handle:
                handle.write(b'changed after actual rendering')
            return result

        with mock.patch.object(media, 'render_ranges', side_effect=change_source):
            with self.assertRaisesRegex(domain.ProjectError, 'Source media changed during export'):
                self.export()
        self.assertEqual(self.final_bytes(), before)
        self.assertEqual(self.visible(), set(before))

    def test_mid_promotion_failure_removes_completion_claim_until_retry(self):
        self.export()
        original_replace = os.replace
        promoted = []

        def fail_after_first(source, destination):
            if Path(destination).parent == self.output:
                if promoted:
                    raise OSError("Injected promotion failure")
                promoted.append(Path(destination).name)
            return original_replace(source, destination)

        with mock.patch.object(media.os, "replace", side_effect=fail_after_first):
            with self.assertRaisesRegex(OSError, "promotion failure"):
                self.export()
        self.assertEqual(promoted, [self.prefix + ".mp4"])
        self.assertFalse((self.output / (self.prefix + "-export.json")).exists())
        self.assertEqual(self.visible(), set())
        self.assertTrue((self.output / (self.prefix + ".mp4")).is_file())
        self.export()
        self.assertTrue(self.visible())

    def test_late_cancellation_finishes_committed_batch(self):
        cancelled = threading.Event()
        original_replace = os.replace

        def cancel_after_first(source, destination):
            result = original_replace(source, destination)
            if Path(destination) == self.output / (self.prefix + ".mp4"):
                cancelled.set()
            return result

        with mock.patch.object(media.os, "replace", side_effect=cancel_after_first):
            result = self.export(cancel=cancelled)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.visible(), {entry["name"] for entry in result["files"]})

    def test_missing_wrong_size_or_symlinked_member_hides_entire_batch(self):
        for defect in ("missing", "size", "symlink"):
            with self.subTest(defect=defect):
                self.export()
                member = self.output / (self.prefix + ".srt")
                if defect == "missing":
                    member.unlink()
                elif defect == "size":
                    member.write_text("wrong size")
                else:
                    replacement = self.directory / "other.srt"
                    replacement.write_bytes(member.read_bytes())
                    member.unlink()
                    member.symlink_to(replacement)
                self.assertEqual(self.visible(), set())
                # Replace a symlink only inside this disposable test destination.
                if member.is_symlink():
                    member.unlink()

    def test_legacy_completed_manifest_and_other_revisions_stay_visible(self):
        first = self.export()
        receipt_path = self.output / (self.prefix + "-export.json")
        receipt = json.loads(receipt_path.read_text())
        del receipt["publication"]
        receipt_path.write_text(json.dumps(receipt))
        self.assertEqual(self.visible(), {entry["name"] for entry in first["files"]})
        self.project = domain.apply_edit(self.project, {"revision": self.project["revision"],
                                                       "action": "correct", "word_ids": [0], "text": "Caption"})
        second = self.export()
        self.assertEqual(self.visible(), {entry["name"] for entry in [*first["files"], *second["files"]]})

    def test_manifest_cannot_make_unrelated_output_a_completed_cut(self):
        self.export()
        receipt_path = self.output / (self.prefix + "-export.json")
        receipt = json.loads(receipt_path.read_text())
        entry = receipt["files"][0]
        entry["name"] = "../outside.mp4"
        receipt_path.write_text(json.dumps(receipt))
        self.assertEqual(self.visible(), set())
        self.assertFalse(media.is_completed_export_file(self.output, "preview-example.mp4", self.project))
        self.assertFalse(media.is_completed_export_file(self.output, "native.mhte", self.project))

    def test_oversized_completion_marker_is_rejected_before_reading(self):
        self.output.mkdir()
        receipt_path = self.output / (self.prefix + "-export.json")
        with receipt_path.open("wb") as handle:
            handle.truncate(1024 * 1024 + 1)
        with mock.patch.object(Path, "open", side_effect=AssertionError("Oversized marker must not be opened")):
            self.assertEqual(self.visible(), set())

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO check requires POSIX")
    def test_non_regular_publication_lock_is_rejected(self):
        self.output.mkdir()
        os.mkfifo(self.output / ".export-publication.lock")
        self.assertEqual(self.visible(), set())
        with self.assertRaisesRegex(OSError, "not a regular file"):
            with media._export_publication_lock(self.output, True):
                self.fail("A FIFO must never be used as a publication lock")

    @unittest.skipUnless(os.name == "posix", "Actual crash test requires the tested POSIX platform")
    def test_actual_process_exit_mid_promotion_leaves_no_completed_batch(self):
        self.export()
        config = self.directory / "crash-config.json"
        config.write_text(json.dumps(self.project))
        source_hash = media.sha256_file(self.source)
        program = """
import json, os, sys
from pathlib import Path
from magic_transcript_editor import media
project = json.loads(Path(sys.argv[1]).read_text())
output = Path(sys.argv[3])
original = os.replace
def exit_after_media(source, destination):
    result = original(source, destination)
    if Path(destination).parent == output and Path(destination).suffix == '.mp4':
        os._exit(73)
    return result
media.os.replace = exit_after_media
media.export_project(project, Path(sys.argv[2]), output)
"""
        process = subprocess.run([sys.executable, "-c", program, str(config), str(self.directory), str(self.output)],
                                 cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        self.assertEqual(process.returncode, 73, process.stderr.decode(errors="replace"))
        self.assertEqual(media.sha256_file(self.source), source_hash)
        self.assertEqual(json.loads(config.read_text()), self.project)
        self.assertFalse((self.output / (self.prefix + "-export.json")).exists())
        self.assertEqual(self.visible(), set())
        self.assertTrue(list(self.output.glob(".export-cut-*")), "Crash leaves hidden staging, never a completion claim")
        self.export()
        self.assertTrue(self.visible())


if __name__ == "__main__":
    unittest.main()
