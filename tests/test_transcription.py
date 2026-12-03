"""Real-output parser regressions and local pack integrity, without inference.

The retained JSON was produced by the pinned model on the licensed interview.
Pack tests require an already installed pack and never download weights.
"""

import copy
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import wave

from magic_transcript_editor import transcription
from magic_transcript_editor.domain import ProjectError
from magic_transcript_editor.media import Cancelled, sha256_file
from magic_transcript_editor.transcription import RuntimePack, parse_whisper_json


ROOT = Path(__file__).resolve().parents[1]
STANDARD_JSON = ROOT / "evidence" / "model-sample-standard.json"
DTW_JSON = ROOT / "evidence" / "model-sample-dtw-enabled.json"
PACK = ROOT / "model-pack"
EXPECTED_MODEL_SHA256 = "bfdff4894dcb76bbf647d56263ea2a96645423f1669176f4844a1bf8e478ad30"


class RealWhisperParserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Missing retained evidence is an error, not a fabricated parser pass.
        cls.standard = json.loads(STANDARD_JSON.read_text(encoding="utf-8"))
        cls.dtw = json.loads(DTW_JSON.read_text(encoding="utf-8"))

    def test_actual_sample_retains_source_text_and_millisecond_timing(self):
        raw_before = copy.deepcopy(self.standard)
        words = parse_whisper_json(self.standard, 30.0)
        self.assertEqual(len(words), 65)
        self.assertEqual(words[0]["text"], "something")
        self.assertEqual(words[0]["original"], "something")
        self.assertAlmostEqual(words[0]["start"], 0.0)
        self.assertAlmostEqual(words[0]["end"], .69)
        self.assertEqual(words[0]["raw_offsets_ms"], {"from": 0, "to": 690})
        self.assertEqual(words[1]["text"], "else")
        self.assertAlmostEqual(words[1]["start"], .69)
        self.assertAlmostEqual(words[1]["end"], 1.25)
        self.assertEqual([word["id"] for word in words], list(range(65)))
        self.assertEqual([word["index"] for word in words], list(range(65)))
        self.assertTrue(all(0 <= word["start"] <= word["end"] <= 30 for word in words))
        self.assertNotIn("[_BEG_]", [word["text"] for word in words])
        self.assertEqual(self.standard, raw_before, "Parsing must not mutate recognition evidence")

    def test_actual_sample_chunk_offset_is_seconds_and_preserves_raw_provenance(self):
        local = parse_whisper_json(self.standard, 30.0)
        shifted = parse_whisper_json(self.standard, 30.0, offset=600.0)
        self.assertEqual(len(local), len(shifted))
        for before, after in zip(local, shifted):
            self.assertEqual(after["text"], before["text"])
            self.assertAlmostEqual(after["start"], before["start"] + 600.0)
            self.assertAlmostEqual(after["end"], before["end"] + 600.0)
            self.assertEqual(after["raw_offsets_ms"], before["raw_offsets_ms"])
            self.assertEqual(after["timing_warnings"], before["timing_warnings"])

    def test_actual_collapsed_words_remain_visible_with_warnings(self):
        words = parse_whisper_json(self.standard, 30.0)
        collapsed = [word for word in words if word["end"] <= word["start"]]
        self.assertEqual([word["text"] for word in collapsed], ["a", "program"])
        for word in collapsed:
            self.assertEqual(word["raw_offsets_ms"], {"from": 24260, "to": 24260})
            self.assertAlmostEqual(word["start"], 24.26)
            self.assertAlmostEqual(word["end"], 24.26)
            self.assertTrue(any("collapsed" in warning.lower() for warning in word["timing_warnings"]))

    def test_true_dtw_anchors_are_not_silently_claimed_as_fixed_word_ranges(self):
        raw_collapsed = [segment for segment in self.dtw["transcription"]
                         if segment.get("text", "").strip() in ("a", "program")]
        self.assertEqual([segment["tokens"][0]["t_dtw"] for segment in raw_collapsed], [2432, 2464])
        parsed = parse_whisper_json(self.dtw, 30.0)
        collapsed = [word for word in parsed if word["end"] <= word["start"]]
        self.assertEqual([word["text"] for word in collapsed], ["a", "program"])
        self.assertTrue(all(word["timing_warnings"] for word in collapsed))

    def test_source_duration_clamp_retains_actual_original_offsets(self):
        shortened = parse_whisper_json(self.standard, 25.0)
        self.assertTrue(all(0 <= word["start"] <= word["end"] <= 25 for word in shortened))
        beyond = [word for word in shortened if word["raw_offsets_ms"]["from"] > 25000]
        self.assertTrue(beyond, "The real sample includes speech after 25 seconds")
        self.assertTrue(all(any("clamped" in warning.lower() for warning in word["timing_warnings"]) for word in beyond))

    def test_invalid_or_missing_timing_is_rejected_instead_of_invented(self):
        for replacement in (None, "not-a-time", "NaN", float("inf")):
            malformed = copy.deepcopy(self.standard)
            malformed["transcription"][1]["offsets"]["from"] = replacement
            with self.subTest(replacement=replacement), self.assertRaises(ProjectError):
                parse_whisper_json(malformed, 30.0)
        missing = copy.deepcopy(self.standard)
        del missing["transcription"][1]["offsets"]
        with self.assertRaises(ProjectError):
            parse_whisper_json(missing, 30.0)


@unittest.skipUnless((PACK / "manifest.json").is_file(), "Install the local model pack to run pack integration tests")
class LocalRuntimePackTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="mte-runtime-integrity-")
        self.addCleanup(self.temporary.cleanup)
        self.pack = Path(self.temporary.name) / "model-pack"
        # Reuse immutable model bytes. Every mutation below replaces a file or
        # its manifest, so a test cannot modify a hard-linked original artifact.
        shutil.copytree(PACK, self.pack, copy_function=os.link)

    def manifest(self):
        return json.loads((self.pack / "manifest.json").read_text(encoding="utf-8"))

    def replace_manifest(self, manifest):
        target = self.pack / "manifest.json"
        target.unlink()
        target.write_text(json.dumps(manifest), encoding="utf-8")

    def test_verified_installed_pack_is_ready_without_network_calls(self):
        with mock.patch.object(socket, "socket", side_effect=AssertionError("Network is forbidden in local pack status")):
            result = RuntimePack(self.pack).status()
        self.assertTrue(result["ready"], result["message"])
        self.assertEqual(result["model_sha256"], EXPECTED_MODEL_SHA256)

    def test_pack_preserves_pinned_model_provenance_and_exact_license_notices(self):
        manifest = self.manifest()
        self.assertEqual(manifest["model"]["revision"], "5359861c739e955e79d9a303bcbc70fb988958b1")
        self.assertEqual(manifest["model"]["path"], "ggml-small.en-q5_1.bin")
        self.assertEqual(manifest["model"]["sha256"], EXPECTED_MODEL_SHA256)
        self.assertEqual(manifest["model"]["size_bytes"], 190098681)
        for name in ("openai-whisper-MIT.txt", "whisper.cpp-MIT.txt"):
            with self.subTest(notice=name):
                content = (self.pack / "licenses" / name).read_bytes()
                self.assertEqual(content, (ROOT / "licenses" / name).read_bytes())
                self.assertIn(b"MIT License", content)
                self.assertIn(b"Permission is hereby granted", content)

    def test_modified_notice_is_rejected_and_source_pack_is_unchanged(self):
        notice = self.pack / "licenses" / "openai-whisper-MIT.txt"
        original = (PACK / "licenses" / "openai-whisper-MIT.txt").read_bytes()
        notice.unlink()
        notice.write_bytes(b"Corrupted test notice\n")
        result = RuntimePack(self.pack).status()
        self.assertFalse(result["ready"])
        self.assertIn("checksum", result["message"].lower())
        self.assertEqual((PACK / "licenses" / "openai-whisper-MIT.txt").read_bytes(), original)

    def test_cached_status_rechecks_changed_artifacts(self):
        runtime = RuntimePack(self.pack)
        self.assertTrue(runtime.status()["ready"])
        notice = self.pack / "licenses" / "whisper.cpp-MIT.txt"
        notice.unlink()
        notice.write_bytes(b"Changed after readiness was cached\n")
        self.assertFalse(runtime.status()["ready"])

    def test_model_must_be_a_required_manifest_file(self):
        manifest = self.manifest()
        manifest["files"] = [item for item in manifest["files"] if item["role"] != "model"]
        (self.pack / manifest["model"]["path"]).unlink()
        self.replace_manifest(manifest)
        result = RuntimePack(self.pack).status()
        self.assertFalse(result["ready"], "A missing model omitted from the file table must not be accepted")

    def test_model_path_must_resolve_to_the_verified_model_role(self):
        manifest = self.manifest()
        manifest["model"]["path"] = "licenses/openai-whisper-MIT.txt"
        self.replace_manifest(manifest)
        result = RuntimePack(self.pack).status()
        self.assertFalse(result["ready"], "A verified notice is not a verified recognition model")

    def test_runtime_path_must_resolve_to_the_verified_runtime_role(self):
        manifest = self.manifest()
        unverified = self.pack / "unverified-executable"
        unverified.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        unverified.chmod(0o755)
        manifest["runtime"]["path"] = unverified.name
        self.replace_manifest(manifest)
        result = RuntimePack(self.pack).status()
        self.assertFalse(result["ready"], "An executable absent from the checksum table must not run")

    def test_license_notices_cannot_be_omitted_from_required_pack_files(self):
        manifest = self.manifest()
        removed = [item for item in manifest["files"] if item["role"] == "license-notice"]
        manifest["files"] = [item for item in manifest["files"] if item["role"] != "license-notice"]
        for item in removed:
            (self.pack / item["path"]).unlink()
        self.replace_manifest(manifest)
        self.assertFalse(RuntimePack(self.pack).status()["ready"], "Redistributable pack readiness requires retained notices")

    def test_foreign_architecture_pack_is_rejected(self):
        manifest = self.manifest()
        manifest["platform"]["architecture"] = "not-this-host"
        self.replace_manifest(manifest)
        result = RuntimePack(self.pack).status()
        self.assertFalse(result["ready"])
        self.assertIn("architecture", result["message"].lower())


class ChunkRecoveryUnitTests(unittest.TestCase):
    """Synthetic silence and a fake CLI test process recovery, not recognition."""

    def test_cancel_stops_child_and_resume_reuses_completed_chunk(self):
        with tempfile.TemporaryDirectory(prefix="mte-chunk-recovery-unit-") as temporary:
            directory = Path(temporary)
            source = directory / "unit-silence.wav"
            with wave.open(str(source), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(16000)
                # 301 seconds exercises the real 300-second chunk boundary;
                # no model processes the silence and no FFmpeg work is needed.
                for _ in range(301):
                    audio.writeframes(b"\x00\x00" * 16000)
            project = {"media": {"file": source.name, "duration": 301.0, "sha256": sha256_file(source)}}
            model = directory / "unit-model-not-recognition.bin"
            model.write_bytes(b"UNIT TEST STUB; NOT MODEL WEIGHTS\n")
            invocation_log = directory / "unit-cli-invocations.txt"
            child_pid = directory / "unit-second-child.pid"
            permit_resume = directory / "unit-allow-second-chunk"
            fake_cli = directory / "unit-fake-cli.py"
            fake_cli.write_text(
                "#!" + sys.executable + "\n"
                "import json,os,pathlib,sys,time\n"
                "args=sys.argv[1:]\n"
                "prefix=pathlib.Path(args[args.index('-of')+1])\n"
                "home=prefix.parents[2]\n"
                "with (home/'unit-cli-invocations.txt').open('a') as stream: stream.write(prefix.name+'\\n')\n"
                "second='chunk-0001' in prefix.name\n"
                "if second and not (home/'unit-allow-second-chunk').exists():\n"
                " (home/'unit-second-child.pid').write_text(str(os.getpid()))\n"
                " print('UNIT fake CLI waiting for cancellation; no recognition',flush=True)\n"
                " time.sleep(30)\n"
                "segment={'text':'UNIT_SECOND' if second else 'UNIT_FIRST',"
                "'offsets':{'from':1000 if second else 10000,'to':1500 if second else 11000},'tokens':[]}\n"
                "pathlib.Path(str(prefix)+'.json').write_text(json.dumps({'transcription':[segment]}))\n",
                encoding="utf-8",
            )
            fake_cli.chmod(0o755)
            runtime = RuntimePack(directory / "unit-pack")
            runtime.executable, runtime.model = fake_cli, model
            cancel = threading.Event()
            watcher_errors = []

            def cancel_when_second_child_starts():
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if child_pid.is_file():
                        cancel.set()
                        return
                    time.sleep(.02)
                watcher_errors.append("Second synthetic child never started")
                cancel.set()

            watcher = threading.Thread(target=cancel_when_second_child_starts, name="mte-unit-cancel-watcher")
            status = {"ready": True, "model": "UNIT STUB, NO RECOGNITION"}

            def copy_prepared_audio(input_path, output_path, **kwargs):
                shutil.copyfile(input_path, output_path)

            with mock.patch.object(runtime, "status", return_value=status), \
                    mock.patch.object(transcription, "EXPECTED_MODEL_SHA256", "unit-model-no-recognition"), \
                    mock.patch.object(transcription, "EXPECTED_RUNTIME_COMMIT", "unit-cli-no-recognition"), \
                    mock.patch.object(transcription, "extract_audio", side_effect=copy_prepared_audio):
                watcher.start()
                try:
                    with self.assertRaises(Cancelled):
                        runtime.transcribe(project, directory, cancel=cancel)
                finally:
                    watcher.join(timeout=11)
                self.assertFalse(watcher.is_alive(), "Cancellation watcher must exit")
                self.assertEqual(watcher_errors, [])
                self.assertTrue(child_pid.is_file(), "Cancellation must interrupt an actually started child")
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(child_pid.read_text()), 0)
                work = directory / ".work" / "transcription-v1"
                first_result = work / "chunk-0000.json"
                first_receipt = work / "chunk-0000.receipt.json"
                self.assertTrue(first_result.is_file())
                self.assertTrue(first_receipt.is_file())
                self.assertEqual(json.loads(first_receipt.read_text())["sha256"], sha256_file(first_result))
                self.assertFalse((work / "chunk-0001.json").exists())
                self.assertFalse((work / "chunk-0001.wav").exists())
                self.assertIn("no recognition", (work / "chunk-0001.log").read_text())
                saved_first_hash = sha256_file(first_result)

                permit_resume.touch()
                cancel.clear()
                words, metadata = runtime.transcribe(project, directory, cancel=cancel)
                self.assertEqual(metadata["resumed_chunks"], 1)
                self.assertEqual(metadata["chunks"], 2)
                self.assertEqual(metadata["model_sha256"], "unit-model-no-recognition")
                self.assertEqual([word["text"] for word in words], ["UNIT_FIRST", "UNIT_SECOND"])
                self.assertEqual([word["id"] for word in words], [0, 1])
                self.assertAlmostEqual(words[1]["start"], 300.0)
                self.assertAlmostEqual(words[1]["end"], 300.5)
                self.assertEqual(sha256_file(first_result), saved_first_hash)
                invocations = invocation_log.read_text().splitlines()
                self.assertEqual(invocations.count("chunk-0000.recognition"), 1)
                self.assertEqual(invocations.count("chunk-0001.recognition"), 2)
                self.assertEqual(sha256_file(source), project["media"]["sha256"])


if __name__ == "__main__":
    unittest.main()
