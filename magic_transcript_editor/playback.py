"""Verified, disposable browser playback copies of unchanged source media.

The source clock and project edit state remain authoritative. The cache covers
the entire source, never its current cuts, and does not require a model/network.
"""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import time

from . import media
from .domain import ProjectError, frame_rate, utcnow


PLAYBACK_VERSION = "playback-v1"
_CACHE_PARTS = (".work", PLAYBACK_VERSION)
_THREAD_LOCKS = {}
_LOCKS_LOCK = threading.Lock()


def _identity(project):
    metadata = project.get("media", {})
    filename = metadata.get("file")
    basename = filename[6:] if isinstance(filename, str) and filename.startswith("media/") else filename
    if (not isinstance(filename, str) or not filename or len(filename) > 255
            or basename in (".", "..") or any(character in basename for character in "/\\:\x00")
            or Path(basename).name != basename):
        raise ProjectError("Source media must be a local project filename")
    digest = metadata.get("sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        raise ProjectError("Playback preparation requires the saved source checksum")
    duration = metadata.get("duration")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration <= 0:
        raise ProjectError("Invalid source duration")
    if type(metadata.get("has_video")) is not bool:
        raise ProjectError("Invalid source video flag")
    return {"playback_version": PLAYBACK_VERSION,
            "render_version": getattr(media, "RENDER_VERSION", "source-clock-cfr-v1"),
            "source_file": filename, "source_sha256": digest.lower(),
            "source_duration": float(duration), "fps": frame_rate(project),
            "has_video": metadata["has_video"]}


def _regular(path, label):
    """Reject symlinks and special files rather than following cache redirects."""
    try:
        result = path.lstat()
    except FileNotFoundError:
        raise ProjectError(f"{label} is missing") from None
    if not stat.S_ISREG(result.st_mode):
        raise ProjectError(f"{label} must be a regular local file")
    return result


def _fingerprint(result):
    return {"bytes": result.st_size, "mtime_ns": result.st_mtime_ns,
            "device": result.st_dev, "inode": result.st_ino}


def _paths(project, project_dir, create=False):
    identity = _identity(project)
    directory = Path(project_dir).resolve(strict=True)
    source = directory / identity["source_file"]
    if source.parent != directory:
        if source.parent.is_symlink() or not source.parent.is_dir() or source.parent.resolve() != directory / "media":
            raise ProjectError("Source media directory must be local to this project")
    _regular(source, "Source media")
    cache = directory
    for name in _CACHE_PARTS:
        cache = cache / name
        if cache.is_symlink():
            raise ProjectError("Playback cache must be local to this project")
        if create:
            cache.mkdir(exist_ok=True)
        if cache.exists() and not cache.is_dir():
            raise ProjectError("Playback cache is not a directory")
    output = cache / ("playback.mp4" if identity["has_video"] else "playback.wav")
    return directory, source, cache, output, identity


def _receipt(cache):
    path = cache / "receipt.json"
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 32000:
        return None
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError, UnicodeError):
        return None
    return result if isinstance(result, dict) else None


def _ready(receipt, identity, source, output):
    artifact = receipt.get("output") if isinstance(receipt, dict) else None
    if (not isinstance(artifact, dict) or receipt.get("identity") != identity
            or artifact.get("name") != output.name or not isinstance(receipt.get("verified_at"), str)):
        return False
    duration = receipt.get("duration")
    expected_frames = max(1, round(identity["source_duration"] * identity["fps"]))
    if (isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration)
            or abs(duration - expected_frames / identity["fps"]) > .000001
            or receipt.get("frame_count") != (expected_frames if identity["has_video"] else None)):
        return False
    try:
        source_stat = _fingerprint(_regular(source, "Source media"))
        output_stat = _fingerprint(_regular(output, "Playback copy"))
    except ProjectError:
        return False
    return (receipt.get("source_stat") == source_stat
            and artifact.get("stat") == output_stat
            and isinstance(artifact.get("sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", artifact["sha256"]) is not None)


def _info(directory, output, receipt, reused=False):
    identity = receipt["identity"]
    return {"status": "ready", "version": PLAYBACK_VERSION,
            "render_version": identity["render_version"],
            "file": output.relative_to(directory).as_posix(), "name": output.name,
            "content_type": "video/mp4" if identity["has_video"] else "audio/wav",
            "source_sha256": identity["source_sha256"],
            "sha256": receipt["output"]["sha256"], "bytes": receipt["output"]["stat"]["bytes"],
            "duration": receipt["duration"], "source_duration": identity["source_duration"],
            "frame_count": receipt["frame_count"], "has_video": identity["has_video"],
            "verified_at": receipt["verified_at"], "integrity_check": "unchanged_stat_fingerprints",
            "reused": reused}


def get_playback_info(project, project_dir):
    """Lightweight view only: no subprocess, writes or whole-file hashing.

    Ready means the completed receipt matches the current render/source identity
    and both files still have their recorded stat fingerprints. Call prepare to
    reverify actual hashes before reuse, including after an explicit repair.
    """
    try:
        directory, source, cache, output, identity = _paths(project, project_dir)
        receipt = _receipt(cache)
        if _ready(receipt, identity, source, output):
            return _info(directory, output, receipt)
        return {"status": "not_ready", "version": PLAYBACK_VERSION}
    except (ProjectError, OSError) as error:
        return {"status": "not_ready", "version": PLAYBACK_VERSION, "reason": str(error)}


@contextmanager
def _locked(cache, cancel=None):
    # Jobs in one process and separately opened local app instances cannot write
    # the same fixed output concurrently. A crash releases the OS lock.
    key = str(cache)
    with _LOCKS_LOCK:
        lock = _THREAD_LOCKS.setdefault(key, threading.Lock())
    while not lock.acquire(timeout=.15):
        _cancelled(cancel)
    try:
        lock_path = cache / "prepare.lock"
        descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise ProjectError("Playback lock must be a regular local file")
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    _cancelled(cancel)
                    time.sleep(.15)
            yield
        finally:
            os.close(descriptor)
    finally:
        lock.release()


def _cancelled(cancel):
    if cancel and cancel.is_set():
        raise media.Cancelled("Playback preparation cancelled. Your source and saved edits are intact.")


def _atomic_receipt(path, receipt):
    descriptor, name = tempfile.mkstemp(prefix=".receipt-", suffix=".json", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(receipt, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


def prepare_playback(project, project_dir, progress=None, cancel=None):
    """Create/reverify a complete source-clock playback copy, without edits.

    Returns relative-path metadata only. This never writes the project, source,
    transcript, cuts, captions or history. Callers own job status and URL mapping.
    A completion receipt is published last; partial/failed files are never ready.
    """
    _cancelled(cancel)
    directory, source, cache, output, identity = _paths(project, project_dir, create=True)
    with _locked(cache, cancel):
        _cancelled(cancel)
        source_stat = _fingerprint(_regular(source, "Source media"))
        if media.sha256_file(source) != identity["source_sha256"]:
            # An old completed copy cannot conceal changed source bytes.
            (cache / "receipt.json").unlink(missing_ok=True)
            raise ProjectError("Source media checksum changed. Restore the original source before preparing playback.")
        if _fingerprint(_regular(source, "Source media")) != source_stat:
            raise ProjectError("Source media changed while its checksum was checked")
        _cancelled(cancel)
        receipt = _receipt(cache)
        if _ready(receipt, identity, source, output):
            if media.sha256_file(output) == receipt["output"]["sha256"]:
                if _ready(receipt, identity, source, output):
                    _cancelled(cancel)
                    receipt["verified_at"] = utcnow()
                    _atomic_receipt(cache / "receipt.json", receipt)
                    if progress:
                        progress(1.0)
                    return {**_info(directory, output, receipt, reused=True), "integrity_check": "sha256"}
        # Old/malformed markers and interrupted output files are disposable.
        # Removing the marker first prevents serving an old file during repair.
        (cache / "receipt.json").unlink(missing_ok=True)
        if output.is_symlink():
            raise ProjectError("Playback copy must be a regular local file")
        with tempfile.TemporaryDirectory(prefix=".build-", dir=cache) as temporary:
            work = Path(temporary)
            staged = work / output.name
            ranges = [{"source_start": 0.0, "source_end": identity["source_duration"]}]
            render = media.render_ranges(project, source, ranges, staged, work / "render", cancel, progress)
            _cancelled(cancel)
            if abs(render["duration"] - identity["source_duration"]) > 1 / identity["fps"] + .002:
                raise ProjectError("Playback duration does not match the source clock")
            # Verify again after rendering; a changed original cannot acquire a
            # completion marker by racing the initial checksum.
            if (media.sha256_file(source) != identity["source_sha256"]
                    or _fingerprint(_regular(source, "Source media")) != source_stat):
                raise ProjectError("Source media changed while preparing playback")
            digest = media.sha256_file(staged)
            _cancelled(cancel)
            with staged.open("rb") as handle:
                os.fsync(handle.fileno())
            os.replace(staged, output)
            receipt = {"identity": identity, "verified_at": utcnow(), "source_stat": source_stat,
                       "duration": render["duration"],
                       "frame_count": render["frames"] if identity["has_video"] else None,
                       "output": {"name": output.name, "sha256": digest,
                                  "stat": _fingerprint(_regular(output, "Playback copy"))}}
            _cancelled(cancel)
            _atomic_receipt(cache / "receipt.json", receipt)
        if progress:
            progress(1.0)
        return {**_info(directory, output, receipt), "integrity_check": "sha256"}
