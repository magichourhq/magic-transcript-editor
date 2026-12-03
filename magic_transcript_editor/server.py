"""Loopback-only editor server. No remote service, account or telemetry."""

from __future__ import annotations

import argparse
from contextlib import suppress
import copy
import hashlib
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import signal
import socket
import sys
import threading
from urllib.parse import parse_qs, unquote, urlparse
import uuid
import webbrowser
import zipfile

from . import __version__
from .domain import ProjectError, ProjectStore, RevisionConflict, atomic_json, frame_rate, new_project, set_transcript, utcnow, validate_project, view_project
from .jobs import JobManager
from .media import completed_export_files, export_project, open_completed_export_file, preview_cut, probe_media, sha256_file
from .playback import get_playback_info, prepare_playback
from .transcription import RuntimePack


ALLOWED_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aac", ".aiff"}


class EditorApp:
    def __init__(self, data_dir, model_pack):
        self.root = Path(data_dir).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.projects = ProjectStore(self.root / "projects")
        self.jobs = JobManager(self.root / "jobs")
        self.runtime = RuntimePack(model_pack)
        self.token = secrets.token_urlsafe(32)
        self.static = Path(__file__).parent / "static"

    def project_view(self, project_id):
        project = self.projects.load(project_id)
        result = view_project(project)
        output = self.projects.directory(project_id) / "exports"
        files = []
        if output.is_dir():
            completed = completed_export_files(output, project)
            for path in sorted(output.iterdir()):
                if path.is_file() and not path.name.startswith(".") and ".partial" not in path.name:
                    if re.match(r"cut-r[0-9]+(?:[.-]|$)", path.name) and path.name not in completed:
                        continue
                    files.append({"name": path.name, "bytes": path.stat().st_size,
                                  "url": f"/api/projects/{project_id}/files/{path.name}"})
        result["files"] = files
        playback = get_playback_info(project, self.projects.directory(project_id))
        if playback["status"] == "ready":
            result["playback"] = {**playback, "url": f"/api/projects/{project_id}/playback"}
        result["active_jobs"] = self.jobs.active(project_id)
        previous = self.jobs.latest(project_id, "transcribe")
        if not project["words"] and previous and previous["status"] in ("interrupted", "cancelled", "failed"):
            result["transcription_recovery"] = {
                "last_job_id": previous["id"], "status": previous["status"],
                "can_resume": (self.projects.directory(project_id) / ".work/transcription-v1/resume.json").is_file(),
                "message": "The earlier transcription stopped. Completed sections are checked before reuse when you resume.",
            }
        if "recovery_notice" in project:
            result["recovery_notice"] = project["recovery_notice"]
        return result

    def transcribe(self, project_id):
        project = self.projects.load(project_id)
        if project["words"]:
            raise ProjectError("This project already has a transcript. Import the media as a new project to retranscribe.")

        def run(update, cancel):
            words, metadata = self.runtime.transcribe(project, self.projects.directory(project_id), update, cancel)
            with self.projects.lock:
                current = self.projects.load(project_id)
                self.projects.save(set_transcript(current, words, metadata))
            return {"word_count": len(words), "timing_warning_words": metadata["timing_warning_words"], "project_id": project_id}

        return self.jobs.submit("transcribe", project_id, run, project["revision"])

    def export(self, project_id):
        project = self.projects.load(project_id)

        def run(update, cancel):
            result = export_project(project, self.projects.directory(project_id), self.projects.directory(project_id) / "exports",
                                    progress=lambda value: update(value, "Rendering the actual edit locally"), cancel=cancel)
            for item in result["files"]:
                item["url"] = f"/api/projects/{project_id}/files/{item['name']}"
            return result

        return self.jobs.submit("export", project_id, run, project["revision"])

    def preview(self, project_id, body):
        project = self.projects.load(project_id)

        def run(update, cancel):
            result = preview_cut(project, self.projects.directory(project_id), self.projects.directory(project_id) / "exports",
                                 body.get("cut_id"), start=body.get("start"), end=body.get("end"), cancel=cancel,
                                 progress=lambda value: update(value, "Rendering two seconds around the join"))
            result["url"] = f"/api/projects/{project_id}/files/{result['name']}"
            return result

        return self.jobs.submit("preview", project_id, run, project["revision"])

    def prepare_playback_copy(self, project_id):
        project = self.projects.load(project_id)

        def run(update, cancel):
            result = prepare_playback(project, self.projects.directory(project_id),
                                      progress=lambda value: update(value, "Preparing a playback copy on this device"), cancel=cancel)
            return {**result, "url": f"/api/projects/{project_id}/playback"}

        return self.jobs.submit("playback", project_id, run, project["revision"])

    def portable(self, project_id):
        with self.projects.lock:
            project = self.projects.load(project_id)
            directory = self.projects.directory(project_id)
            source = directory / project["media"]["file"]
            if not source.is_file() or sha256_file(source) != project["media"]["sha256"]:
                raise ProjectError("Source media is missing or changed. Preserve the project and restore the source.")
            target = directory / "exports" / f"{project_id}-r{project['revision']}.mhte"
            if target.exists():
                return target
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_suffix(".partial")
            project_data = (json.dumps(project, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
            checksums = {"project.json": hashlib.sha256(project_data).hexdigest(), project["media"]["file"]: project["media"]["sha256"]}
            try:
                with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
                    archive.writestr("project.json", project_data)
                    archive.write(source, project["media"]["file"])
                    archive.writestr("checksums.json", json.dumps(checksums, indent=2) + "\n")
                    archive.writestr("README.txt", "Magic Transcript Editor by Magic Hour\nNative portable project, schema 1. Open with the local editor.\nOriginal media is preserved; edits are non-destructive.\n")
                    attribution = directory / "ATTRIBUTION.txt"
                    if attribution.exists():
                        archive.write(attribution, "ATTRIBUTION.txt")
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
            return target

    def import_portable(self, path):
        project_id = uuid.uuid4().hex[:16]
        directory = self.projects.directory(project_id)
        directory.mkdir(parents=True)
        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
                if len(names) > 20 or len(set(names)) != len(names):
                    raise ProjectError("Portable project contains unexpected or duplicate entries")
                for item in archive.infolist():
                    name = PurePosixPath(item.filename)
                    if name.is_absolute() or ".." in name.parts or "\\" in item.filename or item.is_dir():
                        raise ProjectError("Unsafe path in portable project")
                    if (item.external_attr >> 16) & 0o170000 == 0o120000:
                        raise ProjectError("Portable projects may not contain symlinks")
                if archive.getinfo("project.json").file_size > 40 * 1024 * 1024:
                    raise ProjectError("Portable project metadata is too large")
                project_bytes = archive.read("project.json")
                project = validate_project(json.loads(project_bytes))
                source_name = project["media"].get("file", "")
                if not re.fullmatch(r"media/source\.[a-zA-Z0-9]+", source_name):
                    raise ProjectError("Portable project source path must be media/source.EXT")
                allowed = {"project.json", "checksums.json", "README.txt", "ATTRIBUTION.txt", source_name}
                if set(names) - allowed:
                    raise ProjectError("Portable project contains unsupported files")
                source_info = archive.getinfo(source_name)
                if source_info.compress_type != zipfile.ZIP_STORED or source_info.compress_size != source_info.file_size:
                    raise ProjectError("Portable source media must use stored ZIP entries, as created by this editor.")
                declared_bytes = project["media"].get("bytes")
                if declared_bytes is not None and (type(declared_bytes) is not int or declared_bytes != source_info.file_size):
                    raise ProjectError("Portable source size does not match its project")
                if archive.getinfo("checksums.json").file_size > 65536:
                    raise ProjectError("Portable checksum metadata is too large")
                checksums = json.loads(archive.read("checksums.json"))
                if (not isinstance(checksums, dict) or set(checksums) != {"project.json", source_name}
                        or any(not isinstance(value, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", value) for value in checksums.values())):
                    raise ProjectError("Portable checksum metadata must name the project and source with SHA-256 values")
                if hashlib.sha256(project_bytes).hexdigest() != checksums.get("project.json"):
                    raise ProjectError("Project metadata checksum failed")
                source = directory / source_name
                source.parent.mkdir(parents=True)
                with archive.open(source_name) as src, source.open("wb") as destination:
                    shutil.copyfileobj(src, destination, length=1024 * 1024)
                if sha256_file(source) != project["media"]["sha256"] or checksums.get(source_name) != project["media"]["sha256"]:
                    raise ProjectError("Portable source media checksum failed")
                actual = probe_media(source)
                if abs(actual["duration"] - project["media"]["duration"]) > .1:
                    raise ProjectError("Portable source duration does not match its project")
                for key in ("has_video", "width", "height", "audio_sample_rate", "audio_channels"):
                    if key in project["media"] and project["media"][key] != actual[key]:
                        raise ProjectError(f"Portable source {key} does not match its project")
                if "fps" in project["media"] and abs(frame_rate(project) - actual["fps"]) > .000001:
                    raise ProjectError("Portable source frame rate does not match its project")
                # Older portable projects can omit descriptive fields. Fill
                # them from the verified source instead of accepting a project
                # whose preview/export cannot determine its actual media type.
                # Keep its saved timing clock and original display filename.
                project["media"].update({key: value for key, value in actual.items()
                                         if key not in ("name", "duration", "sha256")})
                if "ATTRIBUTION.txt" in names:
                    if archive.getinfo("ATTRIBUTION.txt").file_size > 128000:
                        raise ProjectError("Attribution file is too large")
                    attribution_bytes = archive.read("ATTRIBUTION.txt")
                    try:
                        attribution_bytes.decode("utf-8")
                    except UnicodeDecodeError as error:
                        raise ProjectError("Attribution must be UTF-8 text") from error
                    (directory / "ATTRIBUTION.txt").write_bytes(attribution_bytes)
                project["id"] = project_id
                project["updated_at"] = utcnow()
                self.projects.save(project)
            return self.project_view(project_id)
        except Exception:
            shutil.rmtree(directory)
            raise


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, app):
        self.app = app
        super().__init__(address, EditorHandler)


class EditorHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MagicTranscriptEditor/0.1"

    @property
    def app(self):
        return self.server.app

    def log_message(self, format, *args):
        # Request paths can contain local filenames. Keep routine logs minimal.
        if len(args) > 1 and str(args[1]).startswith(("4", "5")):
            sys.stderr.write(f"Local HTTP {args[1]}\n")

    def _local_request(self, mutate=False):
        host = self.headers.get("Host", "")
        allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        if host not in allowed:
            raise PermissionError("This editor accepts loopback requests only")
        origin = self.headers.get("Origin")
        if origin and origin not in {f"http://{name}" for name in allowed}:
            raise PermissionError("Cross-origin requests are not accepted")
        if mutate and not hmac.compare_digest(self.headers.get("X-MTE-Token", ""), self.app.token):
            raise PermissionError("The local session expired. Reload the editor and retry.")

    def _headers(self, status, mime, length, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; connect-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        for key, value in (extra or {}).items():
            self.send_header(key, str(value))
        self.end_headers()

    def _json(self, value, status=200):
        payload = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(payload))
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _error(self, error):
        self.close_connection = True
        if isinstance(error, RevisionConflict):
            code = 409
        elif isinstance(error, PermissionError):
            code = 403
        elif isinstance(error, FileNotFoundError):
            code = 404
        elif isinstance(error, (ProjectError, ValueError, KeyError, zipfile.BadZipFile)):
            code = 400
        else:
            code = 500
            print(f"Local error: {type(error).__name__}: {error}", file=sys.stderr)
        self._json({"error": HTTPStatus(code).phrase, "message": str(error) if code != 500 else "The local operation failed safely. Your saved project is preserved."}, code)

    def _body_json(self):
        size = int(self.headers.get("Content-Length", "0"))
        if size < 0 or size > 2 * 1024 * 1024:
            raise ProjectError("Edit request is too large")
        result = json.loads(self.rfile.read(size) or b"{}")
        if not isinstance(result, dict):
            raise ProjectError("Request must be a JSON object")
        return result

    def _upload(self, target):
        if self.headers.get("Transfer-Encoding"):
            raise ProjectError("Chunked uploads are not supported. Use the local file picker.")
        size = int(self.headers.get("Content-Length", "0"))
        if size <= 0:
            raise ProjectError("Choose a non-empty local file")
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        remaining = size
        with target.open("xb") as destination:
            while remaining:
                data = self.rfile.read(min(1024 * 1024, remaining))
                if not data:
                    raise ProjectError("Upload interrupted. Choose the file again; saved projects are preserved.")
                destination.write(data)
                remaining -= len(data)
            destination.flush()
            os.fsync(destination.fileno())

    def _file(self, path, download=False, opened_file=None):
        from contextlib import nullcontext
        import stat

        path = Path(path)
        if opened_file is None and not path.is_file():
            raise FileNotFoundError("Local file not found")
        context = nullcontext(opened_file) if opened_file is not None else path.open("rb")
        with context as handle:
            status = os.fstat(handle.fileno())
            if not stat.S_ISREG(status.st_mode):
                raise FileNotFoundError("Local file is not a regular file")
            size = status.st_size
            start, end, code = 0, size - 1, 200
            header = self.headers.get("Range")
            if header:
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", header)
                if not match or not any(match.groups()):
                    self._headers(416, "text/plain", 0, {"Content-Range": f"bytes */{size}"})
                    return
                a, b = match.groups()
                if not a:
                    start = max(0, size - int(b))
                else:
                    start = int(a)
                    end = min(end, int(b)) if b else end
                if start > end or start >= size:
                    self._headers(416, "text/plain", 0, {"Content-Range": f"bytes */{size}"})
                    return
                code = 206
            mime = {".mhte": "application/zip", ".mlt": "application/xml", ".srt": "application/x-subrip", ".js": "text/javascript"}.get(path.suffix, mimetypes.guess_type(path.name)[0] or "application/octet-stream")
            extra = {"Accept-Ranges": "bytes"}
            if code == 206:
                extra["Content-Range"] = f"bytes {start}-{end}/{size}"
            if download:
                safe = re.sub(r"[^a-zA-Z0-9_.-]", "_", path.name)
                extra["Content-Disposition"] = f'attachment; filename="{safe}"'
            self._headers(code, mime, max(0, end - start + 1), extra)
            if self.command == "HEAD":
                return
            handle.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                block = handle.read(min(1024 * 1024, remaining))
                if not block:
                    break
                self.wfile.write(block)
                remaining -= len(block)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        try:
            self._local_request()
            path = unquote(urlparse(self.path).path)
            if path == "/api/bootstrap":
                return self._json({"token": self.app.token, "projects": self.app.projects.list_projects(),
                                   "runtime": self.app.runtime.status(), "version": __version__})
            if path == "/api/projects":
                return self._json({"projects": self.app.projects.list_projects()})
            match = re.fullmatch(r"/api/projects/([a-zA-Z0-9_-]+)(?:/(media|playback|portable|files/([^/]+)))?", path)
            if match:
                project_id, action, name = match.groups()
                if not action:
                    return self._json(self.app.project_view(project_id))
                directory = self.app.projects.directory(project_id)
                if action == "media":
                    project = self.app.projects.load(project_id)
                    return self._file(directory / project["media"]["file"])
                if action == "playback":
                    project = self.app.projects.load(project_id)
                    info = get_playback_info(project, directory)
                    if info["status"] != "ready":
                        raise FileNotFoundError("Prepare a playback copy before opening it")
                    return self._file(directory / info["file"])
                if action == "portable":
                    return self._file(self.app.portable(project_id), download=True)
                if name in (".", "..") or name.startswith(".") or ".partial" in name:
                    raise PermissionError("File is not an export")
                if re.match(r"cut-r[0-9]+(?:[.-]|$)", name):
                    project = self.app.projects.load(project_id)
                    with open_completed_export_file(directory / "exports", name, project) as opened_file:
                        return self._file(directory / "exports" / name, download=False, opened_file=opened_file)
                return self._file(directory / "exports" / name, download=False)
            match = re.fullmatch(r"/api/jobs/([a-f0-9]+)", path)
            if match:
                return self._json(self.app.jobs.get(match[1]))
            relative = "index.html" if path in ("", "/") else path.lstrip("/")
            if relative.startswith("static/"):
                relative = relative[len("static/"):]
            if relative not in {"index.html", "app.js", "styles.css", "mark.svg"}:
                raise FileNotFoundError("Page not found")
            return self._file(self.app.static / relative)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as error:
            with suppress(BrokenPipeError, ConnectionResetError):
                self._error(error)

    def do_POST(self):
        try:
            self._local_request(mutate=True)
            parsed = urlparse(self.path)
            path, query = unquote(parsed.path), parse_qs(parsed.query)
            if path == "/api/projects/import":
                filename = Path(query.get("filename", ["interview.mp4"])[0]).name
                extension = Path(filename).suffix.lower()
                if extension not in ALLOWED_EXTENSIONS:
                    raise ProjectError("Choose MP4, MOV, MKV, WebM, WAV, MP3, M4A, Ogg, FLAC or AAC")
                project_id = uuid.uuid4().hex[:16]
                directory = self.app.projects.directory(project_id)
                temporary = directory / "media" / ("source.partial" + extension)
                try:
                    self._upload(temporary)
                    metadata = probe_media(temporary)
                    source = temporary.with_name("source" + extension)
                    os.replace(temporary, source)
                    metadata.update(name=filename, file=f"media/{source.name}")
                    project = new_project(project_id, Path(filename).stem, metadata)
                    self.app.projects.save(project)
                except Exception:
                    shutil.rmtree(directory, ignore_errors=True)
                    raise
                return self._json({"project": self.app.project_view(project_id)}, 201)
            if path == "/api/projects/open":
                temporary = self.app.root / (uuid.uuid4().hex + ".partial")
                try:
                    self._upload(temporary)
                    project = self.app.import_portable(temporary)
                finally:
                    temporary.unlink(missing_ok=True)
                return self._json({"project": project}, 201)
            match = re.fullmatch(r"/api/projects/([a-zA-Z0-9_-]+)/(edit|transcribe|export|preview|prepare-playback)", path)
            if match:
                project_id, action = match.groups()
                body = self._body_json()
                if action == "edit":
                    self.app.projects.edit(project_id, body)
                    return self._json({"project": self.app.project_view(project_id)})
                if action == "transcribe":
                    job_id = self.app.transcribe(project_id)
                elif action == "export":
                    job_id = self.app.export(project_id)
                elif action == "prepare-playback":
                    job_id = self.app.prepare_playback_copy(project_id)
                else:
                    job_id = self.app.preview(project_id, body)
                return self._json({"job_id": job_id}, 202)
            match = re.fullmatch(r"/api/jobs/([a-f0-9]+)/cancel", path)
            if match:
                self._body_json()
                return self._json(self.app.jobs.cancel(match[1]))
            raise FileNotFoundError("API route not found")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as error:
            with suppress(BrokenPipeError, ConnectionResetError):
                self._error(error)


def resolve_browser(executable):
    """Resolve one executable without shell parsing or dereferencing argv[0]."""
    path = shutil.which(executable)
    if path is None:
        raise ValueError("Selected browser executable is unavailable: " + executable)
    return os.path.abspath(path)


def open_browser(url, executable=None):
    if executable is not None:
        return webbrowser.BackgroundBrowser([executable, "%s"]).open(url)
    return webbrowser.open(url)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Magic Transcript Editor by Magic Hour. Local files, local recognition, no account.")
    parser.add_argument("--data-dir", type=Path, default=Path.home() / ".local/share/magic-transcript-editor")
    parser.add_argument("--model-pack", type=Path, default=Path(__file__).resolve().parent.parent / "model-pack")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--browser", help="One local browser executable path or command; no arguments")
    args = parser.parse_args(argv)
    browser = None
    if not args.no_browser and args.browser:
        try:
            browser = resolve_browser(args.browser)
        except ValueError as error:
            parser.error(str(error))
    app = EditorApp(args.data_dir, args.model_pack)
    server = LocalServer(("127.0.0.1", args.port), app)
    url = f"http://127.0.0.1:{server.server_port}"
    atomic_json(app.root / "server.json", {"pid": os.getpid(), "url": url, "started_at": utcnow(), "version": __version__})
    print(f"Magic Transcript Editor by Magic Hour {__version__}\n{url}\nData: {app.root}\nLocal only. Press Ctrl+C to stop.", flush=True)

    def stop(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if not args.no_browser:
        if not open_browser(url, browser):
            print("Could not open the browser. Open the printed local URL manually.", flush=True)
    try:
        server.serve_forever(poll_interval=.2)
    finally:
        server.server_close()
        app.jobs.stop()


if __name__ == "__main__":
    main()
