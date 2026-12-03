#!/usr/bin/env python3
"""Verify a local model pack without network calls or package installation."""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from build_model_pack import COMMIT, MODEL_NAME, MODEL_REVISION, MODEL_SHA256, MODEL_SIZE, PACK_ID, ROOT, SOURCE_SHA256, atomic_json, digest


def verify(pack: Path, smoke_wav: Path | None = None) -> dict:
    manifest = json.loads((pack / "manifest.json").read_text())
    if manifest.get("schema_version") != 1 or manifest.get("pack_id") != PACK_ID:
        raise ValueError("Unknown model pack format or identity")
    if manifest["runtime"]["commit"] != COMMIT or manifest["runtime"]["source_archive_sha256"] != SOURCE_SHA256:
        raise ValueError("Runtime source does not match the pinned release")
    if manifest["model"]["revision"] != MODEL_REVISION or manifest["model"]["sha256"] != MODEL_SHA256:
        raise ValueError("Model does not match the pinned model revision")
    if manifest["runtime"].get("path") != "whisper-cli" or manifest["model"].get("path") != MODEL_NAME:
        raise ValueError("Runtime and model paths do not match the verified pack roles")
    required_roles = {"whisper-cli": "runtime", MODEL_NAME: "model",
                      "licenses/whisper.cpp-MIT.txt": "license-notice", "licenses/openai-whisper-MIT.txt": "license-notice",
                      "licenses/GCC-runtime-copyright.txt": "license-notice", "licenses/GPL-3.0.txt": "license-notice",
                      "licenses/GCC-Runtime-Library-Exception-3.1.txt": "license-notice", "model-sources.json": "pinned-provenance"}
    expected_paths = {"whisper-cli", MODEL_NAME, f"source/whisper.cpp-{COMMIT}.tar.gz",
                      "licenses/whisper.cpp-MIT.txt", "licenses/openai-whisper-MIT.txt", "model-sources.json",
                      "licenses/GCC-runtime-copyright.txt", "licenses/GPL-3.0.txt",
                      "licenses/GCC-Runtime-Library-Exception-3.1.txt"}
    actual_paths = {item["path"] for item in manifest["files"]}
    if len(actual_paths) != len(manifest["files"]) or actual_paths != expected_paths:
        raise ValueError("Required pack files are missing, duplicated or unexpected")
    table = {item["path"]: item for item in manifest["files"]}
    if any(table.get(path, {}).get("role") != role for path, role in required_roles.items()):
        raise ValueError("Required model, runtime or redistribution notice is missing from the checksum table")
    verified = []
    for item in manifest["files"]:
        relative = PurePosixPath(item["path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Invalid pack path")
        path = pack / relative
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Required regular file missing: {relative}")
        actual_hash = digest(path)
        actual_size = path.stat().st_size
        if actual_hash != item["sha256"] or actual_size != item["size_bytes"]:
            raise ValueError(f"Integrity check failed for {relative}")
        if relative.as_posix() == MODEL_NAME and (actual_hash != MODEL_SHA256 or actual_size != MODEL_SIZE):
            raise ValueError("Model bytes differ from the independently pinned checksum")
        if relative.as_posix().startswith("source/") and actual_hash != SOURCE_SHA256:
            raise ValueError("Runtime source archive differs from the independently pinned checksum")
        verified.append({"path": str(relative), "size_bytes": actual_size, "sha256": actual_hash})
    binary = pack / "whisper-cli"
    if not os.access(binary, os.X_OK):
        raise ValueError("Runtime is not executable")
    if manifest["platform"]["architecture"] != platform.machine() or manifest["platform"]["system"] != platform.system():
        raise ValueError("Pack runtime architecture does not match this host")
    help_result = subprocess.run([str(binary), "--help"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=20)
    if help_result.returncode != 0 or "--output-json-full" not in help_result.stdout:
        raise ValueError(f"Runtime smoke check failed: exit {help_result.returncode}")
    result = {"schema_version": 1, "pack_id": PACK_ID, "verified_at_utc": datetime.now(timezone.utc).isoformat(),
              "platform": {"system": platform.system(), "architecture": platform.machine(), "libc": platform.libc_ver()},
              "network_calls": 0, "file_integrity": "passed", "runtime_help": "passed", "files": verified,
              "inference_smoke": "not-requested"}
    if smoke_wav is not None:
        smoke_wav = smoke_wav.resolve()
        if not smoke_wav.is_file():
            raise ValueError("Smoke-test WAV does not exist")
        import tempfile
        with tempfile.TemporaryDirectory(prefix="mte-model-smoke-") as temporary:
            base = Path(temporary) / "result"
            command = [str(binary), "-m", str(pack / MODEL_NAME), "-f", str(smoke_wav), "-l", "en",
                       "-t", "2", "-ojf", "-ml", "1", "-sow", "-of", str(base)]
            completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=900)
            output = base.with_suffix(".json")
            if completed.returncode or not output.is_file():
                raise ValueError(f"Inference smoke failed: exit {completed.returncode}; {completed.stdout[-1500:]}")
            transcript = json.loads(output.read_text())
            segments = transcript.get("transcription", [])
            spoken = [segment for segment in segments if segment.get("text", "").strip()]
            if not spoken:
                raise ValueError("Inference smoke produced no recognized text")
            result["inference_smoke"] = "passed"
            result["inference_segments"] = len(spoken)
            result["smoke_wav_sha256"] = digest(smoke_wav)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack-dir", type=Path, default=ROOT / "model-pack")
    parser.add_argument("--smoke-wav", type=Path)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    try:
        result = verify(args.pack_dir.resolve(), args.smoke_wav)
        if args.receipt:
            atomic_json(args.receipt.resolve(), result)
        print(json.dumps({key: value for key, value in result.items() if key != "files"}, indent=2))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"Model pack verification failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
