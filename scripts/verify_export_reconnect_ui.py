#!/usr/bin/env python3
"""Reconnect to a completed local export and download its WAV via visible UI.

No render or project mutation is submitted. All browser calls retain the same
isolated launch configuration; the downloaded bytes must match the manifest.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--project", required=True)
    parser.add_argument("--revision", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--session", default="mte36w")
    args = parser.parse_args()
    origin = args.url.rstrip("/")
    url = urlparse(origin)
    if url.scheme != "http" or url.hostname not in ("127.0.0.1", "localhost") or url.path not in ("", "/"):
        parser.error("Use the existing loopback editor")
    if not args.project.isalnum() or not args.session.isalnum() or len(args.session) > 10:
        parser.error("Use alphanumeric project/session IDs and a session at most10 characters")
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    config = out / "browser-config.json"
    config.write_text('{"plugins":[],"headed":false}\n')
    prefix = ["agent-browser", "--session", args.session, "--namespace", args.session, "--json",
              "--config", str(config), "--profile", str(out / "browser-profile"),
              "--executable-path", shutil.which("chromium") or "chromium"]
    receipt = {"started_at_utc": datetime.now(timezone.utc).isoformat(),
               "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
               "scope": "Native reconnect and visible WAV download; no edit or repeated render.", "commands": []}
    opened = False

    def run(*command):
        result = subprocess.run(prefix + list(command), capture_output=True, text=True, timeout=45)
        receipt["commands"].append({"command": list(command), "exit_code": result.returncode})
        data = json.loads(result.stdout)
        if result.returncode or not data.get("success"):
            raise RuntimeError(str(data.get("error") or result.stderr))
        return data.get("data", {})

    try:
        filename = f"cut-r{args.revision}.wav"
        directory = ROOT / "data/projects" / args.project / "exports"
        manifest = json.loads((directory / f"cut-r{args.revision}-export.json").read_text())
        expected = next(f for f in manifest["files"] if f["name"] == filename)
        run("open", f"{origin}/?project={args.project}")
        opened = True
        run("set", "viewport", "1440", "1000")
        selector = f'#export-files a[href$="{filename}"]'
        run("wait", "--fn", f"document.querySelector({json.dumps(selector)}) !== null && document.getElementById('job-panel').hidden")
        downloaded = out / filename
        run("download", selector, str(downloaded))
        actual = hashlib.sha256(downloaded.read_bytes()).hexdigest()
        if actual != expected["sha256"] or downloaded.stat().st_size != expected["bytes"]:
            raise RuntimeError("Native downloaded WAV differs from the completed export manifest")
        receipt["download"] = {"path": str(downloaded), "bytes": downloaded.stat().st_size, "sha256": actual}
        run("screenshot", str(out / "export-ready.png"))
        receipt["passed"] = True
    except BaseException as error:
        receipt.update(passed=False, error=str(error))
        raise
    finally:
        if opened:
            try:
                run("close")
                receipt["browser_closed"] = True
            except Exception as error:
                receipt["close_error"] = str(error)
        receipt["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        with (out / "receipt.json").open("x") as stream:
            json.dump(receipt, stream, indent=2)
            stream.write("\n")
        print(json.dumps({k: v for k, v in receipt.items() if k != "commands"}, indent=2))


if __name__ == "__main__":
    main()
