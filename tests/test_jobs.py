"""Durable local queue tests with bounded fake work and no model inference."""

import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from magic_transcript_editor.domain import ProjectError, atomic_json
from magic_transcript_editor.jobs import JobManager
from magic_transcript_editor.media import Cancelled


class JobManagerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="mte-job-tests-")
        self.root = Path(self.temporary.name)
        self.manager = JobManager(self.root)

    def tearDown(self):
        self.manager.stop()
        self.temporary.cleanup()

    def wait_status(self, job_id, *statuses):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = self.manager.get(job_id)
            if job["status"] in statuses:
                return job
            threading.Event().wait(.01)
        self.fail(f"Job did not reach {statuses}: {self.manager.get(job_id)}")

    def test_completed_job_persists_result_revision_and_bounded_progress(self):
        def work(update, cancel):
            update(-10, "Starting")
            update(10, "Finishing")
            return {"retained_ranges": 2}

        job_id = self.manager.submit("export", "project", work, revision=7)
        job = self.wait_status(job_id, "complete")
        self.assertEqual(job["revision"], 7)
        self.assertEqual(job["result"], {"retained_ranges": 2})
        self.assertEqual(job["progress"], 1)
        self.assertIsNone(job["error"])
        self.assertIn("started_at", job)
        self.assertIn("finished_at", job)
        self.assertEqual(self.manager.active("project"), [])
        self.manager.stop()
        self.manager = JobManager(self.root)
        self.assertEqual(self.manager.get(job_id), job)

    def test_duplicate_running_job_is_reused_and_single_queue_can_cancel_waiting_job(self):
        entered, release = threading.Event(), threading.Event()

        def blocked(update, cancel):
            entered.set()
            self.assertTrue(release.wait(3), "Test did not release its bounded worker")
            return "first finished"

        first = self.manager.submit("transcribe", "one", blocked, revision=1)
        self.assertTrue(entered.wait(2))
        try:
            duplicate = self.manager.submit("transcribe", "one", lambda *_: self.fail("Duplicate work ran"), revision=2)
            self.assertEqual(duplicate, first)
            second = self.manager.submit("export", "two", lambda *_: self.fail("Cancelled queued work ran"))
            self.assertEqual(self.manager.get(second)["status"], "queued")
            self.manager.cancel(second)
            self.assertEqual({job["id"] for job in self.manager.active("one")}, {first})
        finally:
            release.set()
        self.assertEqual(self.wait_status(first, "complete")["result"], "first finished")
        cancelled = self.wait_status(second, "cancelled")
        self.assertIn("before starting", cancelled["message"])
        self.assertIsNone(cancelled["result"])

    def test_running_cancel_is_reported_and_does_not_become_complete(self):
        entered = threading.Event()

        def cooperative(update, cancel):
            entered.set()
            if not cancel.wait(3):
                raise RuntimeError("Bounded cancellation test timed out")
            raise Cancelled("Test cancellation preserved completed chunks")

        job_id = self.manager.submit("transcribe", "project", cooperative)
        self.assertTrue(entered.wait(2))
        self.manager.cancel(job_id)
        job = self.wait_status(job_id, "cancelled")
        self.assertIn("preserved completed chunks", job["message"])
        self.assertIsNone(job["result"])
        self.assertIn("finished_at", job)

    def test_failure_preserves_error_receipt_and_get_returns_a_copy(self):
        def fail(update, cancel):
            raise ValueError("Synthetic recoverable failure")

        job_id = self.manager.submit("export", "project", fail)
        job = self.wait_status(job_id, "failed")
        self.assertEqual(job["error"], "Synthetic recoverable failure")
        self.assertIsNone(job["result"])
        job["status"] = "complete"
        self.assertEqual(self.manager.get(job_id)["status"], "failed")
        with self.assertRaises(ProjectError):
            self.manager.get("unknown")

    def test_restart_marks_only_unfinished_receipts_interrupted(self):
        self.manager.stop()
        originals = {}
        for index, status in enumerate(("queued", "running", "complete", "failed", "cancelled")):
            job_id = f"{index:032x}"
            job = {"id": job_id, "kind": "transcribe", "project_id": "project", "revision": 3,
                   "status": status, "progress": .4, "message": "Saved receipt", "created_at": "2026-12-02T00:00:00Z",
                   "result": {"completed_chunks": 2} if status == "complete" else None, "error": None}
            originals[job_id] = job
            atomic_json(self.root / f"{job_id}.json", job)
        (self.root / "invalid.json").write_text("{partial", encoding="utf-8")
        self.manager = JobManager(self.root)
        for job_id, original in originals.items():
            with self.subTest(status=original["status"]):
                loaded = self.manager.get(job_id)
                saved = json.loads((self.root / f"{job_id}.json").read_text(encoding="utf-8"))
                self.assertEqual(loaded, saved)
                if original["status"] in ("queued", "running"):
                    self.assertEqual(loaded["status"], "interrupted")
                    self.assertIn("interrupted_detected_at", loaded)
                    self.assertIn("Resume", loaded["message"])
                    self.assertIsNone(loaded["result"])
                    self.assertEqual(loaded["progress"], .4)
                else:
                    self.assertEqual(loaded, original)
        self.assertEqual(self.manager.active("project"), [])

    def test_stop_cancels_owned_running_work_before_returning(self):
        entered = threading.Event()

        def cooperative(update, cancel):
            entered.set()
            if not cancel.wait(3):
                raise RuntimeError("Bounded stop test timed out")
            raise Cancelled("Server stopped; resumable work preserved")

        job_id = self.manager.submit("transcribe", "project", cooperative)
        self.assertTrue(entered.wait(2))
        self.manager.stop()
        self.assertEqual(self.manager.get(job_id)["status"], "cancelled")
        self.assertEqual(self.manager.events, {})

    def test_latest_job_is_scoped_and_returned_as_a_copy(self):
        first = self.manager.submit("transcribe", "one", lambda *_: None)
        self.wait_status(first, "complete")
        second = self.manager.submit("transcribe", "one", lambda *_: None)
        self.wait_status(second, "complete")
        self.manager.submit("export", "one", lambda *_: None)
        self.assertEqual(self.manager.latest("one", "transcribe")["id"], second)
        self.assertIsNone(self.manager.latest("two", "transcribe"))
        saved = self.manager.latest("one", "transcribe")
        saved["status"] = "failed"
        self.assertEqual(self.manager.latest("one", "transcribe")["status"], "complete")


if __name__ == "__main__":
    unittest.main()
