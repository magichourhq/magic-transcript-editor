"""Recorder ownership checks without launching or signalling any process."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import record_workflow_handoff as recorder


class RecorderLaunchIdentityTests(unittest.TestCase):
    def setUp(self):
        self.registry = recorder.OwnedProcesses("synthetic-run", {})
        self.child = SimpleNamespace(pid=123456789, poll=lambda: None)
        self.identity = {"pid": self.child.pid, "marker": "synthetic-run", "group": self.child.pid,
                         "start_ticks": 1234, "state": "S"}

    def test_transient_procfs_launch_gap_still_requires_actual_marker_and_private_group(self):
        pending = {**self.identity, "marker": None}
        with patch.object(recorder, "proc_info", side_effect=[None, pending, self.identity]), \
             patch.object(recorder.time, "sleep"):
            self.registry.remember(self.child, "synthetic launch")
        self.assertEqual(self.registry.known[self.child.pid], self.identity)
        self.assertEqual(self.registry.private_groups, {self.child.pid})

    def test_foreign_marker_is_rejected_and_never_adopted(self):
        with patch.object(recorder, "proc_info", return_value={**self.identity, "marker": "different-run"}):
            with self.assertRaisesRegex(RuntimeError, "different process marker"):
                self.registry.remember(self.child, "synthetic launch")
        self.assertEqual(self.registry.known, {})

    def test_exited_child_is_rejected_without_waiting_for_reused_pid(self):
        exited = SimpleNamespace(pid=self.child.pid, poll=lambda: 1)
        with patch.object(recorder, "proc_info", return_value=None), patch.object(recorder.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "exited before process identity"):
                self.registry.remember(exited, "synthetic launch")
        sleep.assert_not_called()
        self.assertEqual(self.registry.known, {})

    def test_marker_alone_cannot_authorize_a_shared_process_group(self):
        with patch.object(recorder, "proc_info", return_value={**self.identity, "group": 987654321}):
            with self.assertRaisesRegex(RuntimeError, "private session group"):
                self.registry.remember(self.child, "synthetic launch")
        self.assertEqual(self.registry.private_groups, set())


if __name__ == "__main__":
    unittest.main()
