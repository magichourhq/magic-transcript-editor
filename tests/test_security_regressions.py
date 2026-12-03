"""Portable import regressions found in the second independent review.

The fixture is generated test video, not recognition or interview ground truth.
Each test runs its own ephemeral HTTP server and removes its own temporary state.
"""

import copy
import hashlib
import json
import shutil
import subprocess
import unittest

from magic_transcript_editor.media import export_project, probe_media
from tests import test_server as server_tests


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg and ffprobe are required")
class PortableImportSecurityTests(unittest.TestCase):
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
    transcript_project = server_tests.LocalHTTPTests.transcript_project
    portable = server_tests.LocalHTTPTests.portable
    archive_entries = server_tests.LocalHTTPTests.archive_entries
    archive_bytes = server_tests.LocalHTTPTests.archive_bytes
    assert_rejected_archive_is_clean = server_tests.LocalHTTPTests.assert_rejected_archive_is_clean

    def changed_project_archive(self, entries, project):
        project_bytes = json.dumps(project).encode("utf-8")
        checksums = json.loads(entries["checksums.json"])
        checksums["project.json"] = hashlib.sha256(project_bytes).hexdigest()
        return self.archive_bytes({**entries, "project.json": project_bytes,
                                   "checksums.json": json.dumps(checksums).encode("utf-8")})

    def test_missing_legacy_media_fields_are_probed_before_project_is_accepted(self):
        original = self.transcript_project()
        entries = self.archive_entries(self.portable(original))
        project = json.loads(entries["project.json"])
        canonical = ("has_video", "width", "height", "fps", "fps_fraction", "bytes",
                     "audio_sample_rate", "audio_channels", "source_start_time",
                     "audio_start_time", "video_start_time", "video_codec", "audio_codec")
        expected = {key: project["media"][key] for key in canonical}
        for key in canonical:
            project["media"].pop(key)
        status, payload = self.json_request("POST", "/api/projects/open", self.changed_project_archive(entries, project))
        self.assertEqual(status, 201, payload)
        accepted = self.app.projects.load(payload["project"]["id"])
        self.assertEqual({key: accepted["media"].get(key) for key in canonical}, expected,
                         "Accepted native projects must carry canonical actual media metadata")
        directory = self.app.projects.directory(accepted["id"])
        result = export_project(accepted, directory, directory / "exports")
        self.assertIn("cut-r1.mp4", {item["name"] for item in result["files"]})
        actual = probe_media(directory / "exports" / "cut-r1.mp4")
        self.assertTrue(actual["has_video"])
        self.assertAlmostEqual(actual["duration"], original["media"]["duration"], places=2)

    def test_equal_but_noncanonical_numeric_media_fields_do_not_survive_import(self):
        entries = self.archive_entries(self.portable(self.transcript_project()))
        project = json.loads(entries["project.json"])
        self.assertEqual(project["media"]["audio_channels"], 1)
        project["media"]["audio_channels"] = True
        status, payload = self.json_request("POST", "/api/projects/open", self.changed_project_archive(entries, project))
        self.assertEqual(status, 201, payload)
        accepted = self.app.projects.load(payload["project"]["id"])
        self.assertIs(type(accepted["media"]["audio_channels"]), int,
                      "Boolean equality must not preserve invalid channel metadata")
        self.assertEqual(accepted["media"]["audio_channels"], 1)


    def test_historical_speaker_maps_must_support_immutable_source_words(self):
        entries = self.archive_entries(self.portable(self.transcript_project()))
        project = json.loads(entries["project.json"])
        for stack in ("past", "future"):
            with self.subTest(stack=stack):
                invalid = copy.deepcopy(project)
                snapshot = copy.deepcopy(project["edits"])
                snapshot["speakers"] = {"s2": "Only the other source speaker"}
                invalid["history"][stack] = [snapshot]
                self.assert_rejected_archive_is_clean(self.changed_project_archive(entries, invalid))

    def test_attribution_must_be_valid_utf8_before_project_is_accepted(self):
        entries = self.archive_entries(self.portable(self.transcript_project()))
        self.assert_rejected_archive_is_clean(self.archive_bytes({**entries, "ATTRIBUTION.txt": b"\xff\xfe invalid utf-8"}))


    def test_legacy_non_25fps_project_and_utf8_attribution_reopen_without_loss(self):
        source = self.sandbox / "legacy-30fps.mp4"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=160x90:r=30:d=1",
             "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=1", "-shortest",
             "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", "-pix_fmt", "yuv420p",
             "-c:a", "aac", str(source)], check=True, capture_output=True, timeout=30,
        )
        status, payload = self.json_request("POST", "/api/projects/import?filename=legacy-30fps.mp4", source.read_bytes())
        self.assertEqual(status, 201, payload)
        original = payload["project"]
        entries = self.archive_entries(self.portable(original))
        project = json.loads(entries["project.json"])
        self.assertEqual(project["media"]["fps"], 30)
        project["media"].pop("fps")
        project["media"].pop("fps_fraction")
        attribution = "Interview: Zoë, CC BY 3.0.\r\nAttribution preserved exactly.\n".encode("utf-8")
        entries["ATTRIBUTION.txt"] = attribution
        status, payload = self.json_request("POST", "/api/projects/open", self.changed_project_archive(entries, project))
        self.assertEqual(status, 201, payload)
        accepted = self.app.projects.load(payload["project"]["id"])
        self.assertEqual(accepted["media"]["fps"], 30)
        self.assertEqual(accepted["media"]["fps_fraction"], "30/1")
        self.assertEqual(accepted["media"]["name"], project["media"]["name"])
        self.assertEqual(accepted["media"]["duration"], project["media"]["duration"])
        self.assertEqual(accepted["media"]["sha256"], project["media"]["sha256"])
        self.assertEqual(accepted["words"], project["words"])
        self.assertEqual(accepted["edits"], project["edits"])
        directory = self.app.projects.directory(accepted["id"])
        self.assertEqual((directory / "ATTRIBUTION.txt").read_bytes(), attribution)


if __name__ == "__main__":
    unittest.main()
