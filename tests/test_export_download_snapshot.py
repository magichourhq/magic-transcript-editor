"""Real HTTP downloads must keep their completed inode during republication."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest import mock

from magic_transcript_editor import media
from magic_transcript_editor.server import EditorHandler

try:
    from tests import test_server as server_tests
except ImportError:
    import test_server as server_tests


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class ExportDownloadSnapshotTests(unittest.TestCase):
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
        view = self.import_media()
        project = self.app.projects.load(view["id"])
        directory = self.app.projects.directory(project["id"])
        output = directory / "exports"
        media.export_project(project, directory, output)
        return project, output

    def replacement_during_headers(self, method="GET", range_header=None):
        project, output = self.exported()
        exported = output / "cut-r0.mp4"
        original = exported.read_bytes()
        replacement = output / ".replacement.mp4"
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-i", str(exported), "-c", "copy",
            "-metadata", "comment=Completed staged media awaiting its other batch members", str(replacement),
        ], stdin=subprocess.DEVNULL, check=True, capture_output=True, timeout=30)
        self.assertNotEqual(replacement.read_bytes(), original)
        target = f"/api/projects/{project['id']}/files/cut-r0.mp4"
        real_headers = EditorHandler._headers
        promotions = []

        def publish_after_file_metadata(handler, status, mime, length, extra=None):
            if handler.server is self.server and handler.path == target and status in (200, 206):
                # Exactly the writer's protocol: exclusive lock, invalidate the
                # completion claim, replace a data file, then stop before marker.
                # This must remain possible while an earlier download streams.
                with media._export_publication_lock(output, True):
                    (output / "cut-r0-export.json").unlink()
                    os.replace(replacement, exported)
                promotions.append(True)
            return real_headers(handler, status, mime, length, extra)

        headers = {"Range": range_header} if range_header else None
        with mock.patch.object(EditorHandler, "_headers", new=publish_after_file_metadata):
            status, response_headers, body = self.request(method, target, headers=headers)
        self.assertEqual(promotions, [True])
        self.assertFalse((output / "cut-r0-export.json").exists())
        self.assertFalse(media.is_completed_export_file(output, "cut-r0.mp4", project))
        self.assertEqual(status, 206 if range_header else 200)
        if method == "HEAD":
            self.assertEqual(body, b"")
            self.assertEqual(int(response_headers["content-length"]), len(original))
        elif range_header:
            self.assertEqual(body, original[31:512])
            self.assertEqual(response_headers["content-range"], f"bytes 31-511/{len(original)}")
            self.assertEqual(int(response_headers["content-length"]), 481)
        else:
            self.assertEqual(body, original, "A request admitted for the old batch must read its opened inode")
            self.assertEqual(int(response_headers["content-length"]), len(original))
        # A later request must not acquire the new uncommitted generation.
        self.assertEqual(self.request("GET", target)[0], 404)

    def test_full_download_keeps_completed_inode_after_manifest_invalidated(self):
        self.replacement_during_headers()

    def test_range_download_uses_completed_inode_and_its_size(self):
        self.replacement_during_headers(range_header="bytes=31-511")

    def test_head_uses_completed_open_file_metadata(self):
        self.replacement_during_headers(method="HEAD")

    def test_malformed_deep_marker_hides_only_its_revision(self):
        project, output = self.exported()
        (output / "cut-r999-export.json").write_bytes(b"[" * 12000 + b"0" + b"]" * 12000)
        status, view = self.json_request("GET", f"/api/projects/{project['id']}")
        self.assertEqual(status, 200)
        self.assertIn("cut-r0.mp4", {entry["name"] for entry in view["files"]})
        self.assertFalse({entry["name"] for entry in view["files"]} & {"cut-r999.mp4", "cut-r999-export.json"})
        self.assertEqual(self.request("GET", f"/api/projects/{project['id']}/files/cut-r0.mp4")[0], 200)
        self.assertEqual(self.request("GET", f"/api/projects/{project['id']}/files/cut-r999.mp4")[0], 404)

    def test_opened_snapshot_closes_and_rejects_path_aliases(self):
        project, output = self.exported()
        with media.open_completed_export_file(output, "cut-r0.mp4", project) as handle:
            self.assertFalse(handle.closed)
            self.assertEqual(handle.read(32), (output / "cut-r0.mp4").read_bytes()[:32])
            # Lock must have been released before yielding the file descriptor.
            with media._export_publication_lock(output, True):
                pass
        self.assertTrue(handle.closed)
        for name in ("../cut-r0.mp4", "cut-r0.mp4/child", "cut-r0\\.mp4", "cut-r00.mp4", "native.mhte"):
            with self.subTest(name=name), self.assertRaises(FileNotFoundError):
                with media.open_completed_export_file(output, name, project):
                    self.fail("Path aliases cannot acquire a completed cut")

    def test_preview_and_native_files_keep_regular_range_and_head_handling(self):
        project, output = self.exported()
        for name, payload in (("preview-review.wav", (output / "cut-r0.wav").read_bytes()),
                              ("review-r0.mhte", b"PK\x03\x04Native test bytes")):
            with self.subTest(name=name):
                (output / name).write_bytes(payload)
                target = f"/api/projects/{project['id']}/files/{name}"
                status, headers, body = self.request("GET", target, headers={"Range": "bytes=0-7"})
                self.assertEqual(status, 206)
                self.assertEqual(body, payload[:8])
                self.assertEqual(headers["content-range"], f"bytes 0-7/{len(payload)}")
                status, headers, body = self.request("HEAD", target)
                self.assertEqual(status, 200)
                self.assertEqual(int(headers["content-length"]), len(payload))
                self.assertEqual(body, b"")


if __name__ == "__main__":
    unittest.main()
