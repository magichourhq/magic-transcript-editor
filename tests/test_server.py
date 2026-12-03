"""Actual loopback HTTP and portable-project integration tests.

All state and synthetic media stay in disposable test directories. These tests
do not contact the live editor, call model inference, or claim interview quality.
"""

import copy
import hashlib
import http.client
import io
import json
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import unittest
import zipfile

from magic_transcript_editor import domain
from magic_transcript_editor.server import EditorApp, LocalServer


MODEL_PACK = Path(__file__).resolve().parents[1] / "model-pack"


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg and ffprobe are required")
class LocalHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture_directory = tempfile.TemporaryDirectory(prefix="mte-http-fixture-")
        cls.fixture_path = Path(cls.fixture_directory.name) / "two-speaker-test.mp4"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=c=purple:s=160x90:r=25:d=5",
             "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=5", "-shortest",
             "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-movflags", "+faststart", str(cls.fixture_path)],
            check=True, capture_output=True, timeout=30,
        )
        cls.fixture = cls.fixture_path.read_bytes()

    @classmethod
    def tearDownClass(cls):
        cls.fixture_directory.cleanup()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="mte-http-state-")
        self.sandbox = Path(self.temporary.name)
        self.app = EditorApp(self.sandbox / "data", MODEL_PACK)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.app.jobs.stop()
        self.assertFalse(self.thread.is_alive(), "The test-owned HTTP server did not stop")
        self.temporary.cleanup()

    def request(self, method, path, body=None, headers=None, authenticated=True):
        request_headers = {"Connection": "close"}
        if method == "POST" and authenticated:
            request_headers["X-MTE-Token"] = self.app.token
        if isinstance(body, dict):
            body = json.dumps(body, allow_nan=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        request_headers.update(headers or {})
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        try:
            connection.request(method, path, body=body, headers=request_headers)
            response = connection.getresponse()
            return response.status, {key.lower(): value for key, value in response.getheaders()}, response.read()
        finally:
            connection.close()

    def json_request(self, method, path, body=None, **kwargs):
        status, headers, payload = self.request(method, path, body, **kwargs)
        self.assertIn("application/json", headers["content-type"])
        return status, json.loads(payload)

    def import_media(self):
        status, payload = self.json_request("POST", "/api/projects/import?filename=two-speaker-test.mp4", self.fixture)
        self.assertEqual(status, 201, payload)
        return payload["project"]

    def transcript_project(self):
        view = self.import_media()
        project = self.app.projects.load(view["id"])
        words = [
            {"text": word, "start": .05 + index * .45, "end": .4 + index * .45,
             "speaker": "s1" if index < 5 else "s2"}
            for index, word in enumerate("Hello Ada explains colour then Grace restores the original clip".split())
        ]
        project = domain.set_transcript(project, words, {"model": "synthetic test anchors", "timing_warning_words": 0})
        self.app.projects.save(project)
        return self.app.project_view(project["id"])

    def test_interrupted_transcription_exposes_recovery_without_claiming_cached_results_valid(self):
        view = self.import_media()
        job = {"id": "stopped-job", "kind": "transcribe", "project_id": view["id"],
               "status": "interrupted", "created_at": "2026-12-02T00:00:00Z"}
        with self.app.jobs.lock:
            self.app.jobs.jobs[job["id"]] = job
        work = self.app.projects.directory(view["id"]) / ".work/transcription-v1"
        work.mkdir(parents=True)
        (work / "resume.json").write_text("{}")
        status, restored = self.json_request("GET", f"/api/projects/{view['id']}")
        self.assertEqual(status, 200)
        recovery = restored["transcription_recovery"]
        self.assertTrue(recovery["can_resume"])
        self.assertEqual(recovery["status"], "interrupted")
        self.assertIn("checked before reuse", recovery["message"])
        self.assertNotIn("completed_sections", recovery)

    def edit(self, project, action, **arguments):
        status, payload = self.json_request(
            "POST", f"/api/projects/{project['id']}/edit",
            {"revision": project["revision"], "action": action, **arguments},
        )
        self.assertEqual(status, 200, payload)
        return payload["project"]

    def portable(self, project):
        status, headers, payload = self.request("GET", f"/api/projects/{project['id']}/portable")
        self.assertEqual(status, 200)
        self.assertIn("attachment;", headers["content-disposition"])
        self.assertEqual(headers["content-type"], "application/zip")
        return payload

    def archive_entries(self, payload):
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            return {item.filename: archive.read(item.filename) for item in archive.infolist()}

    def archive_bytes(self, entries, extra_info=None):
        target = io.BytesIO()
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED) as archive:
            for name, value in entries.items():
                archive.writestr(name, value)
            if extra_info:
                archive.writestr(*extra_info)
        return target.getvalue()

    def assert_rejected_archive_is_clean(self, payload):
        before_projects = set(self.app.projects.root.iterdir())
        before_files = {path.relative_to(self.sandbox) for path in self.sandbox.rglob("*")}
        status, result = self.json_request("POST", "/api/projects/open", payload)
        self.assertEqual(status, 400, result)
        self.assertIn("message", result)
        self.assertEqual(set(self.app.projects.root.iterdir()), before_projects)
        self.assertEqual({path.relative_to(self.sandbox) for path in self.sandbox.rglob("*")}, before_files)
        self.assertFalse(list(self.app.root.glob("*.partial")))

    def test_bootstrap_reports_real_local_runtime_without_inference(self):
        status, payload = self.json_request("GET", "/api/bootstrap")
        self.assertEqual(status, 200)
        self.assertEqual(payload["token"], self.app.token)
        self.assertEqual(payload["projects"], [])
        self.assertTrue(payload["runtime"]["ready"], payload["runtime"])
        self.assertEqual(payload["runtime"]["language"], "English")

    def test_raw_import_persists_media_prefix_and_original_bytes(self):
        project = self.import_media()
        stored = self.app.projects.load(project["id"])
        self.assertEqual(stored["media"]["file"], "media/source.mp4")
        self.assertEqual(domain.validate_project(stored), stored)
        self.assertEqual(stored["media"]["sha256"], hashlib.sha256(self.fixture).hexdigest())
        self.assertEqual(project["words"], [])
        self.assertTrue(project["media"]["has_video"])
        self.assertAlmostEqual(project["media"]["duration"], 5, places=2)
        source = self.app.projects.directory(project["id"]) / stored["media"]["file"]
        self.assertEqual(source.read_bytes(), self.fixture)
        status, _, payload = self.request("GET", f"/api/projects/{project['id']}/media")
        self.assertEqual(status, 200)
        self.assertEqual(payload, self.fixture)

    def test_import_bad_extension_or_invalid_media_leaves_no_project(self):
        for filename, content in (("not-media.txt", b"text"), ("invalid.mp4", b"not valid video")):
            with self.subTest(filename=filename):
                status, payload = self.json_request("POST", "/api/projects/import?filename=" + filename, content)
                self.assertEqual(status, 400, payload)
                self.assertEqual(list(self.app.projects.root.iterdir()), [])

    def test_static_assets_are_local_and_set_browser_security_headers(self):
        for path in ("/", "/app.js", "/styles.css", "/mark.svg"):
            with self.subTest(path=path):
                status, headers, payload = self.request("GET", path)
                self.assertEqual(status, 200)
                self.assertTrue(payload)
                self.assertEqual(int(headers["content-length"]), len(payload))
                self.assertEqual(headers["x-content-type-options"], "nosniff")
                self.assertEqual(headers["cache-control"], "no-store")
                self.assertIn("connect-src 'self'", headers["content-security-policy"])
        for path in ("/../README.md", "/static/../README.md", "/%2e%2e/README.md"):
            status, _ = self.json_request("GET", path)
            self.assertEqual(status, 404)

    def test_mutations_require_the_session_token(self):
        path = "/api/projects/import?filename=interview.mp4"
        for headers in ({}, {"X-MTE-Token": "incorrect"}):
            with self.subTest(headers=headers):
                status, payload = self.json_request("POST", path, self.fixture, headers=headers, authenticated=False)
                self.assertEqual(status, 403, payload)
        self.assertEqual(list(self.app.projects.root.iterdir()), [])
        self.import_media()

    def test_host_and_origin_checks_reject_remote_or_forged_requests(self):
        for headers in (
            {"Host": "example.com"},
            {"Host": "127.0.0.1:1"},
            {"Origin": "https://example.com"},
            {"Origin": "null"},
            {"Origin": "http://127.0.0.1.evil.example"},
        ):
            with self.subTest(headers=headers):
                for method, path, body in (("GET", "/api/projects", None), ("POST", "/api/projects/import?filename=a.mp4", self.fixture)):
                    status, payload = self.json_request(method, path, body, headers=headers)
                    self.assertEqual(status, 403, payload)
        status, _ = self.json_request("GET", "/api/projects", headers={"Origin": f"http://localhost:{self.server.server_port}"})
        self.assertEqual(status, 200)
        self.assertEqual(list(self.app.projects.root.iterdir()), [])

    def test_media_range_full_closed_open_and_suffix_requests(self):
        project = self.import_media()
        path = f"/api/projects/{project['id']}/media"
        total = len(self.fixture)
        for header, start, end in (("bytes=0-127", 0, 127), ("bytes=128-", 128, total - 1), ("bytes=-37", total - 37, total - 1), (f"bytes={total - 10}-{total + 99}", total - 10, total - 1), (f"bytes=-{total + 10}", 0, total - 1)):
            with self.subTest(header=header):
                status, headers, body = self.request("GET", path, headers={"Range": header})
                self.assertEqual(status, 206)
                self.assertEqual(headers["content-range"], f"bytes {start}-{end}/{total}")
                self.assertEqual(headers["accept-ranges"], "bytes")
                self.assertEqual(int(headers["content-length"]), end - start + 1)
                self.assertEqual(body, self.fixture[start:end + 1])

    def test_media_invalid_range_requests_return_416(self):
        project = self.import_media()
        path = f"/api/projects/{project['id']}/media"
        for header in ("bytes=", "bytes=-", "bytes=2-1", f"bytes={len(self.fixture)}-", "bytes=-0", "bytes=0-1,3-4", "items=0-1", "bytes=a-b"):
            with self.subTest(header=header):
                status, headers, body = self.request("GET", path, headers={"Range": header})
                self.assertEqual(status, 416)
                self.assertEqual(headers["content-range"], f"bytes */{len(self.fixture)}")
                self.assertEqual(body, b"")

    def test_head_media_and_static_files_return_headers_without_a_body(self):
        project = self.import_media()
        for path, headers, expected_length, expected_status in (
            (f"/api/projects/{project['id']}/media", {}, len(self.fixture), 200),
            (f"/api/projects/{project['id']}/media", {"Range": "bytes=20-39"}, 20, 206),
            ("/app.js", {}, (self.app.static / "app.js").stat().st_size, 200),
        ):
            with self.subTest(path=path, headers=headers):
                status, response_headers, body = self.request("HEAD", path, headers=headers)
                self.assertEqual(status, expected_status)
                self.assertEqual(int(response_headers["content-length"]), expected_length)
                self.assertEqual(body, b"")

    def test_head_json_and_error_routes_do_not_write_body_bytes_to_the_socket(self):
        # http.client deliberately hides HEAD response bodies, so inspect the
        # actual wire bytes to catch payloads that would corrupt keep-alive.
        for path, expected_status in (("/api/projects", 200), ("/missing-page", 404)):
            with self.subTest(path=path):
                with socket.create_connection(("127.0.0.1", self.server.server_port), timeout=5) as connection:
                    connection.settimeout(5)
                    connection.sendall((f"HEAD {path} HTTP/1.1\r\nHost: 127.0.0.1:{self.server.server_port}\r\nConnection: close\r\n\r\n").encode("ascii"))
                    response = bytearray()
                    while True:
                        block = connection.recv(4096)
                        if not block:
                            break
                        response.extend(block)
                headers, separator, body = bytes(response).partition(b"\r\n\r\n")
                self.assertTrue(headers.startswith(f"HTTP/1.1 {expected_status}".encode("ascii")), headers)
                self.assertTrue(separator)
                self.assertEqual(body, b"", "HEAD must advertise the GET representation without writing its body")

    def test_stale_edit_returns_409_and_preserves_the_committed_state(self):
        project = self.transcript_project()
        changed = self.edit(project, "cut", word_ids=[4, 5])
        status, payload = self.json_request("POST", f"/api/projects/{project['id']}/edit", {"revision": project["revision"], "action": "correct", "word_ids": [1], "text": "Changed"})
        self.assertEqual(status, 409, payload)
        status, saved = self.json_request("GET", f"/api/projects/{project['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(saved, changed)

    def test_portable_roundtrip_preserves_source_anchors_cuts_captions_and_both_history_stacks(self):
        project = self.transcript_project()
        project = self.edit(project, "correct", word_ids=[3], text="color")
        project = self.edit(project, "cut", word_ids=[4, 5])
        project = self.edit(project, "rename_speaker", speaker="s1", name="Ada")
        project = self.edit(project, "rename_speaker", speaker="s2", name="Grace")
        cue = project["caption_cues"][-1]
        project = self.edit(project, "caption", cue_id=cue["id"], text="Caption text: café 世界", start=cue["start"], end=cue["end"])
        project = self.edit(project, "cut", word_ids=[9])
        project = self.edit(project, "undo")
        original_state = self.app.projects.load(project["id"])
        self.assertTrue(original_state["history"]["past"])
        self.assertTrue(original_state["history"]["future"])
        payload = self.portable(project)
        entries = self.archive_entries(payload)
        self.assertEqual(entries["media/source.mp4"], self.fixture)
        self.assertEqual(set(entries), {"project.json", "media/source.mp4", "checksums.json", "README.txt"})
        checksums = json.loads(entries["checksums.json"])
        for name in ("project.json", "media/source.mp4"):
            self.assertEqual(checksums[name], hashlib.sha256(entries[name]).hexdigest())
        status, opened = self.json_request("POST", "/api/projects/open", payload)
        self.assertEqual(status, 201, opened)
        reopened = opened["project"]
        self.assertNotEqual(reopened["id"], project["id"])
        reopened_state = self.app.projects.load(reopened["id"])
        for key in original_state:
            if key not in ("id", "updated_at"):
                self.assertEqual(reopened_state[key], original_state[key], key)
        for key in ("words", "cuts", "ranges", "duration", "caption_cues", "speakers", "history"):
            self.assertEqual(reopened[key], project[key], key)
        self.assertEqual((self.app.projects.directory(reopened["id"]) / "media/source.mp4").read_bytes(), self.fixture)
        redone_original = self.edit(project, "redo")
        redone_reopened = self.edit(reopened, "redo")
        for key in ("words", "ranges", "duration", "caption_cues", "speakers", "history"):
            self.assertEqual(redone_reopened[key], redone_original[key], key)

    def test_portable_traversal_absolute_symlink_duplicate_and_unknown_entries_fail_cleanly(self):
        entries = self.archive_entries(self.portable(self.transcript_project()))
        for name in ("../outside.txt", "../../outside.txt", "/tmp/mte-outside.txt", "media\\outside.txt", "unsupported.txt"):
            with self.subTest(name=name):
                self.assert_rejected_archive_is_clean(self.archive_bytes({**entries, name: b"must not be written"}))
        symlink = zipfile.ZipInfo("link")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        self.assert_rejected_archive_is_clean(self.archive_bytes(entries, (symlink, b"../../outside.txt")))
        self.assert_rejected_archive_is_clean(self.archive_bytes(entries, ("project.json", entries["project.json"])))

    def test_portable_metadata_source_and_checksum_tampering_fail_cleanly(self):
        entries = self.archive_entries(self.portable(self.transcript_project()))
        for name, value in (("project.json", entries["project.json"] + b" "), ("media/source.mp4", entries["media/source.mp4"] + b"tampered"), ("checksums.json", b"{}")):
            with self.subTest(name=name):
                self.assert_rejected_archive_is_clean(self.archive_bytes({**entries, name: value}))

    def test_portable_non_object_checksum_metadata_is_a_validation_error(self):
        entries = self.archive_entries(self.portable(self.transcript_project()))
        for value in ([], None, "checksum table", 7):
            with self.subTest(value=value):
                self.assert_rejected_archive_is_clean(self.archive_bytes({**entries, "checksums.json": json.dumps(value).encode("utf-8")}))

    def test_portable_rejects_compressed_media_before_extracting_it(self):
        entries = self.archive_entries(self.portable(self.transcript_project()))
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            for name, value in entries.items():
                archive.writestr(name, value, compress_type=zipfile.ZIP_DEFLATED if name.startswith("media/") else zipfile.ZIP_STORED)
        self.assert_rejected_archive_is_clean(output.getvalue())

    def test_portable_metadata_must_match_actual_media_even_with_recomputed_checksums(self):
        entries = self.archive_entries(self.portable(self.transcript_project()))
        base = json.loads(entries["project.json"])
        for key, value in (("fps", 24), ("width", 320), ("has_video", False), ("audio_channels", 8),
                           ("audio_sample_rate", 22050), ("bytes", len(self.fixture) + 1)):
            with self.subTest(key=key):
                invalid = copy.deepcopy(base)
                invalid["media"][key] = value
                project_bytes = json.dumps(invalid).encode("utf-8")
                checksums = json.loads(entries["checksums.json"])
                checksums["project.json"] = hashlib.sha256(project_bytes).hexdigest()
                self.assert_rejected_archive_is_clean(self.archive_bytes({**entries, "project.json": project_bytes, "checksums.json": json.dumps(checksums).encode("utf-8")}))

    def test_portable_invalid_saved_and_historical_edit_state_fail_cleanly(self):
        entries = self.archive_entries(self.portable(self.transcript_project()))
        base = json.loads(entries["project.json"])
        bad_projects = []
        invalid = copy.deepcopy(base)
        invalid["edits"]["corrections"]["999999"] = "unknown word"
        bad_projects.append(invalid)
        invalid = copy.deepcopy(base)
        invalid["history"]["future"] = [{**invalid["edits"], "cuts": [{"id": "bad", "start": -1, "end": 1, "word_ids": [0]}]}]
        bad_projects.append(invalid)
        invalid = copy.deepcopy(base)
        invalid["media"]["file"] = "media/../../outside.mp4"
        bad_projects.append(invalid)
        for invalid in bad_projects:
            with self.subTest(project=invalid):
                project_bytes = json.dumps(invalid).encode("utf-8")
                checksums = json.loads(entries["checksums.json"])
                checksums["project.json"] = hashlib.sha256(project_bytes).hexdigest()
                self.assert_rejected_archive_is_clean(self.archive_bytes({**entries, "project.json": project_bytes, "checksums.json": json.dumps(checksums).encode("utf-8")}))

    def test_interrupted_raw_and_portable_uploads_remove_only_their_partial_state(self):
        project = self.import_media()
        before = {path.relative_to(self.sandbox) for path in self.sandbox.rglob("*")}
        for path in ("/api/projects/import?filename=interrupted.mp4", "/api/projects/open"):
            with self.subTest(path=path):
                connection = socket.create_connection(("127.0.0.1", self.server.server_port), timeout=5)
                connection.settimeout(5)
                try:
                    header = (f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{self.server.server_port}\r\n"
                              f"X-MTE-Token: {self.app.token}\r\nContent-Length: {len(self.fixture) + 10000}\r\nConnection: close\r\n\r\n")
                    connection.sendall(header.encode("ascii") + self.fixture[:1024])
                    connection.shutdown(socket.SHUT_WR)
                    response = bytearray()
                    while True:
                        block = connection.recv(4096)
                        if not block:
                            break
                        response.extend(block)
                finally:
                    connection.close()
                self.assertTrue(response.startswith(b"HTTP/1.1 400"), response[:200])
                self.assertIn(b"Upload interrupted", response)
                self.assertEqual({item.relative_to(self.sandbox) for item in self.sandbox.rglob("*")}, before)
        stored = self.app.projects.load(project["id"])
        self.assertEqual((self.app.projects.directory(project["id"]) / stored["media"]["file"]).read_bytes(), self.fixture)


if __name__ == "__main__":
    unittest.main()
