#!/usr/bin/env python3
"""Verify delivered archives in a new Linux network namespace.

This script never changes host networking or downloads prerequisites. --plan is
read-only. --smoke installs and exports a 5–10 second fixture without inference.
--full transcribes the frozen 30-minute fixture with the delivered real model.
API actions and optional real browser interactions are reported separately.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from fractions import Fraction
import errno
import hashlib
import http.client
import json
import math
import os
from pathlib import Path, PurePosixPath
import pwd
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import time
import wave
from urllib.parse import parse_qs, quote, urlparse
import xml.etree.ElementTree as ET
import zipfile


SCHEMA = 1
SCRIPT = Path(__file__).resolve()
FROZEN_SHA256 = "e0f2f50065a8cbd9dfd3560bfb9f28443a030f1b249e2a3897c8edaf24f4565f"
NETWORK_TEST_IP = "198.51.100.1"  # TEST-NET-2. Attempted inside the new namespace only.


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while block := stream.read(1024 * 1024):
            result.update(block)
    return result.hexdigest()


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".partial")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def command(arguments, timeout=30, **kwargs):
    result = subprocess.run([str(item) for item in arguments], capture_output=True,
                            text=True, timeout=timeout, **kwargs)
    if result.returncode:
        raise RuntimeError(f"Command failed ({result.returncode}): {arguments[0]}\n" +
                           (result.stderr or result.stdout)[-4000:])
    return result


def regular_path(path, label):
    path = Path(path).expanduser()
    require(not path.is_symlink() and path.is_file(), label + " must be an ordinary local file")
    return path.resolve()


def bundle_inputs(bundle_dir):
    directory = Path(bundle_dir).resolve()
    checksums_path = regular_path(directory / "SHA256SUMS", "SHA256SUMS")
    checksums = {}
    for line in checksums_path.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64})  ([A-Za-z0-9][A-Za-z0-9._-]{0,180})", line)
        require(match is not None, "SHA256SUMS must contain SHA-256 and simple local filenames")
        expected, name = match.groups()
        require(name not in checksums, "Repeated SHA256SUMS filename")
        path = regular_path(directory / name, "Bundle entry")
        require(digest(path) == expected.lower(), "Bundle checksum failed: " + name)
        checksums[name] = expected.lower()
    require("bundle-manifest.json" in checksums, "SHA256SUMS omits bundle-manifest.json")
    manifest = json.loads((directory / "bundle-manifest.json").read_text(encoding="utf-8"))
    require(isinstance(manifest, dict) and manifest.get("schema_version") == 1, "Unsupported bundle manifest")
    root = manifest.get("extraction_root", "")
    require(isinstance(root, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", root)
            and root not in {".", ".."}, "Unsafe extraction root")
    archives = manifest.get("archives")
    require(isinstance(archives, list) and len(archives) == 2, "Expected exactly application and model archives")
    expected_names = {root + "-app.tar.gz", root + "-model-pack.tar.gz"}
    require({entry.get("path") for entry in archives if isinstance(entry, dict)} == expected_names,
            "Unexpected archive names")
    require(set(checksums) == expected_names | {"bundle-manifest.json"}, "Unexpected SHA256SUMS table")
    for entry in archives:
        path = directory / entry["path"]
        require(entry.get("sha256") == checksums[entry["path"]]
                and entry.get("size_bytes") == path.stat().st_size, "Archive manifest does not match checksum table")
    return {"directory": str(directory), "root": root, "checksums": checksums,
            "sha256sums_sha256": digest(checksums_path), "manifest": manifest}


def safe_extract(bundle, destination):
    """Copy only regular members below the expected app/model sibling roots."""
    destination = Path(destination)
    require(not destination.exists(), "Archive extraction directory must be new")
    destination.mkdir(mode=0o700)
    seen = set()
    total = 0
    for suffix, category in (("-app.tar.gz", "app"), ("-model-pack.tar.gz", "model-pack")):
        archive = Path(bundle["directory"]) / (bundle["root"] + suffix)
        with tarfile.open(archive, "r:gz") as stream:
            for member in stream:
                relative = PurePosixPath(member.name)
                require(member.isfile() and not relative.is_absolute()
                        and ".." not in relative.parts and "\\" not in member.name
                        and len(relative.parts) >= 3
                        and relative.parts[:2] == (bundle["root"], category), "Unsafe archive member: " + member.name)
                require(member.name not in seen and member.size >= 0, "Repeated or invalid archive member")
                total += member.size
                require(total <= 4 * 1024 ** 3 and len(seen) < 10000, "Archive exceeds this verifier's local extraction limit")
                seen.add(member.name)
                target = destination.joinpath(*relative.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                source = stream.extractfile(member)
                with target.open("xb") as output:
                    shutil.copyfileobj(source, output, 1024 * 1024)
                require(target.stat().st_size == member.size, "Truncated archive member")
                target.chmod(0o755 if member.mode & 0o111 else 0o644)
    return destination / bundle["root"]


def proc_identity(pid):
    try:
        directory = Path("/proc") / str(pid)
        # The field after the closing comm parenthesis starts with state, field 3.
        fields = (directory / "stat").read_text().rsplit(")", 1)[1].split()
        return {"pid": int(pid), "uid": directory.stat().st_uid,
                "network_namespace": os.readlink(directory / "ns/net"),
                "start_ticks": fields[19], "state": fields[0],
                "command": (directory / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")[:1500]}
    except (OSError, ValueError, IndexError):
        return None


def namespace_processes(namespace, uid):
    result = []
    for path in Path("/proc").iterdir():
        if path.name.isdigit():
            identity = proc_identity(path.name)
            if identity and identity["uid"] == uid and identity["network_namespace"] == namespace:
                result.append(identity)
    return result


def namespace_ownership(config, namespace, uid):
    """Validate the root bootstrap's receipt before any process enumeration.

    The ordinary worker cannot create or modify this receipt. In particular,
    a rejected direct --_worker invocation must never clean its own host netns.
    """
    require(type(uid) is int and uid > 0 and type(config.get("uid")) is int and uid == config["uid"]
            and os.getuid() == uid and os.geteuid() == uid,
            "Namespace cleanup requires the expected ordinary UID")
    host = config.get("host_namespace")
    require(isinstance(host, str) and re.fullmatch(r"net:\[[0-9]+\]", host)
            and isinstance(namespace, str) and re.fullmatch(r"net:\[[0-9]+\]", namespace)
            and namespace != host, "Refusing workflow or cleanup in the host namespace")
    run_id = config.get("run_id")
    require(isinstance(run_id, str) and re.fullmatch(r"[0-9a-f]{32}", run_id),
            "Namespace ownership requires this run's identity")
    root = Path(config["run_dir"]).resolve()
    descriptor = os.open(root / "namespace-bootstrap.json", os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "r", encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0
                and not info.st_mode & 0o022 and info.st_size <= 65536,
                "Namespace ownership receipt must be an ordinary root-written file")
        ownership = json.load(stream)
    require(isinstance(ownership, dict) and ownership.get("namespace") == namespace
            and ownership.get("host_namespace") == host
            and ownership.get("drop_to_uid") == uid
            and ownership.get("run_id") == run_id
            and ownership.get("run_dir") == str(root)
            and ownership.get("loopback_setup_only") is True,
            "Namespace ownership receipt does not match this run")
    return ownership


def cleanup_namespace(namespace, uid, excluded=(), *, config):
    """Only signal a root-attested run namespace and rechecked process identity."""
    ownership = namespace_ownership(config, namespace, uid)
    receipts = []
    for signum, wait in ((signal.SIGTERM, 3), (signal.SIGKILL, 1)):
        for identity in namespace_processes(namespace, uid):
            if identity["pid"] in excluded or identity["state"] == "Z":
                continue
            current = proc_identity(identity["pid"])
            if current and all(current[key] == identity[key] for key in ("uid", "network_namespace", "start_ticks")):
                pidfd = None
                try:
                    # The delivered Ubuntu/Python platform supports pidfds.
                    # Recheck after opening so PID reuse cannot target a new task.
                    pidfd = os.pidfd_open(identity["pid"], 0)
                    fresh = proc_identity(identity["pid"])
                    if fresh and all(fresh[key] == identity[key] for key in ("uid", "network_namespace", "start_ticks")):
                        signal.pidfd_send_signal(pidfd, signum)
                        receipts.append({**identity, "signal": signal.Signals(signum).name, "method": "pidfd"})
                except ProcessLookupError:
                    pass
                finally:
                    if pidfd is not None:
                        os.close(pidfd)
        until = time.monotonic() + wait
        while time.monotonic() < until:
            living = [item for item in namespace_processes(namespace, uid)
                      if item["pid"] not in excluded and item["state"] != "Z"]
            if not living:
                return {"signals": receipts, "remaining_live_processes": [],
                        "ownership_run_id": ownership["run_id"]}
            time.sleep(.1)
    return {"signals": receipts, "remaining_live_processes": living,
            "ownership_run_id": ownership["run_id"]}


def network_proof(expected_host_namespace, expected_uid):
    namespace = os.readlink("/proc/self/ns/net")
    require(namespace != expected_host_namespace, "The workflow must not run in the host network namespace")
    require(type(expected_uid) is int and expected_uid > 0
            and os.getuid() == expected_uid and os.geteuid() == expected_uid,
            "Installer and application must run after the expected privilege drop")
    links = json.loads(command(["ip", "-j", "link", "show"]).stdout)
    routes = json.loads(command(["ip", "-j", "route", "show", "table", "main"]).stdout)
    routes6 = json.loads(command(["ip", "-j", "-6", "route", "show", "table", "main"]).stdout)
    require({entry["ifname"] for entry in links} == {"lo"}, "The dedicated namespace must contain only loopback")
    require("UP" in links[0].get("flags", []), "Namespace loopback is not up")
    require(not routes and not routes6, "The dedicated namespace must have no main-table routes")
    started = time.monotonic()
    test = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    test.settimeout(1)
    try:
        test.connect((NETWORK_TEST_IP, 443))
    except OSError as error:
        outbound = {"address": NETWORK_TEST_IP, "port": 443, "errno": error.errno,
                    "error": str(error), "elapsed_seconds": time.monotonic() - started, "blocked": True}
        require(error.errno in {errno.ENETUNREACH, errno.EHOSTUNREACH}, "Expected an unroutable namespace, not an unexplained connection failure")
    else:
        raise ValueError("An outbound connection unexpectedly succeeded")
    finally:
        test.close()
    return {"checked_at_utc": now(), "host_namespace": expected_host_namespace,
            "workflow_namespace": namespace, "uid": os.getuid(), "euid": os.geteuid(),
            "links": links, "ipv4_main_routes": routes, "ipv6_main_routes": routes6,
            "outbound_socket": outbound, "host_network_changes": "none"}


class API:
    def __init__(self, port):
        self.port, self.token = port, None

    def request(self, method, path, body=None, file=None, output=None, expected=200):
        headers = {"Connection": "close"}
        if method == "POST":
            headers["X-MTE-Token"] = self.token or ""
        if body is not None:
            body = json.dumps(body, allow_nan=False).encode()
            headers["Content-Type"] = "application/json"
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=90)
        try:
            if file:
                file = Path(file)
                connection.putrequest(method, path)
                for key, value in headers.items():
                    connection.putheader(key, value)
                connection.putheader("Content-Length", str(file.stat().st_size))
                connection.putheader("Content-Type", "application/octet-stream")
                connection.endheaders()
                with file.open("rb") as source:
                    while block := source.read(1024 * 1024):
                        connection.send(block)
            else:
                connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            if response.status != expected:
                raise RuntimeError(f"HTTP {response.status} for {method} {path}: " + response.read(10000).decode(errors="replace"))
            if output:
                with Path(output).open("xb") as destination:
                    shutil.copyfileobj(response, destination, 1024 * 1024)
                return {"path": str(output), "sha256": digest(output), "bytes": Path(output).stat().st_size}
            return json.loads(response.read())
        finally:
            connection.close()

    def bootstrap(self):
        result = self.request("GET", "/api/bootstrap")
        self.token = result["token"]
        return result

    def project(self, project_id):
        return self.request("GET", "/api/projects/" + project_id)

    def edit(self, project, action, **arguments):
        return self.request("POST", f"/api/projects/{project['id']}/edit",
                            {"revision": project["revision"], "action": action, **arguments})["project"]


class Browser:
    def __init__(self, config, receipt, environment):
        self.binary = config["agent_browser"]
        self.browser = config["browser"]
        self.directory = Path(config["run_dir"]) / "browser"
        self.directory.mkdir()
        self.session = "mte-offline-" + re.sub(r"[^0-9]", "", os.readlink("/proc/self/ns/net"))
        self.environment = {**environment, "AGENT_BROWSER_NAMESPACE": self.session,
                            "AGENT_BROWSER_PLUGINS": "[]", "AGENT_BROWSER_RESTORE_SAVE": "never"}
        self.receipt = receipt
        self.started = False
        config_path = self.directory / "agent-browser.json"
        # Explicit configuration prevents loading task-external plugins/providers.
        atomic_json(config_path, {"headed": False, "plugins": [], "extensions": []})
        self.base = [self.binary, "--config", str(config_path), "--session", self.session, "--json"]
        self.base += ["--profile", str(self.directory / "profile"), "--executable-path", self.browser]

    def run(self, *arguments, launch=False):
        command_line = list(self.base)
        if launch:
            self.started = True
        completed = command(command_line + list(arguments), timeout=60, env=self.environment)
        payload = json.loads(completed.stdout)
        require(payload.get("success"), "Browser action failed: " + str(payload.get("error")))
        self.receipt.setdefault("browser_commands", []).append({"arguments": list(arguments), "at_utc": now()})
        return payload.get("data", {})

    def evaluate(self, expression):
        return self.run("eval", expression).get("result")

    def import_media(self, origin, fixture):
        self.run("open", origin, launch=True)
        self.run("wait", "--fn", 'document.readyState === "complete" && document.getElementById("app-version")?.textContent.startsWith("v") && !document.getElementById("import-media").disabled')
        self.run("snapshot", "-i")
        self.run("click", "#import-media")
        self.run("upload", "#media-input", str(fixture))
        self.run("wait", "--fn", '!document.getElementById("editor").hidden && document.getElementById("player").readyState >= 2')
        result = self.evaluate('({url:location.href,duration:document.getElementById("player").duration,videoWidth:document.getElementById("player").videoWidth})')
        project_id = parse_qs(urlparse(result["url"]).query)["project"][0]
        self.receipt["browser_import"] = {"method": "normal file input and visible Import control", **result, "project_id": project_id}
        # Retain proof that daemon/browser processes also use this network namespace.
        self.receipt["browser_namespace_processes"] = namespace_processes(os.readlink("/proc/self/ns/net"), os.getuid())
        return project_id

    def resume_transcription(self, origin, project_id, api, interrupted_job_id):
        """Use the visible Resume control after a fresh page/bootstrap load."""
        self.run("open", origin + "/?project=" + project_id)
        self.run("wait", "--fn", 'document.readyState === "complete" && document.getElementById("app-version")?.textContent.startsWith("v") && !document.getElementById("untranscribed").hidden && document.getElementById("transcribe-project").textContent === "Resume transcription" && !document.getElementById("transcribe-project").disabled')
        before = self.evaluate('({url:location.href,label:document.getElementById("transcribe-project").textContent})')
        expected_origin, current_url = urlparse(origin), urlparse(before["url"])
        require(expected_origin.scheme == "http" and expected_origin.hostname == "127.0.0.1"
                and (current_url.scheme, current_url.netloc, current_url.path) ==
                (expected_origin.scheme, expected_origin.netloc, "/")
                and parse_qs(current_url.query).get("project") == [project_id]
                and before["label"] == "Resume transcription", "Native Resume does not identify the interrupted project")
        baseline = api.project(project_id)
        recovery = baseline.get("transcription_recovery", {})
        require(baseline.get("id") == project_id and baseline.get("words") == []
                and baseline.get("active_jobs") == [] and isinstance(recovery, dict)
                and recovery.get("last_job_id") == interrupted_job_id
                and recovery.get("status") == "interrupted" and recovery.get("can_resume") is True,
                "Pre-click project is not the inactive interrupted transcription")
        self.run("screenshot", str(self.directory / "offline-recovery-ready.png"))
        # Observe the real request/response without replacing its data, headers
        # or returned promise value. Only the one matching POST is observed;
        # original fetch is restored before sending it. No token is recorded.
        observer = '''(()=>{
          window.__offlineResumeClick=null; window.__offlineResumeRequests=[];
          document.getElementById("transcribe-project").addEventListener("click",e=>{
            window.__offlineResumeClick={trusted:e.isTrusted,label:e.currentTarget.textContent};
          },{once:true,capture:true});
          const originalFetch=window.fetch, expectedPath=EXPECTED_PATH;
          window.fetch=function(input,options){
            const method=String(options?.method||(input instanceof Request?input.method:"GET")).toUpperCase();
            const url=new URL(input instanceof Request?input.url:String(input),location.href);
            if(method!=="POST"||url.origin!==location.origin||url.pathname!==expectedPath)
              return Reflect.apply(originalFetch,this,[input,options]);
            window.fetch=originalFetch;
            const item={path:url.pathname,requestEpochMs:performance.timeOrigin+performance.now(),
                        click:window.__offlineResumeClick};
            window.__offlineResumeRequests.push(item);
            return Reflect.apply(originalFetch,this,[input,options]).then(response=>{
              item.status=response.status;
              response.clone().json().then(data=>{item.responseJobId=data.job_id;},
                error=>{item.observerError=String(error);});
              return response;
            },error=>{item.requestError=String(error);throw error;});
          };
        })()'''.replace("EXPECTED_PATH", json.dumps(f"/api/projects/{project_id}/transcribe"))
        self.evaluate(observer)
        self.run("click", "#transcribe-project")
        self.run("wait", "--fn", 'window.__offlineResumeRequests?.length === 1 && typeof window.__offlineResumeRequests[0].responseJobId === "string"')
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            current = api.project(project_id)
            jobs = current.get("active_jobs", [])
            require(len(jobs) <= 1, "Native Resume created ambiguous concurrent jobs")
            if jobs:
                job = jobs[0]
                require(job.get("id") != interrupted_job_id and job.get("project_id") == project_id
                        and job.get("kind") == "transcribe" and job.get("status") in {"queued", "running"},
                        "Native Resume active job does not match the interrupted transcription")
                observed = self.evaluate("({click:window.__offlineResumeClick,requests:window.__offlineResumeRequests})")
                event = observed.get("click") if isinstance(observed, dict) else None
                require(isinstance(event, dict) and event.get("trusted") is True
                        and event.get("label") == "Resume transcription", "Resume was not a trusted click on the visible control")
                requests = observed.get("requests")
                require(isinstance(requests, list) and len(requests) == 1, "Resume request is missing or ambiguous")
                request = requests[0]
                require(request.get("path") == f"/api/projects/{project_id}/transcribe"
                        and request.get("status") == 202 and request.get("responseJobId") == job["id"]
                        and request.get("click") == event and not request.get("observerError")
                        and not request.get("requestError"), "Active job differs from the accepted native Resume POST")
                started = request.get("requestEpochMs")
                require(type(started) in (int, float) and math.isfinite(started), "Resume request time is invalid")
                created = datetime.fromisoformat(job["created_at"])
                require(created.tzinfo is not None and created.timestamp() * 1000 >= started - 1,
                        "Resume matched a job created before the observed request")
                self.run("wait", "--fn", '!document.getElementById("job-panel").hidden && document.getElementById("job-title").textContent === "Transcribing on your device"')
                self.run("screenshot", str(self.directory / "offline-recovery-resumed.png"))
                self.receipt["browser_native_resume"] = {"before": before, "click": event,
                    "pre_click_recovery": recovery, "pre_click_active_jobs": [], "request": request,
                    "interrupted_job_id": interrupted_job_id, "resumed_job_id": job["id"],
                    "project_id": project_id, "method": "Fresh page/bootstrap, trusted Resume control and actual accepted POST response",
                    "attribution_limit": "Matches the accepted request to a distinct resumed job; does not prove exclusive job creation against a concurrent writer within the 1ms clock tolerance."}
                return job["id"]
            time.sleep(.1)
        raise TimeoutError("Native Resume did not start a distinct transcription job")

    def playback(self, origin, project):
        self.run("open", origin + "/?project=" + project["id"])
        self.run("wait", "--fn", 'document.getElementById("player").readyState >= 2')
        self.run("set", "viewport", "1440", "1000")
        self.run("click", "#mode-source")
        if project["words"]:
            self.run("wait", "--fn", 'document.querySelector("[data-word-id]") !== null')
            word = next(word for word in project["words"] if word["start"] > 2 and word["end"] > word["start"])
            self.run("click", f'[data-word-id="{word["id"]}"]')
            self.run("wait", "--fn", f'Math.abs(document.getElementById("player").currentTime - {word["start"]}) < 0.1')
            self.receipt["browser_word_seek"] = {"word_id": word["id"], "text": word["text"], "expected_seconds": word["start"],
                                                  "actual_seconds": self.evaluate('document.getElementById("player").currentTime')}
        before = self.evaluate('document.getElementById("player").currentTime')
        self.run("click", "#play-pause")
        self.run("wait", "--fn", f'document.getElementById("player").currentTime > {before + .5}')
        self.run("click", "#play-pause")
        self.receipt["browser_playback"] = self.evaluate('({currentTime:document.getElementById("player").currentTime,paused:document.getElementById("player").paused,videoWidth:document.getElementById("player").videoWidth})')
        self.run("screenshot", str(self.directory / "offline-desktop.png"))
        errors = self.run("errors")
        require(not errors.get("errors"), "Browser JavaScript errors were reported")
        self.receipt["browser_page_errors"] = errors

    def close(self):
        if self.started:
            self.run("close")
            self.receipt["browser_closed"] = True
            self.started = False


def selected(project, start, end):
    require(isinstance(start, (int, float)) and isinstance(end, (int, float)) and end > start,
            "Use an increasing source-time selection")
    ids = [word["id"] for word in project["words"] if start <= (word["start"] + word["end"]) / 2 < end]
    require(ids, f"No recognized words in requested source interval {start}–{end}")
    return ids


def load_workflow(path, expected_sha256=None):
    """Read one exact local plan, binding its bytes before any long inference."""
    path = Path(path).expanduser()
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= 1024 * 1024,
                "Workflow must be an ordinary nonempty file of at most 1 MiB")
        raw = stream.read(1024 * 1024 + 1)
    require(0 < len(raw) <= 1024 * 1024, "Workflow grew beyond the 1 MiB bound")
    actual = hashlib.sha256(raw).hexdigest()
    require(expected_sha256 is None or actual == expected_sha256, "Workflow bytes changed after preflight")

    def invalid_constant(value):
        raise ValueError("Workflow JSON contains nonfinite constant: " + value)

    specification = json.loads(raw, parse_constant=invalid_constant)
    require(isinstance(specification, dict) and specification.get("fixture_sha256") == FROZEN_SHA256,
            "Workflow must identify the exact frozen source SHA-256")
    return specification, {"path": str(path), "sha256": actual, "bytes": len(raw)}, raw


def snapshot_workflow(source, target, expected_sha256):
    _, identity, raw = load_workflow(source, expected_sha256)
    with Path(target).open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    require(digest(target) == identity["sha256"], "Workflow snapshot differs from preflight bytes")


def integrity_negative_checks(extracted, root, browser, environment):
    """Damage only disposable extracted copies, then restore their exact bytes."""
    results = []
    for label, target in (("application", extracted / "app/README.md"),
                          ("model_runtime", extracted / "model-pack/whisper-cli")):
        before_size, before_hash = target.stat().st_size, digest(target)
        rejected_prefix = root / ("rejected-" + label + "-install")
        try:
            with target.open("ab") as stream:
                stream.write(b"\nintentional offline integrity rejection test\n")
            attempted = subprocess.run(["sh", str(extracted / "app/install.sh"), "--prefix", str(rejected_prefix),
                                        "--model-pack", str(extracted / "model-pack"), "--browser", browser],
                                       capture_output=True, text=True, timeout=180, cwd=extracted / "app", env=environment)
            require(attempted.returncode != 0 and not rejected_prefix.exists(),
                    "Installer accepted changed " + label + " bytes or left an installation prefix")
            results.append({"target": str(target), "changed_bytes_rejected": True,
                            "exit_code": attempted.returncode, "message": (attempted.stderr + attempted.stdout)[-4000:]})
        finally:
            with target.open("r+b") as stream:
                stream.truncate(before_size)
            require(digest(target) == before_hash, "Could not restore disposable extracted integrity-test input")
    return results


def edit_signature(project):
    return {key: project[key] for key in ("words", "cuts", "ranges", "duration", "speakers", "caption_cues", "caption_warnings")}


def wait_job(api, job_id, directory, timeout):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        job = api.request("GET", "/api/jobs/" + job_id)
        status = (job["status"], job.get("message"), round(job.get("progress", 0), 3))
        if status != last:
            atomic_json(directory / ("job-" + job_id + ".json"), job)
            print(now(), job["kind"], status, flush=True)
            last = status
        if job["status"] in {"complete", "failed", "cancelled", "interrupted"}:
            require(job["status"] == "complete", "Local job did not complete: " + json.dumps(job))
            return job
        time.sleep(5)
    raise TimeoutError("Local job exceeded the explicitly bounded workflow wait")


def verify_boundary_preview(api, job, project, proposal, directory):
    """Check and decode the actual proposed preview file without audition claims."""
    result = job.get("result", {})
    expected = proposal.get("expected_preview_ranges")
    actual = result.get("ranges")
    require(isinstance(expected, list) and 1 <= len(expected) <= 2
            and isinstance(actual, list) and len(actual) == len(expected),
            "Boundary preview must identify the explicitly planned source ranges")
    duration = 0
    for got, wanted in zip(actual, expected):
        require(isinstance(wanted, list) and len(wanted) == 2 and all(type(value) in (int, float)
                and math.isfinite(value) for value in wanted) and 0 <= wanted[0] < wanted[1] <= project["media"]["duration"],
                "Expected preview ranges must lie inside the actual source")
        require(isinstance(got, dict) and all(type(got.get(key)) in (int, float) and math.isfinite(got[key])
                and abs(got[key] - value) < 1e-6 for key, value in zip(("source_start", "source_end"), wanted)),
                "Rendered preview ranges differ from the explicit proposal")
        duration += wanted[1] - wanted[0]
    suffix = ".mp4" if project["media"]["has_video"] else ".wav"
    name = result.get("name", "")
    require(isinstance(name, str) and re.fullmatch(r"preview-[0-9a-f]{12}" + re.escape(suffix), name),
            "Boundary preview has no recognized local media filename")
    url = f"/api/projects/{project['id']}/files/{name}"
    require(result.get("url") == url, "Boundary preview URL does not identify its local project file")
    identity = hashlib.sha256(str(job.get("id", name)).encode()).hexdigest()[:16]
    target = Path(directory) / ("boundary-preview-" + identity + suffix)
    downloaded = api.request("GET", url, output=target)
    require(target.stat().st_size > 0, "Boundary preview download is empty")
    probe = json.loads(command(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", target]).stdout)
    actual_duration = float(probe["format"]["duration"])
    require(abs(actual_duration - duration) <= .08, "Boundary preview duration differs from the planned source ranges")
    kinds = {stream["codec_type"] for stream in probe["streams"]}
    require("audio" in kinds and (not project["media"]["has_video"] or "video" in kinds),
            "Boundary preview lacks the expected source media streams")
    command(["ffmpeg", "-v", "error", "-threads", "1", "-i", target,
             "-threads", "1", "-f", "null", "-"], timeout=60)
    return {**downloaded, "expected_ranges": expected, "actual_ranges": actual,
            "expected_seconds": duration, "actual_seconds": actual_duration,
            "full_file_decode": "passed", "native_playback_claim": False, "listening_claim": False}


def refine_cut_boundaries(api, project, overrides, receipt, directory):
    """Render each supplied proposal before applying its source-time boundary.

    This is an API verification, not native playback or a listening judgment.
    Validate all selectors first so a malformed later selector cannot partially
    apply a requested set. A failed render never applies its proposed edit.
    """
    require(isinstance(overrides, list), "Boundary overrides must be a list")
    if not overrides:
        return project
    require(directory is not None and Path(directory).is_dir(), "Boundary previews need an existing evidence directory")
    planned, seen = [], set()
    for proposal in overrides:
        require(isinstance(proposal, dict), "Boundary override must be an object")
        values = [proposal.get(key) for key in ("contains_source_seconds", "start", "end")]
        require(all(type(value) in (int, float) and math.isfinite(value) for value in values),
                "Boundary override times must be finite numbers")
        selector, start, end = values
        require(0 <= start < end <= project["media"]["duration"], "Boundary proposal lies outside source media")
        matches = [cut for cut in project["cuts"] if cut["start"] < selector < cut["end"]]
        require(len(matches) == 1, "Boundary selector must identify exactly one existing cut interior")
        cut = matches[0]
        require(cut["id"] not in seen, "Boundary overrides must identify different cuts")
        seen.add(cut["id"])
        planned.append((proposal, cut["id"]))
    records = receipt.setdefault("boundary_refinements", [])
    for proposal, cut_id in planned:
        before = edit_signature(project)
        body = {"cut_id": cut_id, "start": proposal["start"], "end": proposal["end"]}
        job_id = api.request("POST", f"/api/projects/{project['id']}/preview", body, expected=202)["job_id"]
        record = {"proposal": proposal, "cut_id": cut_id, "project_revision_before": project["revision"],
                  "preview_job_id": job_id, "applied": False,
                  "method": "API-rendered proposal before API boundary edit; no native playback or listening claim"}
        records.append(record)
        job = wait_job(api, job_id, Path(directory), 300)
        require(job.get("revision") == project["revision"] and job.get("result", {}).get("revision") == project["revision"],
                "Boundary preview does not identify the proposed project revision")
        require(edit_signature(api.project(project["id"])) == before, "Rendering a proposal changed the edit")
        record["preview_job"] = job
        record["preview_validation"] = verify_boundary_preview(api, job, project, proposal, directory)
        project = api.edit(project, "cut_boundary", **body)
        actual = next((cut for cut in project["cuts"] if cut["id"] == cut_id), None)
        require(actual is not None and abs(actual["start"] - proposal["start"]) < 1e-6
                and abs(actual["end"] - proposal["end"]) < 1e-6,
                "Applied boundary does not match the explicitly supplied frame-aligned proposal")
        record.update(applied=True, actual_cut=actual, project_revision_after=project["revision"])
    return project


def validate_target_cut(project, workflow, retained, receipt):
    target = workflow.get("target_seconds", 300)
    tolerance = workflow.get("target_tolerance_seconds", 2)
    require(type(target) in (int, float) and math.isfinite(target) and target > 0
            and type(tolerance) in (int, float) and math.isfinite(tolerance) and tolerance >= 0,
            "Target duration and tolerance must be finite positive/nonnegative numbers")
    require(abs(project["duration"] - target) <= tolerance, "Word-snapped cut misses the supplied duration tolerance")
    exact = workflow.get("require_exact_retained_ranges", False)
    require(type(exact) is bool, "Exact retained-range requirement must be a boolean")
    if exact:
        actual = [(item["source_start"], item["source_end"]) for item in project["ranges"]]
        require(len(actual) == len(retained) and all(abs(a - c) < 1e-6 and abs(b - d) < 1e-6
                for (a, b), (c, d) in zip(actual, retained)), "Actual retained source ranges differ from the explicit target")
    receipt["target_cut"] = {"requested_retained_ranges": retained, "actual_ranges": project["ranges"],
                             "target_seconds": target, "actual_seconds": project["duration"],
                             "tolerance_seconds": tolerance, "exact_retained_ranges_required": exact}


def apply_workflow(api, project, workflow, receipt, directory=None):
    """Use actual recognizer anchors. No generated or seeded transcript is used."""
    before = edit_signature(project)
    temporary = workflow.get("temporary_cut", [30, 33])
    ids = selected(project, *temporary)
    project = api.edit(project, "cut", word_ids=ids)
    cut = edit_signature(project)
    require(cut["duration"] < before["duration"], "Temporary cut did not remove media")
    project = api.edit(project, "undo")
    require(edit_signature(project) == before, "Undo did not restore the exact edit")
    project = api.edit(project, "redo")
    require(edit_signature(project) == cut, "Redo did not restore the exact cut")
    project = api.edit(project, "undo")
    require(edit_signature(project) == before, "Final undo did not restore the exact edit")
    receipt["temporary_cut_undo_redo_restore"] = {"requested_interval": temporary, "word_ids": ids, "passed": True}

    correction = workflow.get("correction")
    if correction:
        ids = selected(project, *correction["source_interval"])
        actual = " ".join(project["words"][index]["text"] for index in ids)
        require(actual == correction["recognized_text"], "Correction selector differs from actual new recognition: " + actual)
        require(isinstance(correction.get("replacement"), str) and correction["replacement"] != actual,
                "A correction must change the selected text")
        original_ranges = project["ranges"]
        project = api.edit(project, "correct", word_ids=ids, text=correction["replacement"])
        require(project["ranges"] == original_ranges, "Text correction changed media ranges")
        receipt["transcript_correction"] = {**correction, "word_ids": ids, "media_ranges_unchanged": True,
                                            "accuracy_claim": correction.get("verification", "Technical text edit only; recognition accuracy unverified")}
    else:
        receipt["transcript_correction"] = {"passed": False, "reason": "No evidence-backed correction supplied; no recognition error invented"}

    names = workflow.get("speaker_names", {})
    for speaker, name in names.items():
        project = api.edit(project, "rename_speaker", speaker=speaker, name=name)
    for assignment in workflow.get("speaker_assignments", []):
        project = api.edit(project, "assign_speaker", speaker=assignment["speaker"],
                           word_ids=selected(project, *assignment["source_interval"]))
    receipt["speakers"] = {"names": names, "assignments": workflow.get("speaker_assignments", []),
                            "method": "Explicit supplied manual ranges; no automatic speaker recognition claim"}

    retained = workflow.get("retained_ranges", [[0, 10], [12.5, 122.5], [600, 690], [1200, 1290]])
    cursor = 0
    omitted = []
    for start, end in retained:
        require(cursor <= start < end <= project["media"]["duration"], "Retained ranges must be ordered and disjoint")
        if start > cursor:
            omitted.append([cursor, start])
        cursor = end
    if cursor < project["media"]["duration"]:
        omitted.append([cursor, project["media"]["duration"]])
    for interval in omitted:
        project = api.edit(project, "cut", word_ids=selected(project, *interval))
    project = refine_cut_boundaries(api, project, workflow.get("cut_boundary_overrides", []), receipt, directory)
    validate_target_cut(project, workflow, retained, receipt)
    boundary = workflow.get("speaker_boundary")
    if boundary:
        seconds = boundary["source_seconds"]
        matching = [cut for cut in project["cuts"] if cut["start"] <= seconds <= cut["end"]]
        require(matching, "No actual cut crosses the supplied speaker boundary")
        receipt["speaker_boundary_edit"] = {**boundary, "actual_cuts": matching,
                                            "method": "Supplied manual boundary; actual media omission verified"}
    else:
        receipt["speaker_boundary_edit"] = {"passed": False, "reason": "No speaker boundary supplied"}

    cue = project["caption_cues"][0]
    # A visible case edit exercises editable captions without alleging ASR error.
    replacement = cue["text"][0].swapcase() + cue["text"][1:]
    if replacement == cue["text"]:
        replacement = cue["text"] + "."
    ranges = project["ranges"]
    project = api.edit(project, "caption", cue_id=cue["id"], text=replacement, start=cue["start"], end=cue["end"])
    require(project["ranges"] == ranges, "Caption edit changed media ranges")
    receipt["caption_edit"] = {"cue_id": cue["id"], "before": cue["text"], "after": replacement, "media_ranges_unchanged": True}
    return project


def validate_outputs(result, project, directory, receipt):
    """Verify actual decoded output clocks and sidecars against the saved edit.

    This is file/API evidence. Source-content A/V preservation, native editor
    opening, listening and editorial acceptance remain separate checks.
    """
    directory = Path(directory)
    files, names = {}, set()
    for entry in result["files"]:
        name = entry["name"]
        require(isinstance(name, str) and Path(name).name == name and name not in names,
                "Repeated or nonlocal exported filename")
        names.add(name)
        path = directory / name
        require(not path.is_symlink() and path.is_file() and path.stat().st_size == entry["bytes"],
                "Missing or truncated exported file")
        value = digest(path)
        if "sha256" in entry:
            require(value == entry["sha256"], "Exported checksum mismatch")
        require(path.suffix not in files, "Repeated exported file type")
        files[path.suffix] = path
    for suffix in (".mp4", ".wav", ".srt", ".mlt", ".csv"):
        require(suffix in files, "Expected actual export missing: " + suffix)

    rate_value = project["media"].get("fps_fraction", project["media"].get("fps", 25))
    fps = Fraction(str(rate_value)).limit_denominator(1000000)
    require(1 <= fps <= 240, "Invalid expected frame rate")
    expected_frames = sum(round(Fraction(str(r["source_end"] - r["source_start"])) * fps)
                          for r in project["ranges"])
    expected_samples = round(project["duration"] * 48000)
    expected_video_duration = Fraction(expected_frames, 1) / fps
    expected_audio_duration = Fraction(expected_samples, 48000)
    decoded = command(["ffprobe", "-v", "error", "-threads", "2", "-count_frames",
                       "-show_streams", "-show_format", "-of", "json", files[".mp4"]], timeout=180)
    require(not decoded.stderr.strip(), "Export video/audio decoder reported errors")
    probe = json.loads(decoded.stdout)
    duration = float(probe["format"]["duration"])
    require(math.isfinite(duration) and abs(duration - project["duration"]) <= .08,
            "Export duration differs from edited duration")
    video = [item for item in probe["streams"] if item["codec_type"] == "video"]
    audio = [item for item in probe["streams"] if item["codec_type"] == "audio"]
    require(len(video) == len(audio) == 1, "Export must contain one audio and one video stream")
    video, audio = video[0], audio[0]
    require(int(video.get("nb_read_frames", -1)) == expected_frames,
            "Decoded MP4 frame count differs from retained ranges")
    require(Fraction(video.get("avg_frame_rate", "0/1")) == fps
            and Fraction(video.get("r_frame_rate", "0/1")) == fps,
            "MP4 frame rate differs from the source-clock export rate")
    stream_clocks = {}
    for label, stream, expected_duration in (("video", video, expected_video_duration),
                                              ("audio", audio, expected_audio_duration)):
        tick = Fraction(stream["time_base"])
        require(tick > 0, "Invalid exported stream time base")
        actual_duration = int(stream["duration_ts"]) * tick
        require(abs(actual_duration - expected_duration) <= tick,
                "MP4 " + label + " stream duration differs from the edited clock")
        start = Fraction(str(stream.get("start_time", "0")))
        require(start == 0, "MP4 " + label + " stream starts outside edited time zero")
        stream_clocks[label] = {"time_base": str(tick), "duration_seconds": float(actual_duration),
                                "expected_duration_seconds": float(expected_duration), "start_seconds": float(start)}
    require(int(audio.get("sample_rate", 0)) == 48000, "MP4 audio is not 48 kHz")

    # Count the actual PCM payload as well as the WAV's declared frame count.
    with wave.open(str(files[".wav"]), "rb") as pcm:
        require(pcm.getframerate() == 48000 and pcm.getnchannels() == 2
                and pcm.getsampwidth() == 2 and pcm.getcomptype() == "NONE",
                "WAV must be stereo 48 kHz PCM16")
        declared_samples, payload_bytes = pcm.getnframes(), 0
        while block := pcm.readframes(65536):
            payload_bytes += len(block)
        actual_samples, remainder = divmod(payload_bytes, 4)
        require(not remainder and declared_samples == actual_samples == expected_samples,
                "WAV sample count differs from the exact edited duration")

    mlt = ET.parse(files[".mlt"])
    profile = mlt.find("profile")
    require(profile is not None and Fraction(int(profile.get("frame_rate_num", 0)),
                                             int(profile.get("frame_rate_den", 1))) == fps,
            "MLT frame rate differs from the exported clock")
    playlist = mlt.find(".//playlist[@id='playlist0']")
    require(playlist is not None and not playlist.findall("blank"), "MLT contains unexpected timeline gaps")
    entries = playlist.findall("entry")
    require(len(entries) == len(project["ranges"]), "Editable MLT clip count differs from retained ranges")
    expected_entries = []
    for item in project["ranges"]:
        first = round(Fraction(str(item["source_start"])) * fps)
        count = round(Fraction(str(item["source_end"] - item["source_start"])) * fps)
        expected_entries.append((first, first + count - 1))
    actual_entries = [(int(item.get("in", -1)), int(item.get("out", -1))) for item in entries]
    require(actual_entries == expected_entries and all(item.get("producer") == "source" for item in entries),
            "MLT source in/out ranges differ from the retained edit")
    source = mlt.find(".//chain[@id='source']")
    resources = [] if source is None else source.findall("property[@name='resource']")
    require(len(resources) == 1 and resources[0].text and Path(resources[0].text).is_file(),
            "Editable MLT source cannot be opened locally")
    require(digest(resources[0].text) == project["media"]["sha256"], "MLT source bytes differ from frozen media")
    require(int(source.get("in", -1)) == 0 and int(source.get("out", -1)) ==
            round(Fraction(str(project["media"]["duration"])) * fps) - 1,
            "MLT source producer does not span the uncut media")
    tractor = mlt.find(".//tractor[@id='tractor']")
    require(tractor is not None and int(tractor.get("in", -1)) == 0
            and int(tractor.get("out", -1)) == expected_frames - 1,
            "MLT timeline duration differs from the retained edit")

    srt = files[".srt"].read_text(encoding="utf-8").replace("\r\n", "\n")
    blocks = srt.strip().split("\n\n") if srt.strip() else []
    cues = [cue for cue in project["caption_cues"] if cue["end"] > cue["start"] and cue["text"].strip()]
    require(len(blocks) == len(cues), "SRT cue count differs from the edited captions")
    previous_end = 0
    for number, (block, cue) in enumerate(zip(blocks, cues), 1):
        lines = block.split("\n")
        require(len(lines) >= 3 and lines[0] == str(number), "SRT cue numbering or body is invalid")
        match = re.fullmatch(r"(\d+):([0-5]\d):([0-5]\d),(\d{3}) --> (\d+):([0-5]\d):([0-5]\d),(\d{3})", lines[1])
        require(match is not None, "SRT timestamp syntax is invalid")
        values = [int(value) for value in match.groups()]
        start_ms = ((values[0] * 60 + values[1]) * 60 + values[2]) * 1000 + values[3]
        end_ms = ((values[4] * 60 + values[5]) * 60 + values[6]) * 1000 + values[7]
        start, end = start_ms / 1000, end_ms / 1000
        require(previous_end <= start + .002 and start < end <= project["duration"] + .002,
                "SRT times are overlapping or outside the edited media")
        require(start_ms == max(0, round(cue["start"] * 1000))
                and end_ms == max(0, round(cue["end"] * 1000)),
                "SRT cue times differ from the saved edited captions")
        # SRT escapes its arrow delimiter and collapses empty caption lines.
        expected_text = cue["text"].replace("-->", "→").replace("\r", "")
        expected_text = "\n".join(line for line in expected_text.split("\n") if line != "").strip()
        require("\n".join(lines[2:]) == expected_text, "SRT cue text differs from the saved edited captions")
        previous_end = end
    receipt["export_validation"] = {"container_duration_seconds": duration, "expected_duration_seconds": project["duration"],
                                     "stream_types": [item["codec_type"] for item in probe["streams"]],
                                     "decoded_video_frames": int(video["nb_read_frames"]), "expected_video_frames": expected_frames,
                                     "fps_fraction": str(fps), "mp4_stream_clocks": stream_clocks,
                                     "wav_samples": actual_samples, "expected_wav_samples": expected_samples,
                                     "wav_duration_seconds": actual_samples / 48000,
                                     "mlt_entries": len(entries), "mlt_source_frame_ranges": actual_entries,
                                     "srt_nonempty": bool(srt.strip()), "srt_cues": len(cues),
                                     "srt_matches_saved_caption_text_and_times": True,
                                     "scope": "Decoded frame count, media clocks, PCM samples, exact edited captions and MLT source ranges. Source-content preservation, subjective sound, lip sync and native editor opening are separate checks."}
    receipt["export_files"] = [{"path": str(directory / entry["name"]), "bytes": entry["bytes"],
                                 "sha256": digest(directory / entry["name"])} for entry in result["files"]]


def worker(config):
    root = Path(config["run_dir"])
    receipt = {"schema_version": SCHEMA, "started_at_utc": now(), "mode": config["mode"], "passed": False,
               "method": "Actual delivered install and local HTTP API; optional real browser checks separately named",
               "claims": {"fresh_operating_system": False, "prerequisites_preinstalled": True,
                          "descript_comparison": "Unavailable; no proprietary output or hands-on timing comparison"}}
    receipt["host_capacity_observation"] = config["capacity"]
    server, browser, log = None, None, None
    namespace = os.readlink("/proc/self/ns/net")
    # This guard deliberately precedes the cleanup try/finally. A rejected
    # worker has no authority to enumerate or signal its current namespace.
    namespace_ownership(config, namespace, os.getuid())
    environment = {key: os.environ[key] for key in ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL") if key in os.environ}
    environment.update(PYTHONDONTWRITEBYTECODE="1", XDG_CONFIG_HOME=str(root / "xdg-config"),
                       XDG_CACHE_HOME=str(root / "xdg-cache"), XDG_DATA_HOME=str(root / "xdg-data"))
    api = API(config["port"])
    prefix = root / "installed"

    def start_server():
        nonlocal server, log
        log = (root / "server.log").open("ab")
        server = subprocess.Popen([str(prefix / "magic-transcript-editor"), "--no-browser", "--port", str(config["port"])],
                                  cwd=prefix / "app", stdout=log, stderr=subprocess.STDOUT,
                                  env=environment, start_new_session=True)
        receipt.setdefault("server_processes", []).append(proc_identity(server.pid))
        until = time.monotonic() + 90
        while time.monotonic() < until:
            require(server.poll() is None, "Installed server exited during startup; inspect server.log")
            try:
                return api.bootstrap()
            except (OSError, ValueError, RuntimeError, http.client.HTTPException):
                time.sleep(.25)
        raise TimeoutError("Installed server did not become ready")

    def stop_server():
        nonlocal server, log
        if server and server.poll() is None:
            server.send_signal(signal.SIGTERM)
            try:
                server.wait(timeout=40)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=10)
                receipt.setdefault("cleanup_warnings", []).append("Owned server required SIGKILL; namespace process cleanup follows")
        server = None
        if log:
            log.close()
            log = None

    try:
        receipt["network_before"] = network_proof(config["host_namespace"], config["uid"])
        atomic_json(root / "network-proof.json", receipt["network_before"])
        if config["mode"] == "full":
            _, receipt["workflow"], _ = load_workflow(config["workflow"], config["workflow_sha256"])
            receipt["workflow"]["original_path_at_preflight"] = config["workflow_original_path"]
        bundle = bundle_inputs(config["bundle_dir"])
        require(bundle["checksums"] == config["bundle_checksums"], "Bundle bytes changed between host preflight and isolated install")
        receipt["bundle"] = {key: value for key, value in bundle.items() if key != "manifest"}
        extracted = safe_extract(bundle, root / "extracted")
        require(not prefix.exists(), "Installed prefix must be new")
        receipt["installer_changed_file_rejections"] = integrity_negative_checks(extracted, root, config["browser"], environment)
        install = command(["sh", extracted / "app/install.sh", "--prefix", prefix,
                           "--model-pack", extracted / "model-pack", "--browser", config["browser"]],
                          timeout=300, cwd=extracted / "app", env=environment)
        (root / "installer.log").write_text(install.stdout + install.stderr, encoding="utf-8")
        receipt["installation"] = json.loads((prefix / "installation-receipt.json").read_text())
        require(not any((prefix / "data").iterdir()), "Clean installation data is not empty")
        receipt["initial_data_directory_empty"] = True
        bootstrap = start_server()
        require(bootstrap["projects"] == [] and bootstrap["runtime"]["ready"], "New installed app did not start empty with the delivered local model")
        fixture = Path(config["fixture"])
        require(digest(fixture) == config["fixture_sha256"], "Fixture changed after preflight")
        if config["browser_tests"]:
            browser = Browser(config, receipt, environment)
            project_id = browser.import_media(f"http://127.0.0.1:{config['port']}", fixture)
            project = api.project(project_id)
        else:
            project = api.request("POST", "/api/projects/import?filename=" + quote(fixture.name), file=fixture, expected=201)["project"]
            receipt["api_media_import"] = {"passed": True, "browser_file_input_claim": False}
        require(project["media"]["sha256"] == config["fixture_sha256"], "Installed import does not preserve source bytes")
        receipt["imported_project_id"] = project["id"]
        receipt["source"] = {"path": str(fixture), "sha256": config["fixture_sha256"], "duration_seconds": project["media"]["duration"]}
        if config["mode"] == "full":
            require(abs(project["media"]["duration"] - 1800) < .1, "Full mode requires the frozen 30-minute interview")
        else:
            require(5 <= project["media"]["duration"] <= 10, "Smoke mode accepts only a 5–10 second fixture")
        if config.get("attribution"):
            shutil.copyfile(config["attribution"], prefix / "data/projects" / project["id"] / "ATTRIBUTION.txt")
        if config["mode"] == "full":
            # The transcription endpoint deliberately returns 202, not 200.
            job_id = api.request("POST", f"/api/projects/{project['id']}/transcribe", {}, expected=202)["job_id"]
            if config.get("exercise_asr_recovery", False):
                from offline_asr_recovery import exercise_recovery
                native_resume = (lambda: browser.resume_transcription(
                    f"http://127.0.0.1:{config['port']}", project["id"], api, job_id)) if browser else None
                receipt["transcription_job"] = exercise_recovery(
                    api, job_id, project["id"], prefix, root, receipt, config["timeout_seconds"],
                    get_server=lambda: server, stop_server=stop_server, start_server=start_server,
                    namespace_authorized=lambda: namespace_ownership(config, namespace, os.getuid()),
                    wait_completed=lambda resumed_id, remaining_timeout: wait_job(api, resumed_id, root, remaining_timeout),
                    native_resume=native_resume)
            else:
                receipt["transcription_job"] = wait_job(api, job_id, root, config["timeout_seconds"])
            project = api.project(project["id"])
            require(project["words"], "Actual local recognizer produced no words")
            atomic_json(root / "recognized-project-before-edits.json", project)
            raw_path = prefix / "data/projects" / project["id"] / "project.json"
            immutable_words_sha = hashlib.sha256(json.dumps(json.loads(raw_path.read_text())["words"], sort_keys=True).encode()).hexdigest()
            if browser:
                browser.playback(f"http://127.0.0.1:{config['port']}", project)
            workflow, workflow_identity, _ = load_workflow(config["workflow"], config["workflow_sha256"])
            require(workflow_identity["sha256"] == receipt["workflow"]["sha256"], "Workflow changed during recognition")
            require(workflow.get("fixture_sha256") == config["fixture_sha256"], "Workflow must identify the exact frozen source")
            project = apply_workflow(api, project, workflow, receipt, directory=root)
            after_words_sha = hashlib.sha256(json.dumps(json.loads(raw_path.read_text())["words"], sort_keys=True).encode()).hexdigest()
            require(immutable_words_sha == after_words_sha, "Editing changed the immutable recognizer words")
            receipt["immutable_source_words_sha256"] = immutable_words_sha
            if project["cuts"]:
                preview_id = api.request("POST", f"/api/projects/{project['id']}/preview", {"cut_id": project["cuts"][0]["id"]}, expected=202)["job_id"]
                receipt["rendered_join_preview"] = wait_job(api, preview_id, root, 300)
                receipt["rendered_join_preview"]["listening_claim"] = False
        elif browser:
            browser.playback(f"http://127.0.0.1:{config['port']}", project)
        signature = edit_signature(project)
        portable = root / "offline-native-project.mhte"
        receipt["portable"] = api.request("GET", f"/api/projects/{project['id']}/portable", output=portable)
        with zipfile.ZipFile(portable) as archive:
            checksums = json.loads(archive.read("checksums.json"))
            for name, expected in checksums.items():
                with archive.open(name) as source:
                    result = hashlib.sha256()
                    while block := source.read(1024 * 1024):
                        result.update(block)
                require(result.hexdigest() == expected, "Portable project checksum failed")
        stop_server()
        start_server()
        persisted = api.project(project["id"])
        require(edit_signature(persisted) == signature, "Save and server restart changed the edit")
        receipt["save_restart_reopen"] = {"passed": True, "project_id": project["id"]}
        reopened = api.request("POST", "/api/projects/open", file=portable, expected=201)["project"]
        require(edit_signature(reopened) == signature, "Native portable reopen changed the edit")
        receipt["portable_reopen"] = {"passed": True, "project_id": reopened["id"], "source_sha256": reopened["media"]["sha256"]}
        job_id = api.request("POST", f"/api/projects/{reopened['id']}/export", {}, expected=202)["job_id"]
        export = wait_job(api, job_id, root, 900)
        receipt["export_job"] = export
        validate_outputs(export["result"], reopened, prefix / "data/projects" / reopened["id"] / "exports", receipt)
        require(digest(fixture) == config["fixture_sha256"], "Workflow changed the original fixture")
        atomic_json(root / "final-project-view.json", reopened)
        receipt["network_after"] = network_proof(config["host_namespace"], config["uid"])
        receipt["passed"] = True
        receipt["technical_workflow_passed"] = True
        receipt["incomplete_claims"] = []
        if config["mode"] == "full" and not receipt["transcript_correction"].get("media_ranges_unchanged"):
            receipt["incomplete_claims"].append("No evidence-backed recognition correction was supplied")
        if not browser:
            receipt["incomplete_claims"].append("Browser file input, word seek and visible playback were not run in this namespace")
        if config["mode"] == "full" and not receipt["speakers"]["assignments"]:
            receipt["incomplete_claims"].append("Manual speaker assignment was not supplied")
        if config["mode"] == "full" and not receipt["speaker_boundary_edit"].get("actual_cuts"):
            receipt["incomplete_claims"].append("No supplied speaker-boundary edit was tested")
        elif config["mode"] == "full" and not receipt["speaker_boundary_edit"].get("voice_boundary_confirmed", False):
            receipt["incomplete_claims"].append("Supplied speaker boundary is inferred; the actual voice transition and audible join are unverified")
        receipt["incomplete_claims"] += ["Native external editor opening is a separate retained test", "Subjective listening and proprietary output comparison are not established by this harness"]
    except BaseException as error:
        receipt["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        try:
            if browser:
                browser.close()
        except Exception as error:
            receipt["browser_close_error"] = str(error)
        stop_server()
        receipt["namespace_cleanup"] = cleanup_namespace(namespace, os.getuid(), excluded={os.getpid()}, config=config)
        if receipt["namespace_cleanup"]["remaining_live_processes"]:
            receipt["passed"] = False
        receipt["finished_at_utc"] = now()
        atomic_json(root / "offline-workflow-receipt.json", receipt)
        print(root / "offline-workflow-receipt.json", flush=True)
    return 0 if receipt["passed"] else 1


def namespace_bootstrap(config):
    require(os.geteuid() == 0, "Network namespace bootstrap requires sudo/root only for unshare and loopback setup")
    require(os.readlink("/proc/self/ns/net") != config["host_namespace"], "Refusing loopback setup in the host namespace")
    require(isinstance(config.get("run_id"), str) and re.fullmatch(r"[0-9a-f]{32}", config["run_id"]),
            "Namespace bootstrap requires this run's identity")
    links = json.loads(command(["ip", "-j", "link", "show"]).stdout)
    require({entry["ifname"] for entry in links} == {"lo"}, "Unexpected preexisting namespace interfaces")
    command(["ip", "link", "set", "dev", "lo", "up"])
    account = pwd.getpwuid(config["uid"])
    require(account.pw_uid > 0 and account.pw_name == config["user"], "Refusing an invalid privilege-drop identity")
    atomic_json(Path(config["run_dir"]) / "namespace-bootstrap.json",
                {"namespace": os.readlink("/proc/self/ns/net"), "host_namespace": config["host_namespace"],
                 "run_id": config["run_id"], "run_dir": str(Path(config["run_dir"]).resolve()),
                 "loopback_setup_only": True, "drop_to_uid": account.pw_uid, "at_utc": now()})
    (Path(config["run_dir"]) / "namespace-bootstrap.json").chmod(0o644)
    runuser = shutil.which("runuser")
    require(runuser is not None, "Preinstalled runuser is required for privilege drop")
    environment = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": account.pw_dir,
                   "USER": account.pw_name, "LOGNAME": account.pw_name, "LANG": "C.UTF-8"}
    # runuser changes identity before env/Python, installation or application code.
    # HOME is the invoking account's actual home, never a task output directory.
    arguments = [runuser, "-u", account.pw_name, "--", "/usr/bin/env", "-i"]
    arguments += [key + "=" + value for key, value in environment.items()]
    arguments += [sys.executable, str(SCRIPT), "--_worker", str(Path(config["run_dir"]) / "run-config.json")]
    os.execve(runuser, arguments, {"PATH": environment["PATH"], "LANG": "C.UTF-8"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", action="store_true", help="Read-only plan; do not start a namespace, installer, browser or model")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--smoke", action="store_true", help="Actual isolated 5–10 second import/export; no model inference")
    mode.add_argument("--full", action="store_true", help="Actual isolated full 30-minute recognition and edit workflow")
    parser.add_argument("--bundle-dir", type=Path, help="Delivered two archives, bundle-manifest.json and SHA256SUMS")
    parser.add_argument("--run-dir", type=Path, help="New or empty directory to retain installation, outputs and receipts")
    parser.add_argument("--fixture", type=Path, help="Rights-cleared local media, never a URL")
    parser.add_argument("--workflow", type=Path, help="Full-mode expected edit specification, including exact source SHA-256")
    parser.add_argument("--attribution", type=Path, help="Local source attribution copied into the project and actual exports")
    parser.add_argument("--browser", help="Preinstalled browser executable, checked even with API-only tests")
    parser.add_argument("--browser-tests", action="store_true", help="Use a new owned agent-browser inside the same network namespace")
    parser.add_argument("--exercise-asr-recovery", action="store_true", help="Full mode only: interrupt the owned installed server during actual recognition, restart and resume")
    parser.add_argument("--agent-browser", help="Preinstalled agent-browser executable; never downloaded")
    parser.add_argument("--port", type=int, default=18765, help="Loopback port inside the new namespace only")
    parser.add_argument("--timeout-seconds", type=int, default=7200, help="Actual transcription wait limit")
    parser.add_argument("--_namespace", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--_worker", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args._namespace or args._worker:
        path = args._namespace or args._worker
        config = json.loads(path.read_text(encoding="utf-8"))
        return namespace_bootstrap(config) if args._namespace else worker(config)
    require(os.geteuid() != 0, "Run as the ordinary account; the script scopes sudo to namespace creation and loopback setup")
    require(not args.exercise_asr_recovery or args.full, "--exercise-asr-recovery requires --full")
    require(1 <= args.port <= 65535 and args.timeout_seconds >= 60, "Invalid port or wait limit")
    require(args.bundle_dir and args.run_dir and args.fixture, "--bundle-dir, --run-dir and --fixture are required")
    fixture = regular_path(args.fixture, "Fixture")
    bundle = bundle_inputs(args.bundle_dir)
    raw_run = args.run_dir.expanduser()
    require(not raw_run.is_symlink(), "Run directory may not be a symlink")
    run_dir = raw_run.resolve()
    require(not run_dir.exists() or run_dir.is_dir() and not any(run_dir.iterdir()), "Use a new or empty run directory; old installations and receipts are never overwritten")
    browser = shutil.which(args.browser) if args.browser else next((shutil.which(name) for name in ("chromium", "chromium-browser", "firefox", "google-chrome") if shutil.which(name)), None)
    require(browser is not None, "A preinstalled browser is required by install.sh")
    agent_browser = shutil.which(args.agent_browser or "agent-browser")
    require(not args.browser_tests or agent_browser, "--browser-tests needs an already installed agent-browser")
    workflow = regular_path(args.workflow, "Workflow") if args.workflow else None
    workflow_identity = None
    if args.full:
        require(digest(fixture) == FROZEN_SHA256, "Full mode requires the checksummed frozen 30-minute benchmark")
        require(workflow is not None, "Full mode requires an explicit --workflow JSON; do not invent a recognition correction")
        _, workflow_identity, _ = load_workflow(workflow)
    capacity_path = run_dir
    while not capacity_path.exists():
        capacity_path = capacity_path.parent
    free_bytes = shutil.disk_usage(capacity_path).free
    config = {"schema_version": SCHEMA, "run_id": secrets.token_hex(16),
              "mode": "full" if args.full else "smoke", "run_dir": str(run_dir),
              "bundle_dir": bundle["directory"], "bundle_checksums": bundle["checksums"],
              "fixture": str(fixture), "fixture_sha256": digest(fixture),
              "workflow": str(run_dir / "frozen-workflow.json") if args.full else None,
              "workflow_original_path": str(workflow) if workflow else None,
              "workflow_sha256": workflow_identity["sha256"] if workflow_identity else None,
              "attribution": str(regular_path(args.attribution, "Attribution")) if args.attribution else None,
              "browser": browser, "browser_tests": args.browser_tests, "agent_browser": agent_browser,
              "exercise_asr_recovery": args.exercise_asr_recovery,
              "port": args.port, "timeout_seconds": args.timeout_seconds,
              "capacity": {"observed_at_utc": now(), "path": str(capacity_path), "available_bytes": free_bytes,
                           "minimum_bytes": 100 * 1024 ** 3, "early_action_target_bytes": 200 * 1024 ** 3,
                           "minimum_shortfall_bytes": max(0, 100 * 1024 ** 3 - free_bytes),
                           "early_target_shortfall_bytes": max(0, 200 * 1024 ** 3 - free_bytes),
                           "workload_gate": False, "host_cleanup_by_harness": False},
              "uid": os.getuid(), "user": pwd.getpwuid(os.getuid()).pw_name,
              "host_namespace": os.readlink("/proc/self/ns/net")}
    if args.plan or not (args.smoke or args.full):
        print(json.dumps({"plan_only": True, "config": config,
                          "steps": ["Verify local bundle hashes", "sudo unshare a new network namespace", "Raise only its loopback interface",
                                    "Drop to the invoking ordinary UID before installing", "Verify only loopback/no routes/outbound unreachable",
                                    "Safely extract both local archives into a new directory", "Run delivered install.sh into a new prefix",
                                    "Start the installed app with initially empty data", "Import real local media",
                                    "Transcribe with actual delivered model (full mode only)",
                                    "If explicitly requested, interrupt only the owned server after saved chunk 0 and active chunk 1, restart and resume",
                                    "Edit actual word anchors, speakers and captions (full mode)",
                                    "Save native project, stop/restart, reopen portable project", "Export actual video/WAV/SRT/MLT/CSV",
                                    "Retain outputs and receipts, stop only processes in this run's namespace"],
                          "network_requests_on_host": 0, "system_package_installs": 0}, indent=2))
        return 0
    for executable in ("sudo", "unshare", "runuser", "ip", "ffmpeg", "ffprobe"):
        require(shutil.which(executable), "Preinstalled prerequisite missing: " + executable)
    require(hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"),
            "This Linux verifier requires Python's pidfd process-identity support")
    run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if args.full:
        snapshot_workflow(workflow, config["workflow"], config["workflow_sha256"])
    atomic_json(run_dir / "run-config.json", config)
    output = (run_dir / "namespace-runner.log").open("wb")
    process = None
    try:
        process = subprocess.Popen(["sudo", "-n", "unshare", "--net", "--fork", "--", sys.executable,
                                    str(SCRIPT), "--_namespace", str(run_dir / "run-config.json")],
                                   stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        print(f"Isolated workflow started. Progress: {run_dir / 'namespace-runner.log'}", flush=True)
        while True:
            try:
                result = process.wait(timeout=30)
                break
            except subprocess.TimeoutExpired:
                print(now(), "offline workflow still active; inspect retained local progress receipts", flush=True)
        require(result == 0, "Isolated workflow failed; inspect namespace-runner.log and offline-workflow-receipt.json")
        return 0
    finally:
        if process and process.poll() is None:
            # sudo forwards SIGTERM to its exact owned payload. Do not signal host process groups.
            process.terminate()
            try:
                process.wait(timeout=45)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
        bootstrap_path = run_dir / "namespace-bootstrap.json"
        if bootstrap_path.exists():
            namespace = json.loads(bootstrap_path.read_text())["namespace"]
            require(namespace != config["host_namespace"], "Refusing namespace cleanup matching the host")
            cleanup = cleanup_namespace(namespace, config["uid"], excluded={os.getpid()}, config=config)
            atomic_json(run_dir / "host-cleanup-receipt.json", {"at_utc": now(), "passed": not cleanup["remaining_live_processes"], **cleanup})
            require(not cleanup["remaining_live_processes"], "Owned processes remain after bounded namespace cleanup")
        output.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError, tarfile.TarError) as error:
        print("Offline workflow verification failed: " + str(error), file=sys.stderr)
        raise SystemExit(1)
