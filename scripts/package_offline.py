#!/usr/bin/env python3
"""Create separate local application/model archives from an explicit allowlist.

No downloads, publishing, environment installs, current projects or credentials.
The application archive and model archive extract into sibling directories.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import tempfile

from build_model_pack import ROOT, atomic_json, digest
from verify_model_pack import verify


REQUIRED = (
    "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "install.sh",
    "scripts/build_model_pack.py", "scripts/verify_model_pack.py", "scripts/package_offline.py",
    "magic_transcript_editor/__init__.py", "magic_transcript_editor/__main__.py",
    "docs/offline-install.md", "docs/model-pack.md", "docs/verification-status.md",
    "licenses/model-sources.json", "licenses/openai-whisper-MIT.txt", "licenses/whisper.cpp-MIT.txt",
    "licenses/GCC-runtime-copyright.txt", "licenses/GCC-Runtime-Library-Exception-3.1.txt",
    "licenses/GPL-3.0.txt", "licenses/gcc-runtime-sources.json",
    "benchmark/source-license-notes.md",
    "evidence/model-sample-standard.json", "evidence/model-sample-dtw-enabled.json",
)
PATTERNS = (
    "magic_transcript_editor/*.py", "magic_transcript_editor/static/*.html",
    "magic_transcript_editor/static/*.css", "magic_transcript_editor/static/*.js",
    "magic_transcript_editor/static/*.svg", "docs/*.md", "licenses/*.txt", "licenses/*.json",
    "tests/*.py", "scripts/*.py",
)
OPTIONAL = (
    "MODEL_LICENSE_MANIFEST.json", "SOURCE_PROVENANCE.json",
    "evidence/final-candidate-audit/upstream-sample-rights.md",
    "benchmark/fixture-plan.md", "benchmark/fixture-manifest.json", "benchmark/export-contract.md",
    "benchmark/source-license-commons-api.json", "benchmark/source-license-youtube-primary.json",
    "benchmark/source-license-download-receipt.json",
    "benchmark/handoff-amendments.md", "benchmark/build-clock.json",
    "benchmark/target-cut-amendment.md", "benchmark/offline-workflow-v2.json",
    "evidence/recognition-review-v2.json", "evidence/amended-cut-ui/receipt.json",
    "evidence/model-sample-input.json", "evidence/model-sample-comparison.json",
    "evidence/chunk-overlap-windows.json",
    "evidence/model-sample-standard-receipt.json", "evidence/model-sample-dtw-enabled-receipt.json",
)


def source_paths(root: Path) -> list[str]:
    paths = set(REQUIRED)
    for pattern in PATTERNS:
        paths.update(path.relative_to(root).as_posix() for path in root.glob(pattern) if path.is_file())
    paths.update(name for name in OPTIONAL if (root / name).is_file())
    for name in sorted(paths):
        path = root / name
        if not path.is_file() or path.is_symlink() or root not in path.resolve().parents:
            raise ValueError(f"Required ordinary source file unavailable: {name}")
        if any(part in {".git", ".env", "data", "node_modules", "__pycache__"} for part in PurePosixPath(name).parts):
            raise ValueError(f"Forbidden package source path: {name}")
    return sorted(paths)


def file_entry(root: Path, name: str) -> dict:
    path = root / name
    return {"path": name, "size_bytes": path.stat().st_size, "sha256": digest(path),
            "mode": path.stat().st_mode & 0o777}


def source_state(root: Path) -> dict:
    environment = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    try:
        commit = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True, env=environment).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"], check=True, capture_output=True, text=True, env=environment).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return {"git_commit": None, "tracked_changes_present": None, "identity": "Per-file SHA-256 manifest identifies these exact packaged bytes"}
    return {"git_commit": commit, "tracked_changes_present": bool(dirty),
            "identity": "Per-file SHA-256 identifies the bundle, including any uncommitted allowlisted files"}


def add_bytes(tar: tarfile.TarFile, name: str, value: bytes, timestamp: int, mode: int = 0o644) -> None:
    info = tarfile.TarInfo(name)
    info.size, info.mode, info.mtime = len(value), mode, timestamp
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    tar.addfile(info, io.BytesIO(value))


def write_archive(target: Path, root: Path, entries: list[dict], prefix: str, timestamp: int, extra: dict[str, bytes] | None = None) -> None:
    with tarfile.open(target, "w:gz", compresslevel=1) as tar:
        for item in entries:
            path = root / item["path"]
            # Read after computing the manifest so a concurrent source edit
            # cannot silently create an archive with stale checksums.
            with path.open("rb") as stream:
                info = tarfile.TarInfo(prefix + "/" + item["path"])
                info.size, info.mode, info.mtime = item["size_bytes"], item["mode"], timestamp
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                tar.addfile(info, stream)
        for name, value in (extra or {}).items():
            add_bytes(tar, prefix + "/" + name, value, timestamp)


def check_archive(path: Path, entries: list[dict], prefix: str, extra: dict[str, bytes] | None = None) -> None:
    expected = {prefix + "/" + item["path"]: (item["size_bytes"], item["sha256"]) for item in entries}
    expected.update({prefix + "/" + name: (len(value), hashlib.sha256(value).hexdigest()) for name, value in (extra or {}).items()})
    seen = set()
    with tarfile.open(path, "r:gz") as tar:
        for member in tar:
            if not member.isfile() or member.name not in expected or member.name in seen:
                raise ValueError(f"Unexpected archive member: {member.name}")
            stream = tar.extractfile(member)
            result = hashlib.sha256()
            size = 0
            while block := stream.read(1024 * 1024):
                result.update(block)
                size += len(block)
            if (size, result.hexdigest()) != expected[member.name]:
                raise ValueError(f"Archive content changed during packaging: {member.name}")
            seen.add(member.name)
    if seen != set(expected):
        raise ValueError("Archive file table is incomplete")


def package(output: Path, pack: Path, name: str) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", name) or name in {".", ".."}:
        raise ValueError("Use a simple archive name without paths")
    source_files = [file_entry(ROOT, path) for path in source_paths(ROOT)]
    pack_verification = verify(pack)
    pack_manifest = json.loads((pack / "manifest.json").read_text(encoding="utf-8"))
    pack_names = sorted({item["path"] for item in pack_manifest["files"]} | {"manifest.json"})
    pack_files = [file_entry(pack, path) for path in pack_names]
    now = datetime.now(timezone.utc)
    app_manifest = {"schema_version": 1, "product": "Magic Transcript Editor by Magic Hour", "created_at_utc": now.isoformat(),
                    "application_license": "MIT; separate third-party notices and benchmark terms apply",
                    "source_state": source_state(ROOT), "files": source_files,
                    "excluded": ["Current projects and exports", "Customer media", "Credentials", "Git metadata", "Python/FFmpeg/browser binaries", "Model weights (separate archive)"]}
    app_manifest_bytes = (json.dumps(app_manifest, indent=2) + "\n").encode("utf-8")
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".package-", dir=output) as temporary:
        staging = Path(temporary)
        app_name, model_name = name + "-app.tar.gz", name + "-model-pack.tar.gz"
        app_archive, model_archive = staging / app_name, staging / model_name
        write_archive(app_archive, ROOT, source_files, name + "/app", int(now.timestamp()), {"app-manifest.json": app_manifest_bytes})
        write_archive(model_archive, pack, pack_files, name + "/model-pack", int(now.timestamp()))
        check_archive(app_archive, source_files, name + "/app", {"app-manifest.json": app_manifest_bytes})
        check_archive(model_archive, pack_files, name + "/model-pack")
        manifest = {"schema_version": 1, "product": app_manifest["product"], "created_at_utc": now.isoformat(), "extraction_root": name,
                    "source_state": app_manifest["source_state"], "app_manifest_sha256": hashlib.sha256(app_manifest_bytes).hexdigest(),
                    "platform": pack_manifest["platform"], "pack_id": pack_manifest["pack_id"],
                    "archives": [file_entry(staging, app_name), file_entry(staging, model_name)],
                    "verification": {"archive_contents": "all member sizes and SHA-256 verified", "model_pack_integrity": pack_verification["file_integrity"],
                                     "runtime_help": pack_verification["runtime_help"], "clean_install_workflow": "separate receipt required"},
                    "installation": f"Extract both archives, then run {name}/app/install.sh --prefix /absolute/empty/directory",
                    "network_calls": 0, "publication": "none; local artifacts only"}
        atomic_json(staging / "bundle-manifest.json", manifest)
        checksums = "".join(f"{digest(staging / filename)}  {filename}\n" for filename in (app_name, model_name, "bundle-manifest.json"))
        (staging / "SHA256SUMS").write_text(checksums, encoding="utf-8")
        for filename in (app_name, model_name, "bundle-manifest.json", "SHA256SUMS"):
            os.replace(staging / filename, output / filename)
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    parser.add_argument("--model-pack", type=Path, default=ROOT / "model-pack")
    parser.add_argument("--name", default="magic-transcript-editor-linux-aarch64")
    parser.add_argument("--plan", action="store_true", help="Print the exact source allowlist without creating archives.")
    args = parser.parse_args()
    try:
        if args.plan:
            print(json.dumps({"source_files": source_paths(ROOT), "model_pack": str(args.model_pack.resolve()), "archives_created": 0}, indent=2))
        else:
            manifest = package(args.output_dir.resolve(), args.model_pack.resolve(), args.name)
            print(json.dumps({"output_dir": str(args.output_dir.resolve()), "archives": manifest["archives"], "publication": "none"}, indent=2))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, tarfile.TarError) as error:
        print(f"Offline packaging failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
