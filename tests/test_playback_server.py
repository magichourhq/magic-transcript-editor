"""Actual local HTTP playback-copy integration on generated test video."""

import json
import shutil
import time
import unittest

from tests import test_server as server_tests


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class PlaybackHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server_tests.LocalHTTPTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        server_tests.LocalHTTPTests.tearDownClass.__func__(cls)

    setUp = server_tests.LocalHTTPTests.setUp
    tearDown = server_tests.LocalHTTPTests.tearDown
    request = server_tests.LocalHTTPTests.request
    json_request = server_tests.LocalHTTPTests.json_request
    import_media = server_tests.LocalHTTPTests.import_media
    portable = server_tests.LocalHTTPTests.portable
    archive_entries = server_tests.LocalHTTPTests.archive_entries

    def prepare(self, project):
        status, payload = self.json_request("POST", f"/api/projects/{project['id']}/prepare-playback", {})
        self.assertEqual(status, 202, payload)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            job = self.app.jobs.get(payload["job_id"])
            if job["status"] not in ("queued", "running"):
                return job
            time.sleep(.03)
        self.fail("Generated playback job did not finish in its bounded test time")

    def test_prepare_stream_range_head_and_portable_preserve_original_project(self):
        project = self.import_media()
        project_id = project["id"]
        before = self.app.projects.load(project_id)
        status, _ = self.json_request("GET", f"/api/projects/{project_id}/playback")
        self.assertEqual(status, 404)
        status, _ = self.json_request("POST", f"/api/projects/{project_id}/prepare-playback", {}, authenticated=False)
        self.assertEqual(status, 403)
        job = self.prepare(project)
        self.assertEqual(job["status"], "complete", job)
        self.assertEqual(self.app.projects.load(project_id), before)
        status, view = self.json_request("GET", f"/api/projects/{project_id}")
        self.assertEqual(status, 200)
        self.assertEqual(view["playback"]["status"], "ready")
        self.assertEqual(view["playback"]["source_sha256"], before["media"]["sha256"])
        status, headers, data = self.request("GET", f"/api/projects/{project_id}/playback", headers={"Range": "bytes=0-63"})
        self.assertEqual(status, 206)
        self.assertEqual(len(data), 64)
        self.assertIn("video/mp4", headers["content-type"])
        status, headers, data = self.request("HEAD", f"/api/projects/{project_id}/playback")
        self.assertEqual(status, 200)
        self.assertEqual(data, b"")
        self.assertEqual(int(headers["content-length"]), view["playback"]["bytes"])
        entries = self.archive_entries(self.portable(project))
        self.assertFalse(any(name.startswith(".work/") for name in entries))
        self.assertEqual(entries["media/source.mp4"], self.fixture)
        self.assertEqual(json.loads(entries["project.json"]), before)

    def test_changed_copy_is_not_served_and_repair_rebuilds_it(self):
        project = self.import_media()
        project_id = project["id"]
        self.assertEqual(self.prepare(project)["status"], "complete")
        directory = self.app.projects.directory(project_id)
        output = directory / ".work/playback-v1/playback.mp4"
        with output.open("ab") as handle:
            handle.write(b"changed playback artifact")
        status, _ = self.json_request("GET", f"/api/projects/{project_id}/playback")
        self.assertEqual(status, 404)
        self.assertEqual(self.prepare(project)["status"], "complete")
        status, _, payload = self.request("GET", f"/api/projects/{project_id}/playback")
        self.assertEqual(status, 200)
        self.assertNotIn(b"changed playback artifact", payload)

    def test_changed_original_blocks_old_copy_and_preparation(self):
        project = self.import_media()
        project_id = project["id"]
        self.assertEqual(self.prepare(project)["status"], "complete")
        before = self.app.projects.load(project_id)
        source = self.app.projects.directory(project_id) / before["media"]["file"]
        with source.open("ab") as handle:
            handle.write(b"changed original")
        status, _ = self.json_request("GET", f"/api/projects/{project_id}/playback")
        self.assertEqual(status, 404)
        job = self.prepare(project)
        self.assertEqual(job["status"], "failed")
        self.assertIn("checksum changed", job["error"])
        self.assertEqual(self.app.projects.load(project_id), before)


if __name__ == "__main__":
    unittest.main()
