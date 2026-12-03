"""Real local playback normalization. Generated signals are not ASR evidence."""

import array
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from magic_transcript_editor import domain, media, playback


def run(*arguments):
    result = subprocess.run([str(argument) for argument in arguments], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=60)
    if result.returncode:
        raise AssertionError(result.stderr.decode(errors="replace")[-2400:])
    return result.stdout


def ffmpeg(*arguments):
    return run("ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "1",
               "-filter_threads", "1", "-filter_complex_threads", "1", *arguments)


def pcm(path):
    result = array.array("h")
    result.frombytes(ffmpeg("-i", path, "-map", "0:a:0", "-ac", "2", "-ar", "48000",
                           "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"))
    return result


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg/ffprobe required")
class PlaybackTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="mte-playback-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)

    def audio_project(self, duration=1.2345):
        source = self.directory / "spoken source.aiff"
        signal = ("aevalsrc=exprs='0.35*sin(2*PI*(203*t+17*t*t))|"
                  f"0.25*sin(2*PI*(367*t+11*t*t))':s=48000:d={duration}")
        ffmpeg("-f", "lavfi", "-i", signal, "-c:a", "pcm_s16be", "-ac", "2", source)
        metadata = media.probe_media(source)
        metadata["file"] = source.name
        return domain.new_project("playback-test", "Generated playback signal", metadata), source

    def test_aiff_stereo_copy_preserves_source_clock_channels_and_project(self):
        project, source = self.audio_project()
        # A full-source cache is independent of current edits. These are media
        # ranges, not manufactured recognition or alignment results.
        project["edits"]["cuts"] = [{"id": "test-cut", "start": .2, "end": .6}]
        original = copy.deepcopy(project)
        original_digest = media.sha256_file(source)
        progress = []
        self.assertEqual(playback.get_playback_info(project, self.directory)["status"], "not_ready")
        info = playback.prepare_playback(project, self.directory, progress.append)
        output = self.directory / info["file"]
        prepared = media.probe_media(output)
        self.assertEqual(info["status"], "ready")
        self.assertEqual(info["integrity_check"], "sha256")
        self.assertEqual(info["content_type"], "audio/wav")
        self.assertFalse(prepared["has_video"])
        self.assertEqual(prepared["audio_codec"], "pcm_s16le")
        self.assertEqual(prepared["audio_channels"], 2)
        self.assertEqual(prepared["audio_sample_rate"], 48000)
        self.assertLess(abs(prepared["duration"] - project["media"]["duration"]), 1 / 25)
        before, after = pcm(source), pcm(output)
        for position in (.1, .5, .9):
            offset = round(position * 48000) * 2
            count = 4800
            first, second = before[offset:offset + count], after[offset:offset + count]
            self.assertEqual(len(first), count)
            self.assertEqual(len(second), count)
            self.assertEqual(first, second, "PCM source-clock samples must be unchanged before the final frame")
            self.assertNotEqual(second[::2], second[1::2], "Stereo channels must remain differentiable")
        self.assertEqual(media.sha256_file(source), original_digest)
        self.assertEqual(project, original)
        self.assertEqual(progress[-1], 1)
        view = playback.get_playback_info(project, self.directory)
        self.assertEqual(view["sha256"], info["sha256"])
        self.assertEqual(view["integrity_check"], "unchanged_stat_fingerprints")
        receipt = json.loads(output.with_name("receipt.json").read_text())
        self.assertEqual(receipt["identity"]["source_sha256"], original_digest)
        self.assertEqual(receipt["output"]["sha256"], media.sha256_file(output))
        self.assertIsNone(info["frame_count"])

    def test_ffv1_mkv_produces_h264_aac_copy_with_all_frames(self):
        source = self.directory / "nonbrowser.mkv"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=128x64:rate=25:duration=1.2",
               "-f", "lavfi", "-i", "sine=frequency=637:sample_rate=48000:duration=1.2",
               "-c:v", "ffv1", "-c:a", "pcm_s16le", "-threads", "1", source)
        metadata = media.probe_media(source)
        metadata["file"] = source.name
        self.assertEqual(metadata["video_codec"], "ffv1")
        project = domain.new_project("video-playback", "Generated FFV1 signal", metadata)
        original = copy.deepcopy(project)
        info = playback.prepare_playback(project, self.directory)
        output = self.directory / info["file"]
        result = json.loads(run("ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", output))
        video = next(stream for stream in result["streams"] if stream["codec_type"] == "video")
        audio = next(stream for stream in result["streams"] if stream["codec_type"] == "audio")
        self.assertEqual(info["content_type"], "video/mp4")
        self.assertEqual(video["codec_name"], "h264")
        self.assertEqual(video["pix_fmt"], "yuv420p")
        self.assertEqual(audio["codec_name"], "aac")
        self.assertEqual(info["frame_count"], 30)
        self.assertEqual(int(video["nb_frames"]), 30)
        self.assertAlmostEqual(float(video["duration"]), 1.2, delta=.002)
        self.assertAlmostEqual(float(audio["duration"]), 1.2, delta=.002)
        self.assertEqual(project, original)

    def test_reuse_checks_hashes_and_corrupted_artifact_is_rebuilt(self):
        project, source = self.audio_project()
        first = playback.prepare_playback(project, self.directory)
        with patch.object(media, "render_ranges", side_effect=AssertionError("Valid cache must not rerender")):
            reused = playback.prepare_playback(project, self.directory)
        self.assertTrue(reused["reused"])
        self.assertEqual(reused["sha256"], first["sha256"])
        output = self.directory / first["file"]
        # Preserve stat bytes and mtime intentionally. A preparation must verify
        # actual artifact bytes rather than trusting only its lightweight view.
        before_stat = output.stat()
        with output.open("r+b") as handle:
            handle.seek(500)
            handle.write(b"CORRUPTED")
        os.utime(output, ns=(before_stat.st_atime_ns, before_stat.st_mtime_ns))
        self.assertNotEqual(media.sha256_file(output), first["sha256"])
        repaired = playback.prepare_playback(project, self.directory)
        self.assertFalse(repaired["reused"])
        self.assertEqual(media.sha256_file(output), first["sha256"])
        self.assertEqual(repaired["sha256"], first["sha256"])
        self.assertEqual(media.sha256_file(source), project["media"]["sha256"])

    def test_changed_source_rejects_even_when_old_cache_stat_matches(self):
        project, source = self.audio_project()
        first = playback.prepare_playback(project, self.directory)
        before_stat = source.stat()
        with source.open("r+b") as handle:
            handle.seek(500)
            handle.write(b"CHANGED")
        os.utime(source, ns=(before_stat.st_atime_ns, before_stat.st_mtime_ns))
        with self.assertRaisesRegex(domain.ProjectError, "Source media checksum changed"):
            playback.prepare_playback(project, self.directory)
        self.assertEqual(playback.get_playback_info(project, self.directory)["status"], "not_ready")
        self.assertFalse((self.directory / first["file"]).with_name("receipt.json").exists())

    def test_stat_changes_and_render_version_invalidate_lightweight_view(self):
        project, source = self.audio_project()
        first = playback.prepare_playback(project, self.directory)
        output = self.directory / first["file"]
        os.utime(output, ns=(output.stat().st_atime_ns, output.stat().st_mtime_ns + 1))
        self.assertEqual(playback.get_playback_info(project, self.directory)["status"], "not_ready")
        playback.prepare_playback(project, self.directory)
        with patch.object(media, "RENDER_VERSION", "test-next-render", create=True):
            self.assertEqual(playback.get_playback_info(project, self.directory)["status"], "not_ready")

    def test_partial_and_malformed_receipts_never_report_ready(self):
        project, source = self.audio_project()
        cache = self.directory / ".work" / playback.PLAYBACK_VERSION
        cache.mkdir(parents=True)
        (cache / "playback.wav").write_bytes(b"incomplete waveform")
        for receipt in ("{", "[]", '{"output":null}', '{"output":[],"identity":{}}'):
            (cache / "receipt.json").write_text(receipt)
            self.assertEqual(playback.get_playback_info(project, self.directory)["status"], "not_ready")
        info = playback.prepare_playback(project, self.directory)
        self.assertEqual(info["status"], "ready")

    def test_cancel_after_actual_render_publishes_no_completed_cache(self):
        project, source = self.audio_project()
        original = copy.deepcopy(project)
        cancelled = threading.Event()
        render = media.render_ranges

        def render_then_cancel(*arguments, **kwargs):
            result = render(*arguments, **kwargs)
            cancelled.set()
            return result

        with patch.object(media, "render_ranges", side_effect=render_then_cancel):
            with self.assertRaises(media.Cancelled):
                playback.prepare_playback(project, self.directory, cancel=cancelled)
        cache = self.directory / ".work" / playback.PLAYBACK_VERSION
        self.assertEqual(playback.get_playback_info(project, self.directory)["status"], "not_ready")
        self.assertFalse((cache / "receipt.json").exists())
        self.assertFalse((cache / "playback.wav").exists())
        self.assertEqual(list(cache.glob(".build-*")), [])
        self.assertEqual(project, original)
        self.assertEqual(media.sha256_file(source), project["media"]["sha256"])

    def test_cancellation_stops_an_actual_ffmpeg_child_and_allows_retry(self):
        project, source = self.audio_project(8)
        original = copy.deepcopy(project)
        cancelled = threading.Event()
        invoked = threading.Event()
        actual_popen = subprocess.Popen

        def cancel_after_spawn(*arguments, **kwargs):
            process = actual_popen(*arguments, **kwargs)
            # The child exists inside the actual run_command cancellation loop.
            # No unrelated process or application PID is signalled by the test.
            invoked.set()
            cancelled.set()
            return process

        with patch.object(media.subprocess, "Popen", side_effect=cancel_after_spawn):
            with self.assertRaises(media.Cancelled):
                playback.prepare_playback(project, self.directory, cancel=cancelled)
        self.assertTrue(invoked.is_set())
        self.assertEqual(project, original)
        self.assertEqual(playback.get_playback_info(project, self.directory)["status"], "not_ready")
        self.assertEqual(list((self.directory / ".work" / playback.PLAYBACK_VERSION).glob(".build-*")), [])
        self.assertEqual(playback.prepare_playback(project, self.directory)["status"], "ready")

    def test_waiting_for_another_preparation_is_cancellable(self):
        project, source = self.audio_project()
        _, _, cache, _, _ = playback._paths(project, self.directory, create=True)
        cancelled = threading.Event()
        errors = []

        def attempt():
            try:
                playback.prepare_playback(project, self.directory, cancel=cancelled)
            except Exception as error:
                errors.append(error)

        with playback._locked(cache):
            worker = threading.Thread(target=attempt)
            worker.start()
            time.sleep(.05)
            cancelled.set()
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], media.Cancelled)
        self.assertEqual(playback.get_playback_info(project, self.directory)["status"], "not_ready")

    def test_real_decoder_failure_leaves_no_ready_or_partial_artifact(self):
        project, source = self.audio_project()
        source.write_bytes(b"Not an AIFF file")
        project["media"]["sha256"] = media.sha256_file(source)
        original = copy.deepcopy(project)
        with self.assertRaisesRegex(domain.ProjectError, "Local media command failed"):
            playback.prepare_playback(project, self.directory)
        cache = self.directory / ".work" / playback.PLAYBACK_VERSION
        self.assertEqual(playback.get_playback_info(project, self.directory)["status"], "not_ready")
        self.assertFalse((cache / "receipt.json").exists())
        self.assertFalse((cache / "playback.wav").exists())
        self.assertEqual(list(cache.glob(".build-*")), [])
        self.assertEqual(project, original)

    def test_cache_symlink_and_source_escape_are_rejected(self):
        project, source = self.audio_project()
        external = self.directory / "elsewhere"
        external.mkdir()
        (self.directory / ".work").symlink_to(external, target_is_directory=True)
        with self.assertRaisesRegex(domain.ProjectError, "Playback cache must be local"):
            playback.prepare_playback(project, self.directory)
        self.assertEqual(list(external.iterdir()), [])
        project["media"]["file"] = "../escape.aiff"
        with self.assertRaisesRegex(domain.ProjectError, "local project filename"):
            playback.prepare_playback(project, self.directory)


if __name__ == "__main__":
    unittest.main()
