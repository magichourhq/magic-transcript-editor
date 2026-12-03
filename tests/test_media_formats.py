"""Real FFmpeg format checks using generated signals, never customer media.

No running application, browser or model is used. Synthetic word anchors select
known media ranges; they are not recognition evidence. TemporaryDirectory owns
all disposable fixtures and outputs.
"""

import array
import bisect
import copy
import json
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from magic_transcript_editor import domain, media


RECEIPTS = []
RETAIN_FIXTURES = None


def run(command):
    result = subprocess.run([str(x) for x in command], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=60)
    if result.returncode:
        raise AssertionError(result.stderr.decode(errors="replace")[-3000:])
    return result.stdout


def ffmpeg(*arguments):
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
               "-threads", "1", "-filter_threads", "1", "-filter_complex_threads", "1",
               *[str(x) for x in arguments]]
    run(command)
    return command


def probe(path):
    return json.loads(run(["ffprobe", "-v", "error", "-show_format", "-show_streams",
                           "-of", "json", path]))


def pcm(path, rate=48000, channels=2):
    data = run(["ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-filter_threads", "1", "-filter_complex_threads", "1", "-i", path,
                "-map", "0:a:0", "-ac", str(channels), "-ar", str(rate),
                "-f", "s16le", "-c:a", "pcm_s16le", "pipe:1"])
    samples = array.array("h")
    samples.frombytes(data)
    return samples


def source_relative_audio_error(source, exported, ranges):
    """Compare decoded PCM away from joins; no model timing is inferred."""
    before, after = pcm(source), pcm(exported)
    metrics = []
    edit_start = 0
    for item in ranges:
        start, end = item["source_start"], item["source_end"]
        span = end - start
        for fraction in (.15, .5, .85):
            source_offset = round((start + span * fraction) * 48000) * 2
            edit_offset = round((edit_start + span * fraction) * 48000) * 2
            count = round(min(.05, span * .1) * 48000) * 2
            original = before[source_offset:source_offset + count]
            output = after[edit_offset:edit_offset + count]
            if len(original) != count or len(output) != count:
                raise AssertionError("Export lost decoded samples inside a retained source range")
            energy = sum(value * value for value in original)
            if energy < count * 100:
                raise AssertionError("Synthetic comparison window unexpectedly lacks signal")
            error = math.sqrt(sum((a - b) ** 2 for a, b in zip(original, output)) / energy)
            metrics.append({"source_second": source_offset / 96000,
                            "edit_second": edit_offset / 96000,
                            "normalized_rms_error": error})
        edit_start += span
    return metrics


def coded_video(duration):
    """Eight robust black/white bars encode the actual source frame number."""
    return (f"nullsrc=s=128x64:r=25:d={duration},"
            "geq=lum='if(bitand(N,pow(2,floor(X/16))),235,16)':cb=128:cr=128")


def coded_audio(duration):
    return ("aevalsrc=exprs='0.35*sin(2*PI*(203*t+17*t*t))|"
            f"0.25*sin(2*PI*(367*t+11*t*t))':s=48000:d={duration}")


def frame_codes(path):
    payload = run(["ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-filter_threads", "1", "-filter_complex_threads", "1", "-i", path,
                   "-map", "0:v:0", "-vf", "scale=8:1:flags=area,format=gray",
                   "-fps_mode", "passthrough", "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"])
    if len(payload) % 8:
        raise AssertionError("Incomplete coded video frame")
    return [sum(1 << bit for bit, level in enumerate(payload[offset:offset + 8]) if level > 128)
            for offset in range(0, len(payload), 8)]


def coded_picture_comparison(source, output, ranges, fps=25):
    source_frames = json.loads(run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                   "-show_entries", "frame=best_effort_timestamp_time", "-of", "json", source]))
    timestamps = [float(frame["best_effort_timestamp_time"]) for frame in source_frames["frames"]]
    original, actual = frame_codes(source), frame_codes(output)
    if len(original) != len(timestamps):
        raise AssertionError("Source decoded frames and timestamps disagree")
    expected = []
    source_times = []
    for item in ranges:
        for frame_index in range(round((item["source_end"] - item["source_start"]) * fps)):
            source_time = item["source_start"] + frame_index / fps
            # Source playback holds the most recent picture until the next PTS.
            source_index = max(0, bisect.bisect_right(timestamps, source_time + .000001) - 1)
            expected.append(original[source_index])
            source_times.append(source_time)
    mismatches = [{"output_frame": index, "source_second": source_times[index],
                   "expected_source_frame_code": wanted, "actual_frame_code": got}
                  for index, (wanted, got) in enumerate(zip(expected, actual)) if wanted != got]
    return {"actual_codes": actual, "expected_codes": expected,
            "source_frame_timestamps": timestamps, "mismatches": mismatches,
            "expected_frame_count": len(expected), "actual_frame_count": len(actual)}


def project_for(source):
    metadata = media.probe_media(source)
    metadata["file"] = source.name
    project = domain.new_project("format-signal", "Generated media format signal", metadata)
    return project


def synthetic_words(project):
    return [{"id": index, "text": f"signal{index}", "start": index + .1,
             "end": index + .9, "speaker": "s1"}
            for index in range(int(project["media"]["duration"]))]


def retain_fixture(path, command, name):
    if RETAIN_FIXTURES is None:
        return None
    target = Path(RETAIN_FIXTURES) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = media.sha256_file(path)
    if target.exists() and media.sha256_file(target) != digest:
        # Matroska can generate different container IDs for the same signals.
        # Never overwrite an exact reproducer named by an earlier receipt.
        target = target.with_name(target.stem + "-" + digest[:16] + target.suffix)
    if not target.exists():
        shutil.copyfile(path, target)
    return {"path": str(target), "bytes": target.stat().st_size,
            "sha256": digest, "generation_command": command,
            "license": "CC0-1.0", "provenance": "Generated FFmpeg testsrc2 and sine signals; no external media."}


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg/ffprobe required")
class ActualMediaFormatTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="mte-media-formats-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)

    def test_audio_only_formats_preserve_kept_signal_at_beginning_middle_end(self):
        variants = [
            ("mono-wav", "wav", "pcm_s16le", 1, 16000),
            ("stereo-wav", "wav", "pcm_s16le", 2, 48000),
            ("stereo-mp3", "mp3", "libmp3lame", 2, 44100),
            ("stereo-flac", "flac", "flac", 2, 44100),
            ("stereo-vorbis", "ogg", "libvorbis", 2, 48000),
            ("stereo-opus", "ogg", "libopus", 2, 48000),
            ("stereo-m4a", "m4a", "aac", 2, 48000),
            ("mono-aiff", "aiff", "pcm_s16be", 1, 44100),
        ]
        for label, suffix, codec, channels, rate in variants:
            with self.subTest(format=label):
                source = self.directory / f"{label}.{suffix}"
                # Frequency changes continuously. Stereo channels differ, so an
                # accidental mono duplication or channel swap cannot pass.
                signal = ("aevalsrc=exprs='0.35*sin(2*PI*(203*t+17*t*t))|"
                          "0.25*sin(2*PI*(367*t+11*t*t))':s=48000:d=8")
                command = ffmpeg("-f", "lavfi", "-i", signal, "-ac", channels,
                                 "-ar", rate, "-c:a", codec, "-threads", 1, source)
                project = project_for(source)
                self.assertFalse(project["media"]["has_video"])
                project = domain.set_transcript(project, synthetic_words(project),
                                                {"model": "synthetic anchors, no recognition"})
                # Remove first/last source seconds and an interior range. This
                # exercises actual domain cuts plus media export and sidecars.
                for ids in ([0], [2, 3], [7]):
                    project = domain.apply_edit(project, {"revision": project["revision"],
                                                          "action": "cut", "word_ids": ids})
                view = domain.view_project(project)
                export_dir = self.directory / f"{label}-export"
                receipt = media.export_project(project, self.directory, export_dir)
                output = export_dir / f"cut-r{project['revision']}.wav"
                raw = probe(output)
                errors = source_relative_audio_error(source, output, view["ranges"])
                prepared = self.directory / f"{label}-recognition.wav"
                media.extract_audio(source, prepared, duration=project["media"]["duration"])
                prepared_probe = probe(prepared)
                measurement = {
                    "case": label, "command": command, "input": project["media"],
                    "ranges": view["ranges"], "export": receipt,
                    "output_streams": raw["streams"], "output_format": raw["format"],
                    "source_relative_audio": errors,
                    "recognition_audio": {"streams": prepared_probe["streams"],
                                          "duration": prepared_probe["format"]["duration"]},
                }
                RECEIPTS.append(measurement)
                self.assertEqual(len(raw["streams"]), 1)
                self.assertEqual(raw["streams"][0]["channels"], 2)
                self.assertAlmostEqual(float(raw["format"]["duration"]), view["duration"], delta=1 / 48000)
                self.assertEqual(prepared_probe["streams"][0]["channels"], 1)
                self.assertEqual(prepared_probe["streams"][0]["sample_rate"], "16000")
                self.assertAlmostEqual(float(prepared_probe["format"]["duration"]),
                                       project["media"]["duration"], delta=1 / 16000)
                self.assertLess(max(item["normalized_rms_error"] for item in errors), .15,
                                "Retained audio must match the decoded source at its source times")
                self.assertTrue((export_dir / f"cut-r{project['revision']}.mlt").is_file())

    def test_audio_outlasting_video_has_real_video_frames_through_end(self):
        source = self.directory / "audio-outlasts-video.mkv"
        command = ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25:duration=2",
                         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=4",
                         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                         "-c:a", "pcm_s16le", "-threads", 1, source)
        project = project_for(source)
        fixture = retain_fixture(source, command, source.name)
        failures = []
        for label, ranges in (
                ("all", [{"source_start": 0, "source_end": 4}]),
                ("end-only", [{"source_start": 3, "source_end": 4}]),
                ("cross-video-end", [{"source_start": 1, "source_end": 3}])):
            output = self.directory / f"{label}.mp4"
            measurement = {"case": f"asymmetric-stream-{label}", "input": project["media"],
                           "ranges": ranges, "fixture": fixture}
            RECEIPTS.append(measurement)
            try:
                rendered = media.render_ranges(project, source, ranges, output,
                                               self.directory / f"work-{label}")
                metadata = probe(output)
                frames = len(run(["ffmpeg", "-nostdin", "-v", "error", "-threads", "1",
                                  "-i", output, "-map", "0:v:0", "-vf", "scale=1:1,format=gray",
                                  "-fps_mode", "passthrough", "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"]))
                measurement.update({"reported": rendered, "streams": metadata["streams"],
                                    "decoded_video_frames": frames})
                if frames != rendered["frames"]:
                    failures.append(f"{label}: reported {rendered['frames']} frames, decoded {frames}")
            except Exception as error:
                measurement["error"] = str(error)
                failures.append(f"{label}: {type(error).__name__}: {error}")
        self.assertEqual(failures, [], "Accepted media must remain exportable after a cut in its audio tail")

    def test_video_outlasting_audio_retains_picture_and_silent_audio_tail(self):
        source = self.directory / "video-outlasts-audio.mkv"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25:duration=4",
               "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
               "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
               "-c:a", "pcm_s16le", "-threads", 1, source)
        project = project_for(source)
        output = self.directory / "silent-tail.mp4"
        ranges = [{"source_start": 3, "source_end": 4}]
        rendered = media.render_ranges(project, source, ranges, output, self.directory / "silent-tail-work")
        metadata = probe(output)
        streams = {stream["codec_type"]: stream for stream in metadata["streams"]}
        audio = pcm(output)
        RECEIPTS.append({"case": "video-outlasts-audio-end-only", "input": project["media"],
                         "ranges": ranges, "reported": rendered, "output_streams": metadata["streams"],
                         "peak_audio_sample": max(abs(value) for value in audio)})
        self.assertEqual(int(streams["video"]["nb_frames"]), 25)
        self.assertAlmostEqual(float(streams["audio"]["duration"]), 1, delta=.001)
        self.assertLess(max(abs(value) for value in audio), 2, "Media after the audio track ends should be silent")

    def test_vfr_has_declared_cfr_frame_count_at_retained_end(self):
        source = self.directory / "variable-frame-rate.mkv"
        command = ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25:duration=4",
                         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=4",
                         "-vf", "select='if(lt(t,2),1,not(mod(n,2)))'", "-fps_mode", "vfr",
                         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                         "-c:a", "pcm_s16le", "-threads", 1, source)
        project = project_for(source)
        fixture = retain_fixture(source, command, source.name)
        source_times = json.loads(run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                      "-show_entries", "frame=best_effort_timestamp_time", "-of", "json", source]))
        times = [float(frame["best_effort_timestamp_time"]) for frame in source_times["frames"]]
        intervals = sorted({round(b - a, 4) for a, b in zip(times, times[1:])})
        self.assertGreaterEqual(len(intervals), 2, "Fixture must contain actual variable frame intervals")
        output = self.directory / "vfr-export.mp4"
        rendered = media.render_ranges(project, source, domain.keep_ranges(project), output,
                                       self.directory / "work-vfr")
        metadata = probe(output)
        video = next(stream for stream in metadata["streams"] if stream["codec_type"] == "video")
        RECEIPTS.append({"case": "vfr-full-range", "input": project["media"], "fixture": fixture,
                         "source_frame_intervals": intervals, "reported": rendered,
                         "output_streams": metadata["streams"]})
        self.assertEqual(int(video["nb_frames"]), rendered["frames"])
        self.assertAlmostEqual(float(video["duration"]), rendered["duration"], delta=1 / 1000)

    def test_clamped_tail_seek_keeps_last_picture_and_source_audio(self):
        source = self.directory / "coded-picture-tail.mkv"
        command = ffmpeg("-f", "lavfi", "-i", coded_video(2),
                         "-f", "lavfi", "-i", coded_audio(4),
                         "-c:v", "libx264", "-preset", "ultrafast", "-crf", 0,
                         "-c:a", "pcm_s16le", "-threads", 1, source)
        project = project_for(source)
        fixture = retain_fixture(source, command, source.name)
        self.assertEqual(frame_codes(source)[-1], 49, "Fixture picture must change through its real final frame")
        for label, ranges in (
                ("full", [{"source_start": 0, "source_end": 4}]),
                ("cross-end", [{"source_start": 1, "source_end": 3}]),
                ("clamped-seek", [{"source_start": 1.96, "source_end": 2.96}]),
                ("end-only", [{"source_start": 3, "source_end": 4}]),
                ("joined", [{"source_start": .4, "source_end": 1.2},
                            {"source_start": 3, "source_end": 4}])):
            with self.subTest(range=label):
                output = self.directory / f"coded-tail-{label}.mp4"
                rendered = media.render_ranges(project, source, ranges, output,
                                               self.directory / f"coded-tail-work-{label}")
                picture = coded_picture_comparison(source, output, ranges)
                audio = source_relative_audio_error(source, output, ranges)
                RECEIPTS.append({"case": f"coded-tail-{label}", "input": project["media"],
                                 "fixture": fixture, "ranges": ranges, "reported": rendered,
                                 "picture": picture, "source_relative_audio": audio})
                self.assertEqual(picture["actual_frame_count"], picture["expected_frame_count"])
                self.assertEqual(picture["mismatches"], [], "Every held image must match source playback at that time")
                self.assertLess(max(item["normalized_rms_error"] for item in audio), .15,
                                "Decoding earlier picture must not move the requested audio")

    def test_unavailable_video_end_metadata_keeps_picture_and_audio_times(self):
        source = self.directory / "no-video-duration-tag.mkv"
        command = ffmpeg("-f", "lavfi", "-i", coded_video(2),
                         "-f", "lavfi", "-i", coded_audio(4),
                         "-c:v", "libx264", "-preset", "ultrafast", "-crf", 0,
                         "-c:a", "pcm_s16le", "-threads", 1, "-write_crc32", 0, source)
        # Equal-size renaming changes only arbitrary EBML TagName strings. No
        # Level 1 CRC was written, so timestamps, sizes and codec bytes stay valid.
        payload = source.read_bytes()
        self.assertEqual(payload.count(b"DURATION"), 2)
        source.write_bytes(payload.replace(b"DURATION", b"ORIG_DUR"))
        raw = probe(source)
        video = next(stream for stream in raw["streams"] if stream["codec_type"] == "video")
        self.assertNotIn("duration", video)
        self.assertNotIn("DURATION", video.get("tags", {}))
        project = project_for(source)
        self.assertIsNone(project["media"]["video_end_time"])
        for label, omit_field, ranges in (
                ("unknown-end", False, [{"source_start": 3, "source_end": 4}]),
                ("old-project", True, [{"source_start": 3, "source_end": 4}]),
                ("unknown-end-nonzero", False, [{"source_start": .4, "source_end": 1.4}])):
            with self.subTest(metadata=label):
                saved = copy.deepcopy(project)
                if omit_field:
                    del saved["media"]["video_end_time"]
                output = self.directory / f"{label}.mp4"
                rendered = media.render_ranges(saved, source, ranges, output, self.directory / f"work-{label}")
                picture = coded_picture_comparison(source, output, ranges)
                audio = source_relative_audio_error(source, output, ranges)
                RECEIPTS.append({"case": label, "input": saved["media"], "generation_command": command,
                                 "metadata_mutation": "CRC disabled; equal-size DURATION TagName renamed ORIG_DUR. Container duration remains4s.",
                                 "source_probe_video": video, "ranges": ranges, "reported": rendered,
                                 "picture": picture, "source_relative_audio": audio})
                self.assertEqual(picture["actual_frame_count"], picture["expected_frame_count"])
                self.assertEqual(picture["mismatches"], [])
                self.assertLess(max(item["normalized_rms_error"] for item in audio), .15)

    def test_vfr_cuts_preserve_held_picture_at_nonzero_source_time(self):
        source = self.directory / "coded-variable-frame-rate.mkv"
        command = ffmpeg("-f", "lavfi", "-i", coded_video(4),
                         "-f", "lavfi", "-i", coded_audio(4),
                         "-vf", "select='if(lt(t,2),1,not(mod(n,2)))'", "-fps_mode", "vfr",
                         "-c:v", "libx264", "-preset", "ultrafast", "-crf", 0,
                         "-c:a", "pcm_s16le", "-threads", 1, source)
        project = project_for(source)
        fixture = retain_fixture(source, command, source.name)
        for label, ranges in (
                ("beginning", [{"source_start": 0, "source_end": 1}]),
                ("middle", [{"source_start": 1, "source_end": 3}]),
                ("sparse-middle", [{"source_start": 2.04, "source_end": 3.04}]),
                ("ending", [{"source_start": 3, "source_end": 4}]),
                ("last-frames", [{"source_start": 3.88, "source_end": 4}]),
                ("joined", [{"source_start": .4, "source_end": 1.2},
                            {"source_start": 2.04, "source_end": 2.84},
                            {"source_start": 3.88, "source_end": 4}])):
            with self.subTest(range=label):
                output = self.directory / f"coded-vfr-{label}.mp4"
                rendered = media.render_ranges(project, source, ranges, output,
                                               self.directory / f"coded-vfr-work-{label}")
                picture = coded_picture_comparison(source, output, ranges)
                audio = source_relative_audio_error(source, output, ranges)
                RECEIPTS.append({"case": f"coded-vfr-{label}", "input": project["media"],
                                 "fixture": fixture, "ranges": ranges, "reported": rendered,
                                 "picture": picture, "source_relative_audio": audio})
                self.assertEqual(picture["actual_frame_count"], picture["expected_frame_count"])
                self.assertLess(max(item["normalized_rms_error"] for item in audio), .15)
                self.assertEqual(picture["mismatches"], [], "VFR cut must begin on the picture held at its source time")

    def test_sparse_vfr_cut_keeps_picture_across_a_multi_second_frame_gap(self):
        source = self.directory / "coded-sparse-frame-rate.mkv"
        command = ffmpeg("-f", "lavfi", "-i", coded_video(12),
                         "-f", "lavfi", "-i", coded_audio(12),
                         "-vf", "select='not(mod(n,100))'", "-fps_mode", "vfr",
                         "-c:v", "libx264", "-preset", "ultrafast", "-crf", 0,
                         "-c:a", "pcm_s16le", "-threads", 1, source)
        project = project_for(source)
        fixture = retain_fixture(source, command, source.name)
        for label, ranges in (
                ("held-before-next-picture", [{"source_start": 7.2, "source_end": 8.2}]),
                ("held-final-picture", [{"source_start": 11.2, "source_end": 12}])):
            with self.subTest(range=label):
                output = self.directory / f"coded-sparse-{label}.mp4"
                measurement = {"case": f"coded-sparse-{label}", "input": project["media"],
                               "fixture": fixture, "ranges": ranges}
                RECEIPTS.append(measurement)
                try:
                    rendered = media.render_ranges(project, source, ranges, output,
                                                   self.directory / f"coded-sparse-work-{label}")
                    picture = coded_picture_comparison(source, output, ranges)
                    audio = source_relative_audio_error(source, output, ranges)
                    measurement.update({"reported": rendered, "picture": picture, "source_relative_audio": audio})
                except Exception as error:
                    measurement["error"] = str(error)
                    raise
                self.assertEqual(picture["actual_frame_count"], picture["expected_frame_count"])
                self.assertLess(max(item["normalized_rms_error"] for item in audio), .15)
                self.assertEqual(picture["mismatches"], [], "A held source picture can last longer than a fixed seek preroll")


if __name__ == "__main__":
    unittest.main()
