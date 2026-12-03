"""One opt-in installed-ASR crash/resume proof, controlled by the offline worker.

This module never starts a namespace, imports the application, copies a model,
signals a process group, or silently retries an injection. Callbacks retain the
offline harness's namespace attestation, server lifecycle and final job waiting.
"""
from __future__ import annotations

import ast
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import stat
import tempfile
import time


CHILD_LAUNCHER_SHA256 = "b479e1725cfe23e14d791c0527a198abc155e61b8293c99bdf4604b1685c5c76"
RUN_COMMAND_SHA256 = "2253a7c3747ee5ecd03afebb1d84822c7f225c39cf747ebfddd8c696c8009db4"
SHA256 = re.compile(r"[0-9a-f]{64}")


def require(value, message):
    if not value:
        raise ValueError(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def read_regular(path, limit=1024 * 1024, *, content=True):
    """Bounded no-follow descriptor read/hash; reject changes during the read."""
    path = Path(path)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and 0 <= before.st_size <= limit,
                "Recovery input is not an ordinary bounded file: " + str(path))
        digest, blocks, total = hashlib.sha256(), [], 0
        while block := stream.read(min(1024 * 1024, limit + 1 - total)):
            total += len(block)
            require(total <= limit, "Recovery input grew beyond its limit")
            digest.update(block)
            if content:
                blocks.append(block)
        after = os.fstat(stream.fileno())
        require(total == before.st_size and all(getattr(before, key) == getattr(after, key)
                for key in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")),
                "Recovery input changed while being read")
    return (b"".join(blocks) if content else None), digest.hexdigest()


def read_json(path, limit=1024 * 1024):
    raw, checksum = read_regular(path, limit)
    try:
        value = json.loads(raw.decode("utf-8"), parse_constant=lambda value: (_ for _ in ()).throw(ValueError("Nonfinite JSON")))
    except (UnicodeError, RecursionError) as error:
        raise ValueError("Malformed recovery JSON") from error
    require(isinstance(value, dict), "Recovery JSON must be an object")
    return value, checksum


def contained(root, relative):
    root, relative = Path(root), Path(relative)
    require(root.absolute() == root.resolve(), "Symlink in recovery directory ancestry")
    require(not relative.is_absolute() and relative.parts and not any(part in {"..", "."} for part in relative.parts),
            "Recovery path must stay beneath its owned directory")
    current = root
    for part in relative.parts:
        current /= part
        require(not current.is_symlink(), "Symlink in recovery input path")
    require(root.resolve() in current.resolve().parents, "Recovery path escaped its owned directory")
    return current


def process_clock(pid):
    """Do not confuse unreadable /proc with an absent/exited identity."""
    try:
        directory = Path("/proc") / str(int(pid))
        raw = (directory / "stat").read_text()
        uid = directory.stat().st_uid
    except FileNotFoundError:
        return None
    fields = raw.rsplit(")", 1)[1].split()
    return {"pid": int(pid), "uid": uid, "state": fields[0],
            "ppid": int(fields[1]), "pgid": int(fields[2]), "sid": int(fields[3]),
            "start_ticks": int(fields[19])}


def process_identity(pid):
    identity = process_clock(pid)
    if identity is None:
        return None
    root = Path("/proc") / str(pid)
    try:
        identity.update(namespace=os.readlink(root / "ns/net"), cwd=os.readlink(root / "cwd"),
                        executable=os.readlink(root / "exe"),
                        argv=[item.decode("utf-8") for item in (root / "cmdline").read_bytes().split(b"\0") if item])
    except FileNotFoundError:
        return None
    return identity


def same_process(first, second):
    return bool(first and second and all(first[key] == second[key] for key in
                ("pid", "uid", "start_ticks", "namespace")))


def authorize(namespace_authorized, directory, prefix):
    attestation = namespace_authorized()
    require(isinstance(attestation, dict), "Recovery requires the existing root namespace attestation")
    namespace = os.readlink("/proc/self/ns/net")
    require(os.getuid() > 0 and os.geteuid() == os.getuid()
            and attestation.get("drop_to_uid") == os.getuid()
            and attestation.get("namespace") == namespace
            and attestation.get("host_namespace") != namespace
            and isinstance(attestation.get("host_namespace"), str)
            and re.fullmatch(r"net:\[[0-9]+\]", attestation["host_namespace"])
            and re.fullmatch(r"[0-9a-f]{32}", str(attestation.get("run_id")))
            and attestation.get("loopback_setup_only") is True,
            "Recovery namespace/UID does not match its attested non-host worker")
    directory, prefix = Path(directory).absolute(), Path(prefix).absolute()
    require(directory == directory.resolve() and str(directory) == attestation.get("run_dir")
            and prefix == directory / "installed" and prefix == prefix.resolve(),
            "Recovery must use this run's original installed prefix")
    for path in (directory, prefix, prefix / "app", prefix / "data", prefix / "model-pack"):
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid(), "Recovery directory ownership mismatch")
    return attestation


def installed_contract(prefix):
    """Bind the observed topology/model to the already verified installed manifests."""
    prefix = Path(prefix)
    installation, _ = read_json(prefix / "installation-receipt.json")
    app, app_sha = read_json(prefix / "app/app-manifest.json", 4 * 1024 * 1024)
    pack, pack_sha = read_json(prefix / "model-pack/manifest.json")
    require(installation.get("prefix") == str(prefix)
            and installation.get("application_manifest_sha256") == app_sha
            and installation.get("model_manifest_sha256") == pack_sha,
            "Installed recovery manifests do not match the installation receipt")
    required = ("magic_transcript_editor/child_process.py", "magic_transcript_editor/media.py",
                "magic_transcript_editor/transcription.py", "magic_transcript_editor/jobs.py",
                "magic_transcript_editor/server.py")
    entries = app.get("files")
    require(isinstance(entries, list), "Installed app manifest has no files")
    verified, sources = {}, {}
    for name in required:
        matches = [entry for entry in entries if isinstance(entry, dict) and entry.get("path") == name]
        require(len(matches) == 1, "Recovery topology file missing/duplicated in installed manifest")
        raw, checksum = read_regular(contained(prefix / "app", name), 4 * 1024 * 1024)
        require(matches[0].get("sha256") == checksum and matches[0].get("size_bytes") == len(raw),
                "Installed recovery topology file checksum mismatch")
        verified[name], sources[name] = checksum, raw
    require(verified[required[0]] == CHILD_LAUNCHER_SHA256, "Unreviewed parent-death launcher bytes")
    media_source = sources[required[1]].decode("utf-8")
    definitions = [node for node in ast.parse(media_source).body if isinstance(node, ast.FunctionDef) and node.name == "run_command"]
    require(len(definitions) == 1, "Unreviewed media child-launch topology")
    node = definitions[0]
    function = "".join(media_source.splitlines(keepends=True)[node.lineno - 1:node.end_lineno])
    require(hashlib.sha256(function.encode()).hexdigest() == RUN_COMMAND_SHA256,
            "Unreviewed media child-launch topology")
    model, runtime = pack.get("model", {}), pack.get("runtime", {})
    require(runtime.get("path") == "whisper-cli" and re.fullmatch(r"[0-9a-f]{40}", str(runtime.get("commit")))
            and isinstance(model.get("path"), str) and SHA256.fullmatch(str(model.get("sha256"))),
            "Invalid installed model/runtime identity")
    constants = {}
    for node in ast.parse(sources[required[2]].decode("utf-8")).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Constant):
            constants[node.targets[0].id] = node.value.value
    require(constants.get("EXPECTED_MODEL_SHA256") == model["sha256"]
            and constants.get("EXPECTED_RUNTIME_COMMIT") == runtime["commit"],
            "Installed recognizer source disagrees with model/runtime fingerprint")
    paths = {}
    for label, relative in (("runtime", runtime["path"]), ("model", model["path"])):
        path = contained(prefix / "model-pack", relative)
        matches = [entry for entry in pack.get("files", []) if isinstance(entry, dict) and entry.get("path") == relative]
        require(len(matches) == 1, "Installed model/runtime missing or duplicated")
        _, checksum = read_regular(path, 512 * 1024 * 1024, content=False)
        require(checksum == matches[0].get("sha256") and path.stat().st_size == matches[0].get("size_bytes"),
                "Installed model/runtime bytes changed")
        if label == "model":
            require(checksum == model["sha256"], "Installed model metadata checksum mismatch")
        paths[label] = str(path)
    require(os.access(paths["runtime"], os.X_OK), "Installed recognizer is not executable")
    return {**paths, "model_sha256": model["sha256"], "runtime_commit": runtime["commit"],
            "python": installation["prerequisites"]["python"]["path"],
            "application_manifest_sha256": app_sha, "model_manifest_sha256": pack_sha,
            "topology_files": verified}


def checkpoint(prefix, project_id, contract, *, required=False):
    require(isinstance(project_id, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", project_id), "Invalid recovery project ID")
    project_dir = contained(Path(prefix) / "data/projects", project_id)
    project, project_sha = read_json(project_dir / "project.json", 32 * 1024 * 1024)
    require(project.get("id") == project_id and project.get("words") == [],
            "Recovery requires the unchanged, not-yet-transcribed imported project")
    source = contained(project_dir, project["media"]["file"])
    expected_source = project["media"]["sha256"]
    require(SHA256.fullmatch(str(expected_source)), "Invalid recovery source hash")
    work = contained(project_dir, ".work/transcription-v1")
    result, receipt = work / "chunk-0000.json", work / "chunk-0000.receipt.json"
    if not receipt.exists():
        require(not required, "Completed chunk receipt disappeared")
        return None
    raw, result_sha = read_json(result, 16 * 1024 * 1024)
    saved, receipt_sha = read_json(receipt, 65536)
    journal, journal_sha = read_json(work / "resume.json", 65536)
    fingerprint = {"source_sha256": expected_source, "model_sha256": contract["model_sha256"],
                   "runtime_commit": contract["runtime_commit"], "chunk_seconds": 300, "overlap_seconds": 1,
                   "audio_preparation": "source-relative first_pts=0; mono16k PCM; pad/trim to source duration v2",
                   "alignment": "whisper.cpp word segmentation, standard estimated token timing"}
    require(journal == fingerprint and saved.get("fingerprint") == fingerprint and saved.get("sha256") == result_sha
            and saved.get("chunk") == 0 and saved.get("start") == 0 and saved.get("end") == 300
            and saved.get("read_start") == 0 and saved.get("read_end") == 301,
            "Completed chunk fingerprint/checksum/bounds mismatch")
    require(isinstance(raw.get("transcription"), list) and any(isinstance(item, dict)
            and isinstance(item.get("text"), str) and item["text"].strip() for item in raw["transcription"]),
            "Completed checkpoint contains no recognized text")
    return {"project_dir": str(project_dir), "work": str(work), "project_sha256": project_sha,
            "source": str(source), "source_sha256": expected_source, "fingerprint": fingerprint,
            "result_sha256": result_sha, "receipt_sha256": receipt_sha, "journal_sha256": journal_sha}


def check_server(server, prefix, contract, namespace):
    require(server is not None and server.poll() is None, "Owned server is not running")
    identity = process_identity(server.pid)
    require(identity is not None and identity["state"] != "Z" and identity["uid"] == os.getuid()
            and identity["namespace"] == namespace and identity["ppid"] == os.getpid()
            and identity["pgid"] == server.pid and identity["sid"] == server.pid,
            "Server is not this controller's private-session child")
    prefix = Path(prefix)
    require(identity["cwd"] == str(prefix / "app")
            and Path(identity["executable"]).resolve() == Path(contract["python"]).resolve()
            and identity["argv"][1:3] == ["-m", "magic_transcript_editor"],
            "Server executable/module/cwd differs from this installation")
    arguments = identity["argv"]
    for flag, value in (("--model-pack", str(prefix / "model-pack")), ("--data-dir", str(prefix / "data"))):
        require(arguments.count(flag) == 1 and arguments.index(flag) + 1 < len(arguments)
                and arguments[arguments.index(flag) + 1] == value, "Server installation arguments differ")
    require(arguments.count("--no-browser") == 1, "Recovery server must not own an external user browser")
    state, _ = read_json(prefix / "data/server.json", 65536)
    require(state.get("pid") == server.pid, "Installed server receipt PID mismatch")
    return identity


def active_recognizer(server_identity, snapshot, contract):
    children = []
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        try:
            basic = process_clock(int(path.name))
            if basic and basic["uid"] == os.getuid() and basic["ppid"] == server_identity["pid"] and basic["state"] != "Z":
                current = process_identity(basic["pid"])
                if current:
                    children.append(current)
        except FileNotFoundError:
            continue
    if not children:
        return None
    require(len(children) == 1, "Ambiguous active server child; refusing crash injection")
    child = children[0]
    work = Path(snapshot["work"])
    expected = [contract["runtime"], "-m", contract["model"], "-f", str(work / "chunk-0001.wav"),
                "-l", "en", "-t", "2", "-ojf", "-ml", "1", "-sow", "-of", str(work / "chunk-0001.recognition")]
    launcher = [contract["python"], str(Path(server_identity["cwd"]) / "magic_transcript_editor/child_process.py"),
                str(server_identity["pid"]), *expected]

    def private(candidate):
        return bool(candidate and candidate["uid"] == os.getuid()
                    and candidate["ppid"] == server_identity["pid"]
                    and candidate["namespace"] == server_identity["namespace"]
                    and candidate["pgid"] == candidate["pid"] and candidate["sid"] == candidate["pid"])

    def recognized(candidate):
        return candidate["executable"] == contract["runtime"] and candidate["argv"] == expected

    def launching(candidate):
        return candidate["executable"] == contract["python"] and candidate["argv"] == launcher

    require(private(child), "Active child is not the controller's private installed recognizer child")
    if launching(child):
        return None  # The reviewed single-thread launcher has not exec'd yet.
    if not recognized(child):
        # /proc/exe and cmdline can straddle exec. Accept only a coherent fresh
        # tuple for the same private identity; stable unexpected children fail.
        fresh = process_identity(child["pid"])
        require(same_process(fresh, child) and private(fresh), "Active child identity changed during exec observation")
        child = fresh
        if launching(child):
            return None
    require(recognized(child), "Active child is not the exact next installed recognizer chunk")
    require(not (work / "chunk-0001.receipt.json").exists(), "Missed first-chunk crash trigger")
    require(not (work / "chunk-0001.wav").is_symlink() and (work / "chunk-0001.wav").is_file(),
            "Active next-chunk audio is missing or not an ordinary file")
    return child


def wait_child_exit(child, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = process_clock(child["pid"])
        if current is None or current["start_ticks"] != child["start_ticks"]:
            return {"ceased_execution": True, "observed_state": "absent" if current is None else "pid_reused", "reaped_by_controller": False}
        if current["state"] == "Z":
            try:
                pid, status = os.waitpid(child["pid"], os.WNOHANG)
            except ChildProcessError:
                pid, status = 0, None
            return {"ceased_execution": True, "observed_state": "zombie", "reaped_by_controller": pid == child["pid"],
                    "wait_status": status}
        time.sleep(.02)
    raise TimeoutError("Recorded recognizer continued after parent SIGKILL; no cleanup signal has been sent")


def retained_chunks(snapshot):
    """Capture a possible receipt committed in the final check/signal race too."""
    work, retained = Path(snapshot["work"]), []
    names = {path.name for path in work.glob("chunk-*.receipt.json")}
    require(names <= {"chunk-0000.receipt.json", "chunk-0001.receipt.json"},
            "Unexpected preexisting later checkpoints in the fresh recovery run")
    for index in (0, 1):
        receipt_path = work / f"chunk-{index:04d}.receipt.json"
        if not receipt_path.exists():
            continue
        saved, receipt_sha = read_json(receipt_path, 65536)
        raw, result_sha = read_json(work / f"chunk-{index:04d}.json", 16 * 1024 * 1024)
        require(saved.get("chunk") == index and saved.get("fingerprint") == snapshot["fingerprint"]
                and saved.get("sha256") == result_sha and saved.get("start") == index * 300
                and saved.get("end") == (index + 1) * 300
                and saved.get("read_start") == max(0, index * 300 - 1)
                and saved.get("read_end") == (index + 1) * 300 + 1
                and isinstance(raw.get("transcription"), list) and raw["transcription"],
                "Retained post-crash chunk identity mismatch")
        retained.append({"chunk": index, "result_sha256": result_sha, "receipt_sha256": receipt_sha})
    require(retained and retained[0]["result_sha256"] == snapshot["result_sha256"]
            and retained[0]["receipt_sha256"] == snapshot["receipt_sha256"], "Retained first checkpoint changed")
    return retained


def set_subreaper():
    libc = ctypes.CDLL(None, use_errno=True)
    previous = ctypes.c_int()
    if libc.prctl(37, ctypes.byref(previous), 0, 0, 0) or libc.prctl(36, 1, 0, 0, 0):
        raise OSError(ctypes.get_errno(), "Could not establish recovery controller subreaper")
    return libc, previous.value


def persist(directory, record):
    descriptor, name = tempfile.mkstemp(prefix=".asr-recovery-", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(record, stream, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, Path(directory) / "asr-recovery.json")
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        Path(name).unlink(missing_ok=True)


def exercise_recovery(api, initial_job_id, project_id, prefix, directory, receipt, timeout,
                      get_server, stop_server, start_server, namespace_authorized,
                      wait_completed, native_resume=None, *, trigger_timeout=900,
                      child_exit_timeout=10, poll_interval=.2):
    """Return the distinct resumed completed job; every unmet guard fails closed.

    namespace_authorized() returns namespace_ownership's attestation dict.
    start_server() reboots the existing API token. wait_completed(job_id, timeout)
    waits for the exact resumed job. native_resume(), when
    supplied, reloads the owned page, trusted-clicks Resume and returns its job ID.
    """
    require("asr_recovery" not in receipt and not (Path(directory) / "asr-recovery.json").exists(),
            "Recovery injection is one-shot for this run")
    require(isinstance(initial_job_id, str) and re.fullmatch(r"[0-9a-f]{32}", initial_job_id),
            "Recovery requires the exact initial job ID")
    require(all(type(value) in (int, float) and math.isfinite(value) and value > 0
                for value in (timeout, trigger_timeout, child_exit_timeout, poll_interval)), "Invalid recovery wait bounds")
    record = {"schema_version": 1, "started_at_utc": now(), "passed": False, "injection_count": 0,
              "scope": "Actual installed recognizer parent interruption/resume; no recognition accuracy or listening claim",
              "initial_job_id": initial_job_id, "project_id": project_id, "signals": []}
    receipt["asr_recovery"] = record
    deadline, authorized, subreaper = time.monotonic() + timeout, False, None
    try:
        authority = authorize(namespace_authorized, directory, prefix)
        authorized = True
        record["namespace"] = authority
        contract = installed_contract(prefix)
        record["installed_contract"] = contract
        subreaper = set_subreaper()
        trigger_deadline = min(deadline, time.monotonic() + trigger_timeout)
        while time.monotonic() < trigger_deadline:
            job = api.request("GET", "/api/jobs/" + initial_job_id)
            require(job.get("id") == initial_job_id and job.get("project_id") == project_id and job.get("kind") == "transcribe"
                    and job.get("status") in {"queued", "running"}, "Initial transcription ended before the crash trigger")
            snapshot = checkpoint(prefix, project_id, contract)
            if snapshot and job["status"] == "running":
                server = get_server()
                owner = check_server(server, prefix, contract, authority["namespace"])
                child = active_recognizer(owner, snapshot, contract)
                if child:
                    break
            time.sleep(poll_interval)
        else:
            raise TimeoutError("No valid first-chunk/active-next-child crash trigger within the explicit bound")
        authorize(namespace_authorized, directory, prefix)
        require(checkpoint(prefix, project_id, contract, required=True) == snapshot, "Checkpoint changed before injection")
        _, actual_source_sha = read_regular(snapshot["source"], 4 * 1024 ** 3, content=False)
        require(actual_source_sha == snapshot["source_sha256"], "Imported source bytes changed before injection")
        require(same_process(check_server(get_server(), prefix, contract, authority["namespace"]), owner), "Server identity changed before injection")
        require(same_process(active_recognizer(owner, snapshot, contract), child), "Recognizer identity changed before injection")
        require(installed_contract(prefix) == contract, "Installed model/topology changed before injection")
        require(time.monotonic() < deadline, "Overall wait expired before injection")
        record.update(before= snapshot, server_before=owner, recognizer_before=child, initial_job=job)
        persist(directory, record)
        pidfd = os.pidfd_open(owner["pid"], 0)
        try:
            require(same_process(process_identity(owner["pid"]), owner), "Server identity changed after pidfd_open")
            require(same_process(active_recognizer(owner, snapshot, contract), child), "Recognizer changed after pidfd_open")
            record["injection_count"] = 1
            signal.pidfd_send_signal(pidfd, signal.SIGKILL)
            record["signals"].append({"pid": owner["pid"], "start_ticks": owner["start_ticks"], "signal": "SIGKILL", "method": "pidfd", "at_utc": now()})
        finally:
            os.close(pidfd)
        server.wait(timeout=min(10, child_exit_timeout))
        record["server_returncode"] = server.returncode
        require(server.returncode == -signal.SIGKILL, "Owned server did not exit from the injected SIGKILL")
        record["child_exit_before_cleanup"] = wait_child_exit(child, child_exit_timeout)
        child_exit = record["child_exit_before_cleanup"]
        require(child_exit["reaped_by_controller"] and child_exit.get("wait_status") is not None
                and os.WIFSIGNALED(child_exit["wait_status"])
                and os.WTERMSIG(child_exit["wait_status"]) == signal.SIGKILL,
                "Recognizer parent-death SIGKILL/reaping was not established before cleanup")
        record["child_exit_observed_at_utc"] = now()
        require(checkpoint(prefix, project_id, contract, required=True) == snapshot, "Saved project/chunk changed across crash")
        record["retained_chunks_after_crash"] = retained_chunks(snapshot)
        stop_server()  # Already reaped; closes old log, never namespace cleanup.
        old_token = api.token
        start_server()  # Existing callback bootstraps fresh CSRF credentials.
        new_owner = check_server(get_server(), prefix, contract, authority["namespace"])
        require(not same_process(new_owner, owner), "Restart did not create a distinct installed server")
        require(isinstance(api.token, str) and api.token and api.token != old_token, "Restart did not bootstrap a fresh API token")
        require(checkpoint(prefix, project_id, contract, required=True) == snapshot, "Restart changed saved project/chunk")
        old_job = api.request("GET", "/api/jobs/" + initial_job_id)
        current = api.project(project_id)
        recovery = current.get("transcription_recovery", {})
        require(old_job.get("id") == initial_job_id and old_job.get("status") == "interrupted"
                and old_job.get("project_id") == project_id and not current.get("active_jobs")
                and recovery.get("last_job_id") == initial_job_id and recovery.get("can_resume") is True,
                "Restart did not expose the exact interrupted recoverable job")
        record.update(server_after=new_owner, interrupted_job=old_job, recovery_metadata=recovery,
                      resume_method="native trusted Resume click after page reload" if native_resume else "explicit local API POST; no native Resume-click claim")
        require(time.monotonic() < deadline, "Overall recovery wait expired before resume")
        if native_resume:
            new_job_id = native_resume()
        else:
            new_job_id = api.request("POST", f"/api/projects/{project_id}/transcribe", {}, expected=202)["job_id"]
        require(isinstance(new_job_id, str) and re.fullmatch(r"[0-9a-f]{32}", new_job_id)
                and new_job_id != initial_job_id, "Resume did not create a distinct real job")
        record["resume_job_id"] = new_job_id
        persist(directory, record)
        remaining = deadline - time.monotonic()
        require(remaining > 0, "Overall recovery workflow wait expired")
        completed = wait_completed(new_job_id, remaining)
        require(completed.get("id") == new_job_id and completed.get("project_id") == project_id
                and completed.get("kind") == "transcribe" and completed.get("status") == "complete",
                "Wrong resumed completed job")
        final = api.project(project_id)
        metadata = final.get("transcription", {})
        require(final.get("words") and type(metadata.get("resumed_chunks")) is int
                and metadata["resumed_chunks"] == len(record["retained_chunks_after_crash"]),
                "Completed resume did not preserve/reuse a valid recognition chunk")
        work = Path(snapshot["work"])
        _, final_chunk = read_json(work / "chunk-0000.json", 16 * 1024 * 1024)
        saved, final_receipt = read_json(work / "chunk-0000.receipt.json", 65536)
        journal, journal_sha = read_json(work / "resume.json", 65536)
        _, final_source = read_regular(snapshot["source"], 4 * 1024 ** 3, content=False)
        require(final_chunk == snapshot["result_sha256"] and final_receipt == snapshot["receipt_sha256"]
                and saved["fingerprint"] == snapshot["fingerprint"] and journal == snapshot["fingerprint"]
                and journal_sha == snapshot["journal_sha256"] and final_source == snapshot["source_sha256"],
                "Completed resume changed source/retained checkpoint identity")
        for retained in record["retained_chunks_after_crash"]:
            index = retained["chunk"]
            _, result_sha = read_json(work / f"chunk-{index:04d}.json", 16 * 1024 * 1024)
            saved_chunk, receipt_sha = read_json(work / f"chunk-{index:04d}.receipt.json", 65536)
            require(result_sha == retained["result_sha256"] and receipt_sha == retained["receipt_sha256"]
                    and saved_chunk.get("fingerprint") == snapshot["fingerprint"], "A reused checkpoint changed after resume")
        require(installed_contract(prefix) == contract, "Installed recognition/topology bytes changed during recovery")
        record.update(passed=True, completed_job=completed, resumed_chunks=metadata["resumed_chunks"],
                      word_count=len(final["words"]), final_chunk0_sha256=final_chunk,
                      final_chunk0_receipt_sha256=final_receipt, final_source_sha256=final_source)
        return completed
    except BaseException as error:
        record["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        restore_error = None
        if subreaper:
            libc, previous = subreaper
            if libc.prctl(36, previous, 0, 0, 0):
                record["subreaper_restore_error"] = ctypes.get_errno()
                record["passed"] = False
                restore_error = OSError(ctypes.get_errno(), "Could not restore controller subreaper state")
        record["finished_at_utc"] = now()
        if authorized:
            persist(directory, record)
        if restore_error:
            raise restore_error
