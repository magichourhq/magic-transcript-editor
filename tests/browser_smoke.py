#!/usr/bin/env python3
"""Bounded real-browser import/playback smoke test. Never starts transcription.

Requires an existing agent-browser and Chromium installation. No downloads,
Node dependency install, remote service, or model job is performed.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from urllib.parse import urlparse, parse_qs
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--session", default="magic-transcript-editor-ui")
    parser.add_argument("--fixture", type=Path, default=ROOT / "tests/browser-smoke/fixture-8s.mp4")
    parser.add_argument("--project", help="Use an existing throwaway 5–10 second project instead of importing again.")
    parser.add_argument("--keep-session", action="store_true", help="Keep this task's browser for a subsequent visible interaction test.")
    parser.add_argument("--receipts", type=Path, default=ROOT / "receipts/ui")
    args = parser.parse_args()
    origin = args.url.rstrip("/")
    target = urlparse(origin)
    if target.scheme != "http" or target.hostname not in ("127.0.0.1", "localhost") or target.path not in ("", "/"):
        parser.error("Use the running loopback editor URL.")
    binary = shutil.which("agent-browser")
    chromium = shutil.which("chromium") or shutil.which("chromium-browser")
    if not binary or not chromium:
        parser.error("An existing agent-browser and Chromium are required. This test will not install them.")
    args.receipts.mkdir(parents=True, exist_ok=True)
    profile = ROOT / "tests/browser-smoke/chrome-profile"
    commands = []
    receipt = {"started_at_utc": datetime.now(timezone.utc).isoformat(), "url": origin,
               "session": args.session, "checks": {}, "commands": commands,
               "transcription_started": False,
               "code_sha256": {name: digest(ROOT / "magic_transcript_editor/static" / name)
                               for name in ("app.js", "index.html", "styles.css", "mark.svg")}}

    def run(*command, launch=False):
        cmd = [binary, "--session", args.session, "--json"]
        if launch:
            cmd += ["--profile", str(profile), "--executable-path", chromium]
        result = subprocess.run(cmd + list(command), capture_output=True, text=True, timeout=45, check=False)
        entry = {"command": list(command), "exit_code": result.returncode}
        commands.append(entry)
        if result.returncode:
            entry["error"] = (result.stderr or result.stdout)[-4000:]
            raise RuntimeError(entry["error"])
        try:
            payload = json.loads(result.stdout)
        except ValueError:
            entry["error"] = result.stdout[-4000:]
            raise RuntimeError("agent-browser did not return JSON")
        if not payload.get("success"):
            entry["error"] = payload.get("error")
            raise RuntimeError(str(entry["error"]))
        return payload.get("data", {})

    def evaluate(expression):
        return run("eval", expression).get("result")

    try:
        with urlopen(origin + "/api/bootstrap", timeout=10) as response:
            bootstrap = json.load(response)
        receipt["runtime_ready"] = bootstrap.get("runtime", {}).get("ready")
        run("open", origin + "/", launch=True)
        run("wait", "--fn", '!document.getElementById("empty-state").hidden')
        run("set", "viewport", "1440", "1000")
        run("screenshot", str(args.receipts / "empty-desktop.png"))
        receipt["checks"]["empty_state"] = True

        if args.project:
            run("open", origin + "/?project=" + args.project)
        else:
            fixture = args.fixture.resolve()
            if not fixture.is_file():
                raise RuntimeError("First create the documented local 5–10 second real fixture extract.")
            receipt["fixture"] = {"path": str(fixture), "bytes": fixture.stat().st_size, "sha256": digest(fixture)}
            run("snapshot", "-i")
            run("click", "#import-media")
            run("upload", "#media-input", str(fixture))
            receipt["checks"]["normal_file_input_import"] = True

        run("wait", "--fn", '!document.getElementById("editor").hidden && document.getElementById("player").readyState >= 2')
        media = evaluate('({url:location.href,title:document.title,duration:document.getElementById("player").duration,videoWidth:document.getElementById("player").videoWidth})')
        if not 5 <= media["duration"] <= 10:
            raise RuntimeError("This bounded smoke test only plays a 5–10 second fixture project.")
        receipt["project_id"] = parse_qs(urlparse(media["url"]).query)["project"][0]
        receipt["media"] = media
        receipt["checks"]["media_decodes"] = True
        run("screenshot", str(args.receipts / "imported-desktop.png"))
        run("click", "#play-pause")
        run("wait", "--fn", 'document.getElementById("player").currentTime > 1')
        playback = evaluate('({paused:document.getElementById("player").paused,currentTime:document.getElementById("player").currentTime,sourceLabel:document.getElementById("source-position").textContent})')
        if playback["paused"] or playback["currentTime"] <= 1:
            raise RuntimeError("Visible Play control did not advance source playback.")
        receipt["playback"] = playback
        receipt["checks"]["visible_play_control"] = True
        run("click", "#play-pause")
        for width, height, name in ((1440, 1000, "desktop"), (390, 844, "mobile")):
            run("set", "viewport", str(width), str(height))
            layout = evaluate('({width:innerWidth,scrollWidth:document.documentElement.scrollWidth})')
            if layout["scrollWidth"] > layout["width"]:
                raise RuntimeError(f"Horizontal overflow at {name} viewport")
            receipt["checks"][f"{name}_no_horizontal_overflow"] = True
            run("screenshot", "--full", str(args.receipts / f"imported-{name}.png"))
        receipt["page_errors"] = run("errors")
        if receipt["page_errors"].get("errors"):
            raise RuntimeError("The browser reported JavaScript page errors.")
        receipt["checks"]["no_javascript_page_errors"] = True
        receipt["passed"] = True
    except Exception as error:
        receipt["passed"] = False
        receipt["error"] = str(error)
        raise
    finally:
        receipt["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        if not args.keep_session:
            try:
                run("close")
                receipt["browser_closed"] = True
            except Exception as error:
                receipt["browser_closed"] = False
                receipt["close_error"] = str(error)
        else:
            receipt["browser_held_for"] = "Subsequent transcript word-seek UI verification in the same task-owned session"
        output = args.receipts / "browser-smoke.json"
        output.write_text(json.dumps(receipt, indent=2) + "\n")
        print(output)


if __name__ == "__main__":
    main()
