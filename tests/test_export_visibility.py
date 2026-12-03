"""Incomplete export batches are never advertised through the actual API."""

import json
import shutil
import unittest

from magic_transcript_editor.media import export_project
from tests import test_server as server_tests


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class ExportVisibilityHTTPTests(unittest.TestCase):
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

    def exported(self):
        project = self.import_media()
        saved = self.app.projects.load(project["id"])
        directory = self.app.projects.directory(project["id"])
        export_project(saved, directory, directory / "exports")
        return saved, directory / "exports"

    def assert_hidden(self, project):
        status, view = self.json_request("GET", f"/api/projects/{project['id']}")
        self.assertEqual(status, 200)
        self.assertFalse([item for item in view["files"] if item["name"].startswith("cut-r")])
        for name in ("cut-r0.mp4", "cut-r0.srt", "cut-r0-export.json"):
            status, _ = self.json_request("GET", f"/api/projects/{project['id']}/files/{name}")
            self.assertEqual(status, 404)

    def test_missing_completion_marker_hides_whole_batch_until_successful_retry(self):
        project, output = self.exported()
        status, _, body = self.request("GET", f"/api/projects/{project['id']}/files/cut-r0.mp4")
        self.assertEqual(status, 200)
        self.assertGreater(len(body), 1000)
        (output / "cut-r0-export.json").unlink()
        self.assert_hidden(project)
        export_project(project, self.app.projects.directory(project["id"]), output)
        status, view = self.json_request("GET", f"/api/projects/{project['id']}")
        self.assertEqual(status, 200)
        self.assertIn("cut-r0.mp4", {item["name"] for item in view["files"]})
        self.assertEqual(self.app.projects.load(project["id"]), project)

    def test_incomplete_sidecar_hides_whole_batch(self):
        project, output = self.exported()
        (output / "cut-r0.srt").write_bytes(b"interrupted sidecar")
        self.assert_hidden(project)

    def test_legacy_completed_manifest_without_render_version_is_readable(self):
        project, output = self.exported()
        marker = output / "cut-r0-export.json"
        receipt = json.loads(marker.read_text())
        receipt.pop("render_version", None)
        marker.write_text(json.dumps(receipt))
        status, view = self.json_request("GET", f"/api/projects/{project['id']}")
        self.assertEqual(status, 200)
        self.assertIn("cut-r0.mp4", {item["name"] for item in view["files"]})


if __name__ == "__main__":
    unittest.main()
