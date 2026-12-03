#!/usr/bin/env python3
"""Build a pinned, CPU-only whisper.cpp pack. Network is used only by this tool."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
COMMIT = "96ec4d9823e9d0211944172da35f9f29134af990"
TAG = "v1.9.6"
SOURCE_NAME = f"whisper.cpp-{COMMIT}.tar.gz"
SOURCE_URL = f"https://codeload.github.com/ggml-org/whisper.cpp/tar.gz/{COMMIT}"
SOURCE_SHA256 = "4d46e659151f31535b3947e322a58b0c604d3cbe93dfb284294e989a19d25ad7"
SOURCE_SIZE = 10070481
MODEL_NAME = "ggml-small.en-q5_1.bin"
MODEL_REVISION = "5359861c739e955e79d9a303bcbc70fb988958b1"
MODEL_URL = f"https://huggingface.co/ggerganov/whisper.cpp/resolve/{MODEL_REVISION}/{MODEL_NAME}"
MODEL_SHA256 = "bfdff4894dcb76bbf647d56263ea2a96645423f1669176f4844a1bf8e478ad30"
MODEL_SIZE = 190098681
PACK_ID = "magic-transcript-editor-en-small-q5_1-v1"


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".part")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def fetch_checked(url: str, destination: Path, sha256: str, size: int) -> None:
    if destination.is_file() and destination.stat().st_size == size and digest(destination) == sha256:
        print(f"Reusing verified {destination.name}", flush=True)
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": "Magic-Transcript-Editor-pack-builder/1"})
    print(f"Downloading pinned {destination.name}", flush=True)
    with urllib.request.urlopen(request, timeout=90) as source, temporary.open("wb") as target:
        shutil.copyfileobj(source, target, 1024 * 1024)
        target.flush()
        os.fsync(target.fileno())
    actual_size = temporary.stat().st_size
    actual_hash = digest(temporary)
    if actual_size != size or actual_hash != sha256:
        raise RuntimeError(
            f"Refusing {destination.name}: expected {size} bytes / {sha256}, "
            f"received {actual_size} bytes / {actual_hash}. Partial file retained for diagnosis."
        )
    os.replace(temporary, destination)


def extract_source(archive: Path, build_root: Path) -> Path:
    source = build_root / f"whisper.cpp-{COMMIT}"
    receipt = source / ".magic-transcript-source.json"
    if source.exists():
        if not receipt.is_file() or json.loads(receipt.read_text()) != {"commit": COMMIT, "archive_sha256": SOURCE_SHA256}:
            raise RuntimeError(f"Refusing to reuse an unowned source directory: {source}")
        return source
    build_root.mkdir(parents=True, exist_ok=True)
    # Publish the extracted source atomically so interruption cannot leave an
    # apparently reusable, half-extracted source tree at the canonical path.
    with tempfile.TemporaryDirectory(prefix="extract-", dir=build_root) as staging:
        staging_path = Path(staging)
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar.getmembers():
                name = PurePosixPath(member.name)
                if name.is_absolute() or ".." in name.parts or not (member.isfile() or member.isdir()):
                    raise RuntimeError(f"Unexpected archive entry: {member.name}")
                if not name.parts or name.parts[0] != source.name:
                    raise RuntimeError(f"Unexpected archive root: {member.name}")
            tar.extractall(staging_path, filter="data")
        extracted = staging_path / source.name
        atomic_json(extracted / receipt.name, {"commit": COMMIT, "archive_sha256": SOURCE_SHA256})
        os.replace(extracted, source)
    return source


def command_output(command: list[str]) -> str:
    return subprocess.run(command, check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True).stdout.strip()


def retain_gcc_runtime_notices(pack: Path) -> dict:
    """Retain the exact system notices for the statically linked GCC libraries.

    This Linux builder uses GCC runtime archives from Ubuntu/Debian packages.
    Refuse an unknown notice layout rather than label the whole binary MIT.
    """
    libraries = []
    notices = []
    for name in ("libstdc++.a", "libgcc.a", "libgcc_eh.a"):
        archive = Path(command_output(["g++", "-print-file-name=" + name]))
        if not archive.is_file():
            raise RuntimeError(f"Cannot locate the statically linked runtime archive {name}")
        owner_line = command_output(["dpkg-query", "-S", str(archive)]).splitlines()[0]
        package = owner_line.rsplit(": ", 1)[0]
        package_name = package.split(":", 1)[0]
        copyright_path = Path("/usr/share/doc") / package_name / "copyright"
        copyright_bytes = copyright_path.read_bytes()
        notices.append(copyright_bytes)
        libraries.append({"archive": str(archive), "archive_sha256": digest(archive), "package": package,
                          "package_version": command_output(["dpkg-query", "-W", "-f=${Version}", package]),
                          "copyright_path": str(copyright_path.resolve()),
                          "copyright_sha256": hashlib.sha256(copyright_bytes).hexdigest()})
    if any(notice != notices[0] for notice in notices[1:]):
        raise RuntimeError("GCC runtime packages have different notice files. Review their exact notices before packaging.")
    copyright_bytes = notices[0]
    start_marker = b"GCC RUNTIME LIBRARY EXCEPTION\n"
    end_marker = b"\n\nlibquadmath/"
    start = copyright_bytes.find(start_marker)
    end = copyright_bytes.find(end_marker, start)
    if start < 0 or end < 0:
        raise RuntimeError("GCC runtime exception text was not found in the system package notice")
    exception = copyright_bytes[start:end].rstrip() + b"\n"
    if b"Version 3.1, 31 March 2009" not in exception:
        raise RuntimeError("Unexpected GCC Runtime Library Exception version")
    destination = pack / "licenses"
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "GCC-runtime-copyright.txt").write_bytes(copyright_bytes)
    (destination / "GCC-Runtime-Library-Exception-3.1.txt").write_bytes(exception)
    shutil.copy2("/usr/share/common-licenses/GPL-3", destination / "GPL-3.0.txt")
    return {"license": "GPL-3.0-or-later WITH GCC-exception-3.1", "libraries": libraries,
            "exception_source": "Exact exception text extracted from the retained system package copyright file",
            "official_reference": "https://gcc.gnu.org/onlinedocs/libstdc++/manual/license.html"}


def entry(pack: Path, relative: str, role: str, license_name: str) -> dict:
    path = pack / relative
    return {"path": relative, "role": role, "size_bytes": path.stat().st_size, "sha256": digest(path), "license": license_name}


def build(pack: Path, build_root: Path, keep_build: bool = False) -> dict:
    if not shutil.which("cmake") or not shutil.which("g++"):
        raise RuntimeError("Install CMake and a C++17 compiler before building. The offline application does not install them.")
    pack.mkdir(parents=True, exist_ok=True)
    archive = pack / "source" / SOURCE_NAME
    fetch_checked(SOURCE_URL, archive, SOURCE_SHA256, SOURCE_SIZE)
    fetch_checked(MODEL_URL, pack / MODEL_NAME, MODEL_SHA256, MODEL_SIZE)
    source = extract_source(archive, build_root)
    output = source / "build"
    # Disable host-specific instructions and optional GPU/network/framework dependencies.
    # Static project/C++ libraries still use the host glibc system ABI.
    configure = [
        "cmake", "-S", str(source), "-B", str(output),
        "-DCMAKE_BUILD_TYPE=Release", "-DBUILD_SHARED_LIBS=OFF",
        "-DGGML_NATIVE=OFF", "-DGGML_OPENMP=OFF", "-DGGML_BLAS=OFF",
        "-DGGML_CUDA=OFF", "-DGGML_VULKAN=OFF", "-DWHISPER_COREML=OFF",
        "-DWHISPER_OPENVINO=OFF", "-DWHISPER_FFMPEG=OFF",
        "-DWHISPER_BUILD_TESTS=OFF", "-DWHISPER_BUILD_SERVER=OFF",
        "-DCMAKE_EXE_LINKER_FLAGS=-static-libstdc++ -static-libgcc",
    ]
    compile_command = ["cmake", "--build", str(output), "--config", "Release", "--target", "whisper-cli", "-j2"]
    subprocess.run(configure, check=True)
    subprocess.run(compile_command, check=True)
    binary = output / "bin" / "whisper-cli"
    if not binary.is_file():
        raise RuntimeError(f"Build did not produce {binary}")
    temporary_binary = pack / "whisper-cli.part"
    shutil.copy2(binary, temporary_binary)
    temporary_binary.chmod(0o755)
    os.replace(temporary_binary, pack / "whisper-cli")
    notice_dir = pack / "licenses"
    notice_dir.mkdir(exist_ok=True)
    shutil.copy2(source / "LICENSE", notice_dir / "whisper.cpp-MIT.txt")
    # These audited license snapshots are shipped with the application source.
    shutil.copy2(ROOT / "licenses" / "openai-whisper-MIT.txt", notice_dir / "openai-whisper-MIT.txt")
    shutil.copy2(ROOT / "licenses" / "model-sources.json", pack / "model-sources.json")
    gcc_runtime = retain_gcc_runtime_notices(pack)
    version = command_output(["cmake", "--version"]).splitlines()[0]
    compiler = command_output(["g++", "--version"]).splitlines()[0]
    dependencies = command_output(["ldd", str(pack / "whisper-cli")]) if shutil.which("ldd") else "ldd unavailable"
    files = [
        entry(pack, "whisper-cli", "runtime", "MIT AND (GPL-3.0-or-later WITH GCC-exception-3.1)"),
        entry(pack, MODEL_NAME, "model", "MIT"),
        entry(pack, f"source/{SOURCE_NAME}", "runtime-corresponding-source", "MIT"),
        entry(pack, "licenses/whisper.cpp-MIT.txt", "license-notice", "MIT"),
        entry(pack, "licenses/openai-whisper-MIT.txt", "license-notice", "MIT"),
        entry(pack, "licenses/GCC-runtime-copyright.txt", "license-notice", "GPL-3.0-or-later WITH GCC-exception-3.1"),
        entry(pack, "licenses/GCC-Runtime-Library-Exception-3.1.txt", "license-notice", "GCC-exception-3.1"),
        entry(pack, "licenses/GPL-3.0.txt", "license-notice", "GPL-3.0-or-later"),
        entry(pack, "model-sources.json", "pinned-provenance", "MIT"),
    ]
    manifest = {
        "schema_version": 1, "pack_id": PACK_ID,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "platform": {"system": platform.system(), "release": platform.release(), "architecture": platform.machine(), "libc": platform.libc_ver()},
        "runtime": {"path": "whisper-cli", "version": TAG, "commit": COMMIT, "cpu_only": True, "host_native_instructions": False,
                    "source_url": SOURCE_URL, "source_archive_sha256": SOURCE_SHA256,
                    "cmake": version, "compiler": compiler, "configure_command": configure, "build_command": compile_command,
                    "system_shared_library_dependencies": dependencies, "statically_linked_gcc_runtime": gcc_runtime},
        "model": {"path": MODEL_NAME, "name": "Whisper small.en Q5_1", "language": "en", "revision": MODEL_REVISION, "url": MODEL_URL,
                  "size_bytes": MODEL_SIZE, "sha256": MODEL_SHA256, "license": "MIT"},
        "files": files,
        "network_policy": "Application inference must use these local paths. No automatic download or remote fallback.",
        "limits": ["English model", "No automatic speaker identity model", "No proprietary cleanup model", "Tested-platform scope requires a separate test receipt"],
    }
    atomic_json(pack / "manifest.json", manifest)
    print(f"Built {pack / 'manifest.json'}", flush=True)
    if not keep_build:
        # Only remove this builder's source/build tree after all subprocesses exited.
        expected = json.loads((source / ".magic-transcript-source.json").read_text())
        if expected == {"commit": COMMIT, "archive_sha256": SOURCE_SHA256}:
            shutil.rmtree(source)
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack-dir", type=Path, default=ROOT / "model-pack")
    parser.add_argument("--build-dir", type=Path, default=ROOT / ".build" / "model-pack")
    parser.add_argument("--keep-build", action="store_true", help="Keep the owned reproducible source/build tree for diagnosis.")
    args = parser.parse_args()
    try:
        build(args.pack_dir.resolve(), args.build_dir.resolve(), args.keep_build)
    except (OSError, RuntimeError, subprocess.CalledProcessError, tarfile.TarError) as error:
        print(f"Model pack build failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
