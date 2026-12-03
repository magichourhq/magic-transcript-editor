"""Controlled process/checkpoint proof; no model, app server, browser or network.

The positive fixture uses a tiny compiled sleeper named whisper-cli, a synthetic
Python module and explicit fake namespace attestation. Only its exact owned
Popen is eligible for a signal. This is not an offline installation/ASR claim.
"""
from contextlib import suppress
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("offline_asr_recovery_target", ROOT / "scripts/offline_asr_recovery.py")
recovery = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(recovery)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


SLEEPER = r'''
#include <stdio.h>
#include <string.h>
#include <unistd.h>
int main(int argc, char **argv) {
  for (int i=1; i+1<argc; ++i) if (!strcmp(argv[i], "-of")) {
    char name[4096]; snprintf(name, sizeof name, "%s.live", argv[i+1]);
    FILE *f=fopen(name,"w"); if (!f) return 3;
    fprintf(f,"%d\n",getpid()); fclose(f);
    snprintf(name, sizeof name, "%s.live.%d", argv[i+1],getpid());
    f=fopen(name,"w"); if (!f) return 4;
    fprintf(f,"%d\n",getpid()); fclose(f);
  }
  while (1) pause();
}
'''

SERVER = r'''
import json,os,pathlib,subprocess,sys,time
def option(name): return sys.argv[sys.argv.index(name)+1]
data=pathlib.Path(option('--data-dir'))
counter=data/'synthetic-launch-count'
count=int(counter.read_text())+1 if counter.exists() else 1
counter.write_text(str(count))
(data/'server.json').write_text(json.dumps({'pid':os.getpid()}))
if count==1:
  pack=pathlib.Path(option('--model-pack'))
  work=data/'projects/synthetic/.work/transcription-v1'
  args=[str(pack/'whisper-cli'),'-m',str(pack/'ggml-small.en-q5_1.bin'),'-f',str(work/'chunk-0001.wav'),
        '-l','en','-t','2','-ojf','-ml','1','-sow','-of',str(work/'chunk-0001.recognition')]
  for _ in range(2 if (data/'synthetic-ambiguous-child').exists() else 1):
    command=args if (data/'synthetic-no-parent-death').exists() else [sys.executable,str(pathlib.Path(__file__).with_name('child_process.py')),str(os.getpid()),*args]
    subprocess.Popen(command,start_new_session=True)
while True: time.sleep(.05)
'''


class FakeAPI:
    def __init__(self, fixture):
        self.fixture = fixture
        self.token = "synthetic-old-token"
        self.resumed = False
        self.post_count = 0

    def request(self, method, path, body=None, expected=200):
        f = self.fixture
        if method == "GET":
            return {"id": f.initial_id, "project_id": "synthetic", "kind": "transcribe",
                    "status": "interrupted" if f.starts > 1 else "running"}
        if method == "POST" and path.endswith("/transcribe"):
            if self.token != "synthetic-fresh-token":
                raise RuntimeError("stale CSRF token")
            self.post_count += 1
            self.resumed = True
            return {"job_id": f.resumed_id}
        raise AssertionError((method, path))

    def project(self, project_id):
        f = self.fixture
        value = json.loads(f.project_path.read_text())
        value["active_jobs"] = []
        value["transcription_recovery"] = {"last_job_id": f.initial_id, "can_resume": True}
        return value


class Fixture:
    def __init__(self, directory, sleeper):
        self.directory = Path(directory).resolve()
        self.prefix = self.directory / "installed"
        self.project_dir = self.prefix / "data/projects/synthetic"
        self.work = self.project_dir / ".work/transcription-v1"
        self.project_path = self.project_dir / "project.json"
        self.initial_id, self.resumed_id = "a" * 32, "b" * 32
        self.server, self.starts, self.popens = None, 0, []
        self.private_session = True
        for path in (self.prefix / "app/magic_transcript_editor", self.prefix / "model-pack", self.work):
            path.mkdir(parents=True, exist_ok=True)
        app = self.prefix / "app"
        for name in ("child_process.py", "media.py", "transcription.py", "jobs.py", "server.py"):
            shutil.copyfile(ROOT / "magic_transcript_editor" / name, app / "magic_transcript_editor" / name)
        (app / "magic_transcript_editor/__init__.py").write_text("")
        (app / "magic_transcript_editor/__main__.py").write_text(SERVER)
        runtime = self.prefix / "model-pack/whisper-cli"
        shutil.copyfile(sleeper, runtime)
        runtime.chmod(0o755)
        model = self.prefix / "model-pack/ggml-small.en-q5_1.bin"
        model.write_bytes(b"Explicit synthetic metadata, never a recognizer model")
        transcript = app / "magic_transcript_editor/transcription.py"
        transcript.write_text(transcript.read_text().replace("bfdff4894dcb76bbf647d56263ea2a96645423f1669176f4844a1bf8e478ad30", sha(model)))
        app_entries = [{"path": str(p.relative_to(app)), "size_bytes": p.stat().st_size, "sha256": sha(p)}
                       for p in sorted((app / "magic_transcript_editor").glob("*.py"))]
        write(app / "app-manifest.json", {"schema_version": 1, "files": app_entries})
        pack = {"runtime": {"path": "whisper-cli", "commit": "96ec4d9823e9d0211944172da35f9f29134af990"},
                "model": {"path": model.name, "sha256": sha(model)},
                "files": [{"path": p.name, "sha256": sha(p), "size_bytes": p.stat().st_size} for p in (runtime, model)]}
        write(self.prefix / "model-pack/manifest.json", pack)
        write(self.prefix / "installation-receipt.json", {
            "prefix": str(self.prefix), "application_manifest_sha256": sha(app / "app-manifest.json"),
            "model_manifest_sha256": sha(self.prefix / "model-pack/manifest.json"),
            "prerequisites": {"python": {"path": str(Path(sys.executable).resolve())}}})
        source = self.project_dir / "media/source.mp4"
        source.parent.mkdir()
        source.write_bytes(b"Synthetic non-media bytes; no decoded-content claim")
        write(self.project_path, {"id": "synthetic", "words": [], "media": {
            "file": "media/source.mp4", "sha256": sha(source), "duration": 1800}})
        self.contract = recovery.installed_contract(self.prefix)
        self.fingerprint = {"source_sha256": sha(source), "model_sha256": sha(model),
                            "runtime_commit": pack["runtime"]["commit"], "chunk_seconds": 300, "overlap_seconds": 1,
                            "audio_preparation": "source-relative first_pts=0; mono16k PCM; pad/trim to source duration v2",
                            "alignment": "whisper.cpp word segmentation, standard estimated token timing"}
        write(self.work / "resume.json", self.fingerprint)
        write(self.work / "chunk-0000.json", {"transcription": [{"text": "synthetic checkpoint only"}]})
        write(self.work / "chunk-0000.receipt.json", {"chunk": 0, "start": 0, "end": 300,
            "read_start": 0, "read_end": 301, "fingerprint": self.fingerprint, "sha256": sha(self.work / "chunk-0000.json")})
        (self.work / "chunk-0001.wav").write_bytes(b"Synthetic active-input marker; no audio-decoding claim")
        self.api = FakeAPI(self)

    def authority(self):
        # Explicit test seam. This does not claim to create/attest a real netns.
        return {"namespace": os.readlink("/proc/self/ns/net"), "host_namespace": "net:[0]",
                "drop_to_uid": os.getuid(), "run_id": "c" * 32,
                "run_dir": str(self.directory), "loopback_setup_only": True}

    def start(self):
        self.starts += 1
        self.server = subprocess.Popen([sys.executable, "-m", "magic_transcript_editor",
                        "--model-pack", str(self.prefix / "model-pack"), "--data-dir", str(self.prefix / "data"),
                        "--no-browser", "--port", "1"], cwd=self.prefix / "app", start_new_session=self.private_session,
                        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.popens.append(self.server)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.server.poll() is not None:
                raise RuntimeError(self.server.stderr.read().decode())
            try:
                data = json.loads((self.prefix / "data/server.json").read_text())
                ready = data["pid"] == self.server.pid
                if self.starts == 1:
                    ready = ready and (self.work / "chunk-0001.recognition.live").exists()
                if ready:
                    self.api.token = "synthetic-old-token" if self.starts == 1 else "synthetic-fresh-token"
                    return {}
            except (FileNotFoundError, ValueError):
                pass
            time.sleep(.01)
        raise TimeoutError("Synthetic owned server/child did not become ready")

    def stop(self):
        if self.server and self.server.poll() is None:
            self.server.terminate()
            self.server.wait(timeout=5)
        self.server = None

    def completed(self, job_id, timeout):
        if job_id != self.resumed_id or not self.api.resumed:
            raise AssertionError("No explicit resumed job")
        value = json.loads(self.project_path.read_text())
        value["words"] = [{"text": "synthetic completed protocol marker"}]
        value["transcription"] = {"resumed_chunks": 1}
        write(self.project_path, value)
        return {"id": job_id, "kind": "transcribe", "project_id": "synthetic", "status": "complete"}

    def run(self, receipt=None, **kwargs):
        return recovery.exercise_recovery(self.api, self.initial_id, "synthetic", self.prefix, self.directory,
            {} if receipt is None else receipt, 8, lambda: self.server, self.stop, self.start,
            self.authority, self.completed, trigger_timeout=.5, child_exit_timeout=2, poll_interval=.01, **kwargs)

    def close(self):
        self.stop()
        for process in self.popens:
            with suppress(ProcessLookupError):
                if process.poll() is None:
                    process.kill()
            process.wait(timeout=5)
            process.stderr.close()
        for marker in self.work.glob("chunk-0001.recognition.live.*"):
            pid = int(marker.read_text())
            identity = recovery.process_clock(pid)
            if identity and identity["state"] != "Z":
                # Only a PID written by this fixture's own C child is eligible;
                # match its exact executable before disposable failure cleanup.
                current = recovery.process_identity(pid)
                if current and current["executable"] == str(self.prefix / "model-pack/whisper-cli"):
                    os.kill(pid, signal.SIGKILL)
            with suppress(ChildProcessError):
                os.waitpid(pid, 0)


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc") and hasattr(os, "pidfd_open"),
                     "Linux pidfds and preinstalled C compiler required")
class RecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = tempfile.TemporaryDirectory(prefix="mte-synthetic-recovery-build-")
        cls.subreaper = recovery.set_subreaper()
        source = Path(cls.build.name) / "sleeper.c"
        source.write_text(SLEEPER)
        cls.sleeper = Path(cls.build.name) / "whisper-cli"
        subprocess.run(["cc", "-O0", str(source), "-o", str(cls.sleeper)], check=True, capture_output=True, timeout=20)

    @classmethod
    def tearDownClass(cls):
        cls.build.cleanup()
        libc, previous = cls.subreaper
        libc.prctl(36, previous, 0, 0, 0)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="mte-synthetic-recovery-")
        self.fixture = Fixture(self.temporary.name, self.sleeper)
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(self.fixture.close)

    def test_actual_exec_child_parent_death_fresh_restart_and_explicit_resume(self):
        f = self.fixture
        f.start()
        before = recovery.checkpoint(f.prefix, "synthetic", f.contract, required=True)
        receipt = {}
        result = f.run(receipt)
        proof = receipt["asr_recovery"]
        self.assertEqual(result["id"], f.resumed_id)
        self.assertTrue(proof["passed"])
        self.assertEqual(proof["injection_count"], 1)
        self.assertEqual(len(proof["signals"]), 1)
        self.assertEqual(proof["signals"][0]["signal"], "SIGKILL")
        self.assertEqual(proof["signals"][0]["method"], "pidfd")
        self.assertEqual(proof["server_returncode"], -signal.SIGKILL)
        self.assertEqual(proof["signals"][0]["pid"], f.popens[0].pid)
        self.assertTrue(proof["child_exit_before_cleanup"]["ceased_execution"])
        self.assertTrue(proof["child_exit_before_cleanup"]["reaped_by_controller"])
        self.assertIsNone(recovery.process_clock(proof["recognizer_before"]["pid"]))
        self.assertEqual(proof["final_chunk0_sha256"], before["result_sha256"])
        self.assertEqual(proof["final_chunk0_receipt_sha256"], before["receipt_sha256"])
        self.assertEqual(f.api.post_count, 1)
        self.assertEqual(f.starts, 2)
        self.assertEqual(json.loads((f.directory / "asr-recovery.json").read_text())["resume_job_id"], f.resumed_id)

    def test_invalid_namespace_authority_sends_zero_signals(self):
        f = self.fixture
        with patch.object(f, "authority", return_value={**f.authority(), "host_namespace": os.readlink("/proc/self/ns/net")}):
            with patch.object(recovery.signal, "pidfd_send_signal") as send:
                with self.assertRaisesRegex(ValueError, "non-host"):
                    f.run()
                send.assert_not_called()

    def test_real_nonprivate_server_session_sends_zero_signals(self):
        f = self.fixture
        f.private_session = False
        f.start()
        with patch.object(recovery.signal, "pidfd_send_signal") as send:
            with self.assertRaisesRegex(ValueError, "private-session"):
                f.run()
            send.assert_not_called()

    def test_two_actual_direct_children_send_zero_signals(self):
        f = self.fixture
        (f.prefix / "data/synthetic-ambiguous-child").touch()
        f.start()
        deadline = time.monotonic() + 2
        while len(list(f.work.glob("*.live.*"))) < 2 and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(len(list(f.work.glob("*.live.*"))), 2)
        with patch.object(recovery.signal, "pidfd_send_signal") as send:
            with self.assertRaisesRegex(ValueError, "Ambiguous"):
                f.run()
            send.assert_not_called()

    def test_actual_child_without_parent_death_protection_fails_before_restart(self):
        f = self.fixture
        (f.prefix / "data/synthetic-no-parent-death").touch()
        f.start()
        receipt = {}
        with self.assertRaisesRegex(TimeoutError, "continued"):
            f.run(receipt)
        proof = receipt["asr_recovery"]
        self.assertFalse(proof["passed"])
        self.assertEqual(len(proof["signals"]), 1)
        self.assertEqual(f.starts, 1)
        self.assertEqual(f.api.post_count, 0)
        current = recovery.process_clock(proof["recognizer_before"]["pid"])
        self.assertNotEqual(current["state"], "Z")

    def test_missing_checkpoint_times_out_without_signal(self):
        f = self.fixture
        (f.work / "chunk-0000.receipt.json").unlink()
        with patch.object(recovery.signal, "pidfd_send_signal") as send:
            with self.assertRaisesRegex(TimeoutError, "No valid first-chunk"):
                f.run()
            send.assert_not_called()

    def test_changed_actual_source_sends_zero_signals(self):
        f = self.fixture
        f.start()
        source = f.project_dir / "media/source.mp4"
        source.write_bytes(source.read_bytes() + b"changed")
        with patch.object(recovery.signal, "pidfd_send_signal") as send:
            with self.assertRaisesRegex(ValueError, "source bytes changed"):
                f.run()
            send.assert_not_called()

    def test_wrong_prefix_sends_zero_signals(self):
        f = self.fixture
        with patch.object(recovery.signal, "pidfd_send_signal") as send:
            with self.assertRaisesRegex(ValueError, "original installed prefix"):
                recovery.exercise_recovery(f.api, f.initial_id, "synthetic", f.prefix / "other", f.directory, {},
                    1, lambda: None, f.stop, f.start, f.authority, f.completed)
            send.assert_not_called()

    def test_source_parent_symlink_rejected(self):
        f = self.fixture
        real = f.project_dir / "media"
        moved = f.directory / "synthetic-source-outside"
        real.rename(moved)
        real.symlink_to(moved, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "Symlink"):
            recovery.checkpoint(f.prefix, "synthetic", f.contract, required=True)

    def test_model_source_constant_disagreement_rejected(self):
        f = self.fixture
        path = f.prefix / "model-pack/manifest.json"
        pack = json.loads(path.read_text())
        pack["runtime"]["commit"] = "f" * 40
        write(path, pack)
        installed = f.prefix / "installation-receipt.json"
        value = json.loads(installed.read_text())
        value["model_manifest_sha256"] = sha(path)
        write(installed, value)
        with self.assertRaisesRegex(ValueError, "disagrees"):
            recovery.installed_contract(f.prefix)

    def test_corrupt_completed_checkpoint_sends_zero_signals(self):
        f = self.fixture
        write(f.work / "chunk-0000.json", {"transcription": [{"text": "changed"}]})
        with patch.object(recovery.signal, "pidfd_send_signal") as send:
            with self.assertRaisesRegex(ValueError, "checksum"):
                f.run()
            send.assert_not_called()

    def test_wrong_fingerprint_sends_zero_signals(self):
        f = self.fixture
        write(f.work / "resume.json", {**f.fingerprint, "chunk_seconds": 1})
        with patch.object(recovery.signal, "pidfd_send_signal") as send:
            with self.assertRaisesRegex(ValueError, "fingerprint"):
                f.run()
            send.assert_not_called()

    def test_completed_job_sends_zero_signals(self):
        f = self.fixture
        with patch.object(f.api, "request", return_value={"id": f.initial_id, "project_id": "synthetic", "kind": "transcribe", "status": "complete"}):
            with patch.object(recovery.signal, "pidfd_send_signal") as send:
                with self.assertRaisesRegex(ValueError, "ended"):
                    f.run()
                send.assert_not_called()

    def test_missed_chunk_trigger_sends_zero_signals(self):
        f = self.fixture
        f.start()
        write(f.work / "chunk-0001.receipt.json", {})
        with patch.object(recovery.signal, "pidfd_send_signal") as send:
            with self.assertRaisesRegex(ValueError, "Missed"):
                f.run()
            send.assert_not_called()

    def test_reused_invocation_sends_zero_signals(self):
        f = self.fixture
        with patch.object(recovery.signal, "pidfd_send_signal") as send:
            with self.assertRaisesRegex(ValueError, "one-shot"):
                f.run({"asr_recovery": {"injection_count": 1}})
            send.assert_not_called()

    def test_server_identity_changed_after_pidfd_sends_zero_signals(self):
        f = self.fixture
        f.start()
        original_open = os.pidfd_open
        with patch.object(recovery.os, "pidfd_open", side_effect=lambda *args: original_open(*args)):
            original_identity = recovery.process_identity
            calls = [0]
            def changed(pid):
                value = original_identity(pid)
                if pid == f.server.pid:
                    calls[0] += 1
                    if calls[0] >= 3:
                        return {**value, "start_ticks": value["start_ticks"] + 1}
                return value
            with patch.object(recovery, "process_identity", side_effect=changed):
                with patch.object(recovery.signal, "pidfd_send_signal") as send:
                    with self.assertRaisesRegex(ValueError, "identity changed"):
                        f.run()
                    send.assert_not_called()

    def test_restart_stale_token_fails_without_resume(self):
        f = self.fixture
        f.start()
        start = f.start
        def stale():
            start()
            f.api.token = "synthetic-old-token"
        with patch.object(f, "start", side_effect=stale):
            with self.assertRaisesRegex(ValueError, "fresh API token"):
                f.run()
        self.assertEqual(f.api.post_count, 0)

    def test_no_checkpoint_reuse_rejects_completed_resume(self):
        f = self.fixture
        f.start()
        completed = f.completed
        def without_reuse(job_id, timeout):
            result = completed(job_id, timeout)
            value = json.loads(f.project_path.read_text())
            value["transcription"]["resumed_chunks"] = 0
            write(f.project_path, value)
            return result
        with patch.object(f, "completed", side_effect=without_reuse):
            with self.assertRaisesRegex(ValueError, "reuse"):
                f.run()

    def test_changed_receipt_after_resume_rejected(self):
        f = self.fixture
        f.start()
        completed = f.completed
        def changed(job_id, timeout):
            result = completed(job_id, timeout)
            path = f.work / "chunk-0000.receipt.json"
            value = json.loads(path.read_text())
            value["elapsed_seconds"] = 999
            write(path, value)
            return result
        with patch.object(f, "completed", side_effect=changed):
            with self.assertRaisesRegex(ValueError, "checkpoint identity"):
                f.run()

    def test_native_resume_callback_protocol_is_distinct_and_one_shot(self):
        f = self.fixture
        f.start()
        called, receipt = [], {}
        def native_protocol_stub():
            called.append(True)
            return f.api.request("POST", "/api/projects/synthetic/transcribe", {}, expected=202)["job_id"]
        f.run(receipt, native_resume=native_protocol_stub)
        self.assertEqual(len(called), 1)
        self.assertEqual(f.api.post_count, 1)
        self.assertIn("native trusted", receipt["asr_recovery"]["resume_method"])

    def test_callback_reusing_interrupted_job_id_fails(self):
        f = self.fixture
        f.start()
        with self.assertRaisesRegex(ValueError, "distinct real job"):
            f.run(native_resume=lambda: f.initial_id)

    def test_restart_must_expose_interrupted_job_before_any_resume(self):
        f = self.fixture
        f.start()
        original_request = f.api.request
        def wrong(method, path, *args, **kwargs):
            value = original_request(method, path, *args, **kwargs)
            if method == "GET" and f.starts > 1:
                value["status"] = "failed"
            return value
        with patch.object(f.api, "request", side_effect=wrong):
            with self.assertRaisesRegex(ValueError, "interrupted recoverable"):
                f.run()
        self.assertEqual(f.api.post_count, 0)

    def test_manifest_and_launcher_changes_fail_closed(self):
        f = self.fixture
        path = f.prefix / "app/magic_transcript_editor/child_process.py"
        path.write_bytes(path.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "checksum"):
            recovery.installed_contract(f.prefix)

    def test_matching_rehashed_but_unreviewed_launcher_rejected(self):
        f = self.fixture
        app = f.prefix / "app"
        path = app / "magic_transcript_editor/child_process.py"
        path.write_bytes(path.read_bytes() + b"\n")
        manifest = json.loads((app / "app-manifest.json").read_text())
        for entry in manifest["files"]:
            if entry["path"] == "magic_transcript_editor/child_process.py":
                entry.update(sha256=sha(path), size_bytes=path.stat().st_size)
        write(app / "app-manifest.json", manifest)
        installation = json.loads((f.prefix / "installation-receipt.json").read_text())
        installation["application_manifest_sha256"] = sha(app / "app-manifest.json")
        write(f.prefix / "installation-receipt.json", installation)
        with self.assertRaisesRegex(ValueError, "Unreviewed parent-death"):
            recovery.installed_contract(f.prefix)

    def test_bounded_json_symlink_fifo_and_recursive_inputs_fail(self):
        root = self.fixture.directory
        regular = root / "regular.json"
        write(regular, {})
        link = root / "link.json"
        link.symlink_to(regular)
        with self.assertRaises(OSError): recovery.read_json(link)
        fifo = root / "fifo.json"
        os.mkfifo(fifo)
        with self.assertRaisesRegex(ValueError, "ordinary"): recovery.read_json(fifo)
        with self.assertRaisesRegex(ValueError, "bounded"): recovery.read_json(regular, limit=1)
        recursive = root / "recursive.json"
        recursive.write_text('{"a":' * 20000 + '0' + '}' * 20000)
        with self.assertRaisesRegex(ValueError, "Malformed"): recovery.read_json(recursive)


if __name__ == "__main__":
    unittest.main()
