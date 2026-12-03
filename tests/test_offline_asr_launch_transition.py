"""A reviewed pre-exec launcher is pending, never a crash-injection target."""
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import offline_asr_recovery as recovery


class RecognizerLaunchTransitionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mte-asr-launch-state-")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        (self.work / "chunk-0001.wav").write_bytes(b"tiny non-media protocol marker")
        self.owner = {"pid": 123456780, "namespace": "net:[123456789]", "cwd": "/owned/installed/app"}
        self.contract = {"runtime": "/owned/installed/model-pack/whisper-cli",
                         "model": "/owned/installed/model-pack/ggml-small.en-q5_1.bin",
                         "python": "/usr/bin/python3.12"}
        self.child = {"pid": 123456781, "uid": os.getuid(), "state": "R", "ppid": self.owner["pid"],
                      "pgid": 123456781, "sid": 123456781, "namespace": self.owner["namespace"], "start_ticks": 100}
        self.args = [self.contract["runtime"], "-m", self.contract["model"], "-f", str(self.work / "chunk-0001.wav"),
                     "-l", "en", "-t", "2", "-ojf", "-ml", "1", "-sow", "-of", str(self.work / "chunk-0001.recognition")]
        self.ready = {**self.child, "executable": self.contract["runtime"], "argv": self.args}
        self.pending = {**self.child, "executable": self.contract["python"], "argv": [self.contract["python"],
                        "/owned/installed/app/magic_transcript_editor/child_process.py", str(self.owner["pid"]), *self.args]}

    def observe(self, identities):
        with patch.object(Path, "iterdir", return_value=iter([Path("/proc/123456781")])), \
             patch.object(recovery, "process_clock", return_value=self.child), \
             patch.object(recovery, "process_identity", side_effect=identities), \
             patch.object(recovery.signal, "pidfd_send_signal", side_effect=AssertionError("observation must not signal")):
            return recovery.active_recognizer(self.owner, {"work": str(self.work)}, self.contract)

    def test_exact_reviewed_launcher_is_pending_and_never_ready(self):
        self.assertIsNone(self.observe([self.pending]))

    def test_actual_recognizer_tuple_is_ready(self):
        self.assertEqual(self.observe([self.ready]), self.ready)

    def test_exec_split_executable_and_argv_get_one_coherent_fresh_read(self):
        for split in ({**self.ready, "executable": self.contract["python"]},
                      {**self.pending, "executable": self.contract["runtime"]}):
            with self.subTest(split=split):
                self.assertEqual(self.observe([split, self.ready]), self.ready)
                self.assertIsNone(self.observe([split, self.pending]))

    def test_stable_unknown_executable_or_launcher_arguments_are_rejected(self):
        for unknown in ({**self.pending, "argv": [*self.pending["argv"], "--foreign"]},
                        {**self.pending, "executable": "/unrelated/python"},
                        {**self.ready, "argv": [*self.args[:-1], "/another/project/chunk-0001.recognition"]}):
            with self.subTest(unknown=unknown), self.assertRaisesRegex(ValueError, "exact next"):
                self.observe([unknown, unknown])

    def test_changed_pid_identity_or_nonprivate_child_is_rejected(self):
        split = {**self.ready, "executable": self.contract["python"]}
        for change in ({"start_ticks": 200}, {"namespace": "net:[999]"}, {"ppid": 1}, {"uid": 0}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "identity changed"):
                self.observe([split, {**self.ready, **change}])
        with self.assertRaisesRegex(ValueError, "private"):
            self.observe([{**self.pending, "pgid": 12}])

    def test_finished_next_chunk_is_not_an_active_injection_trigger(self):
        (self.work / "chunk-0001.receipt.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "Missed first-chunk"):
            self.observe([self.ready])


if __name__ == "__main__":
    unittest.main()
