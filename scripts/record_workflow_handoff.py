#!/usr/bin/env python3
"""Prepare or record one continuous, video-only local editor -> Shotcut demo.

Default: read-only plan. --preflight records only an original comparison card,
without contacting the editor. --record performs native edits on a newly
imported portable-project clone; it never edits the protected original project.
There is no concatenation, synthetic product UI, proprietary output, or audio
track. Every completed recording still requires explicit visual review.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import selectors
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen
import uuid
import xml.etree.ElementTree as ET
import zipfile


ROOT = Path(__file__).resolve().parents[1]
PROTECTED = "bef20b29eb544d18"
SOURCE_SHA = "e0f2f50065a8cbd9dfd3560bfb9f28443a030f1b249e2a3897c8edaf24f4565f"
PORTABLE_SHA = "13be7f7d2a372c822b1c760e9e17fb9728cb623eaf7ce5645a2ecd39a6c3f144"
EXPECTED_RANGES = [(4.84, 11.48), (11.52, 121.68), (600.0, 689.2), (1199.4, 1294.0)]
MARKER = "MAGIC_TRANSCRIPT_EDITOR_RECORDING_RUN_ID"
TOOLS = ("Xvfb", "chromium", "agent-browser", "ffmpeg", "ffprobe", "xdotool", "import", "shotcut")


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def write(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False)
        stream.write("\n")


def get_json(url):
    with urlopen(url, timeout=20) as response:
        return json.load(response)


def proc_info(pid):
    """Linux process identity; a PID alone is never enough for cleanup."""
    try:
        path = Path("/proc") / str(pid)
        fields = (path / "stat").read_text().rsplit(")", 1)[1].split()
        environment = (path / "environ").read_bytes().split(b"\0")
        return {"pid": int(pid), "state": fields[0], "parent": int(fields[1]),
                "group": int(fields[2]), "start_ticks": int(fields[19]),
                "command": (path / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace"),
                "marker": next((v.split(b"=", 1)[1].decode() for v in environment if v.startswith((MARKER + "=").encode())), None)}
    except (OSError, ValueError, IndexError):
        return None


class OwnedProcesses:
    def __init__(self, run_id, receipt):
        self.run_id, self.receipt, self.known = run_id, receipt, {}
        self.private_groups = set()

    def scan(self):
        current = []
        for path in Path("/proc").iterdir():
            if path.name.isdecimal() and (item := proc_info(path.name)):
                current.append(item)
        found = {}
        for item in current:
                old = self.known.get(item["pid"])
                if item["marker"] == self.run_id or (old and old["start_ticks"] == item["start_ticks"]):
                    found[item["pid"]] = item
        # A snap wrapper may clear custom environment in a descendant. Adopt
        # only descendants of a currently verified owned parent, or members of
        # a private session group with a currently verified owned anchor. Never
        # infer ownership from a process name, display alone, or recycled PGID.
        changed = True
        while changed:
            changed = False
            anchored = {x["group"] for x in found.values()} & self.private_groups
            for item in current:
                if item["pid"] not in found and (item["parent"] in found or item["group"] in anchored):
                    found[item["pid"]] = item
                    changed = True
        self.known.update(found)
        return [x for x in found.values() if x["state"] != "Z"]

    def remember(self, process, role):
        deadline = time.monotonic() + 2
        item = None
        while time.monotonic() < deadline:
            item = proc_info(process.pid)
            if item and item["marker"] == self.run_id:
                break
            if item and item["marker"] is not None:
                raise RuntimeError("Refusing a different process marker for " + role)
            if process.poll() is not None:
                raise RuntimeError("Owned launch exited before process identity for " + role)
            time.sleep(.025)
        if item is None or item["marker"] != self.run_id:
            raise RuntimeError("Could not establish owned process identity for " + role)
        self.known[process.pid] = item
        if item["group"] != process.pid:
            raise RuntimeError("Expected a new private session group for " + role)
        self.private_groups.add(item["group"])
        self.receipt.setdefault("launched_processes", []).append({**item, "role": role})

    def send(self, item, sig):
        current = proc_info(item["pid"])
        if not current or current["start_ticks"] != item["start_ticks"] or current["state"] == "Z":
            return
        # pidfd binds the signal to the freshly verified process, including
        # descendants whose snap/CLI launcher has already exited.
        try:
            descriptor = os.pidfd_open(item["pid"])
            try:
                checked = proc_info(item["pid"])
                if checked and checked["start_ticks"] == item["start_ticks"]:
                    signal.pidfd_send_signal(descriptor, sig)
                    self.receipt.setdefault("signals", []).append({"pid": item["pid"], "start_ticks": item["start_ticks"], "signal": sig})
            finally:
                os.close(descriptor)
        except ProcessLookupError:
            pass

    def stop_except(self, excluded=()):
        for sig, wait_seconds in ((signal.SIGTERM, 4), (signal.SIGKILL, 3)):
            items = [x for x in self.scan() if x["pid"] not in excluded]
            for item in items:
                self.send(item, sig)
            deadline = time.monotonic() + wait_seconds
            while time.monotonic() < deadline:
                if not [x for x in self.scan() if x["pid"] not in excluded]:
                    return
                time.sleep(.1)
        raise RuntimeError("Owned recording processes did not stop")


def comparison_card(origin):
    # This is an original disclosure/measurement card, not a reconstruction of
    # either editor's UI. No speech or proprietary output is manufactured.
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Magic Transcript Editor — local workflow comparison card</title>
<style>body{{margin:0;background:#f7f5fc;color:#202332;font:24px system-ui,sans-serif}}
main{{max-width:1160px;margin:65px auto;padding:40px}}h1{{font-size:44px;margin:0 0 12px}}
h2{{font-size:25px;margin:0 0 12px}}.brand{{color:#7052d9;font-weight:650;margin-bottom:20px}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:24px;margin:32px 0}}
section{{background:white;border:1px solid #ded9eb;border-radius:16px;padding:26px}}
p{{line-height:1.45;margin:10px 0}}.limits{{font-size:19px;line-height:1.5}}
a{{display:inline-block;background:#7052d9;color:white;text-decoration:none;border-radius:9px;padding:14px 24px}}
footer{{font-size:15px;line-height:1.5;margin-top:28px;color:#53566b}}</style>
<main><div class="brand">Magic Transcript Editor by Magic Hour</div>
<h1>Actual local workflow. Explicit comparison limits.</h1>
<p>One continuous native screen capture • Video only, no audio track</p>
<div class="grid"><section><h2>Local output demonstrated</h2><p>300.60-second interview cut</p>
<p>Word seek/play · caption formatting/Undo · media cut/Undo · rendered join · native Shotcut MLT opening</p></section>
<section><h2>Descript comparison</h2><p><strong>Actual outputs and human hands-on comparison unavailable.</strong></p>
<p>No recognition, cleanup or workflow parity claim.</p></section></div>
<p class="limits">This uses a new copy of the native r36 project and its actual local-model transcript.
It does not rerun recognition or a clean offline installation. Controller timing is automated.
Text correction is reference-supported; speaker labels are bounded inferences, not confirmed voice identity.</p>
<a id="open-demo" href="{origin}/">Open the actual local editor</a>
<footer>Interview: Richard Stallman on Free Software: Freedom is Worth the Inconvenience, Singularity Weblog,
2016-04-01; Nikola Danaylov and Richard Stallman. CC BY 3.0. Original video: youtube.com/watch?v=NB8mCcLRxlg.
Excerpted, transcoded and transcript-cut; no endorsement. Full attribution accompanies the exported media.</footer>
</main></html>"""


def validate_inputs(args):
    if not args.portable.is_file() or not args.mlt.is_file():
        raise ValueError("The retained native r36 project and actual exported MLT must exist")
    portable_sha = digest(args.portable)
    if portable_sha != PORTABLE_SHA:
        raise ValueError("Portable input differs from the authoritative native r36 save")
    with zipfile.ZipFile(args.portable) as bundle:
        if bundle.getinfo("project.json").file_size > 20_000_000:
            raise ValueError("Unexpected project metadata size")
        project = json.loads(bundle.read("project.json"))
        checksums = json.loads(bundle.read("checksums.json"))
        for name, expected in checksums.items():
            with bundle.open(name) as source:
                if hashlib.file_digest(source, "sha256").hexdigest() != expected:
                    raise ValueError("Portable checksum mismatch: " + name)
    if project["id"] != PROTECTED or project["revision"] != 36 or project["media"]["sha256"] != SOURCE_SHA or len(project["words"]) != 4239:
        raise ValueError("Use the actual retained r36 native project, not a synthetic/modified replacement")
    manifest_path = args.mlt.with_name(args.mlt.stem + "-export.json")
    manifest = json.loads(manifest_path.read_text())
    entry = next(x for x in manifest["files"] if x["name"] == args.mlt.name)
    if manifest["revision"] != 36 or manifest["source_sha256"] != SOURCE_SHA or digest(args.mlt) != entry["sha256"]:
        raise ValueError("MLT must match the completed r36 export receipt")
    tree = ET.parse(args.mlt)
    resources = [n.text or "" for n in tree.findall(".//chain/property[@name='resource']")]
    if not resources or any(urlparse(x).scheme or not Path(x).is_absolute() or not Path(x).is_file() for x in resources):
        raise ValueError("Only resolved, absolute local source resources are allowed")
    if any(digest(x) != SOURCE_SHA for x in resources):
        raise ValueError("Native Shotcut source does not match the immutable interview")
    return project, {"portable": {"path": str(args.portable), "sha256": portable_sha, "checksums_verified": len(checksums)},
                     "mlt": {"path": str(args.mlt), "sha256": entry["sha256"], "resources": resources},
                     "export_receipt": {"path": str(manifest_path), "sha256": digest(manifest_path)},
                     "source_sha256": SOURCE_SHA}


def plan(args):
    missing = [name for name in TOOLS if not shutil.which(name)]
    if missing:
        raise ValueError("Use existing prerequisites; no automatic install: " + ", ".join(missing))
    _, inputs = validate_inputs(args)
    return {"mode": "read_only_plan", "created_at_utc": now(), "inputs": inputs,
            "display": "one dynamically allocated owned Xvfb,1440x1000", "capture": "one continuous ffmpeg x11grab process; H264,10fps,video-only; no pause/concatenation",
            "protected_project": PROTECTED, "mutation_scope": "new clone via actual native portable file input only; exact edits restored",
            "sequence": ["Original comparison disclosure card,6seconds", "Actual app: native portable file input creates a new clone", "Click actual retained word; visible Play/Pause",
                         "Caption case formatting; save; Undo", "Actual retained word-range Cut; Undo", "Render existing boundary join and use visible native Play control",
                         "Save restored clone via native download", "Same display: open original r36MLT in native Shotcut; Play/Pause"],
            "final_gate": "Explicit --record only, after parent coordinates backend stability and phase4 timing. Never run final demo from --plan or --preflight.",
            "limitations": ["Descript outputs/human hands-on comparison unavailable", "No audio track or listening claim", "No new recognition or offline installation in this recording", "Final visual review required"],
            "script_sha256": digest(__file__)}


def execute(args, preflight=False):
    if args.output.exists():
        raise ValueError("Evidence output must be new; existing captures are never overwritten")
    for tool in TOOLS:
        if not shutil.which(tool):
            raise ValueError("Missing preinstalled tool: " + tool)
    original, inputs = (None, {}) if preflight else validate_inputs(args)
    server_at_start = None if preflight else json.loads((ROOT / "data/server.json").read_text())
    if server_at_start and server_at_start["url"].rstrip("/") != args.url:
        raise ValueError("Recording URL must match the coordinated local data/server.json origin")
    args.output.mkdir(parents=True)
    shutil.copyfile(__file__, args.output / "as-run-recorder.py")
    state = args.output / "state"
    state.mkdir()
    runtime = state / "runtime"
    runtime.mkdir(mode=0o700)
    run_id = uuid.uuid4().hex
    # Unix socket paths have a 103-byte limit. XDG state under a descriptive
    # evidence directory is deliberately longer; keep only daemon sockets in
    # a new, short, private directory outside Chromium's profile.
    socket_dir = Path(tempfile.mkdtemp(prefix="mte-hf-", dir="/tmp"))
    receipt = {"started_at_utc": now(), "mode": "card_only_plumbing_preflight" if preflight else "continuous_native_demonstration",
               "run_id": run_id, "script_sha256": digest(__file__), "inputs": inputs, "commands": [], "checks": {},
               "limits": ["One video-only native screen capture; no audio listening", "No measured Descript outputs or human hands-on comparison", "Visual review pending"],
               "status": "running", "project_mutations": []}
    if not preflight:
        receipt["ui_source_sha256"] = {name: digest(ROOT / "magic_transcript_editor/static" / name) for name in ("app.js", "index.html", "styles.css")}
        receipt["coordinated_server_at_start"] = server_at_start
    registry = OwnedProcesses(run_id, receipt)
    env = {k:v for k,v in os.environ.items() if not k.startswith("AGENT_BROWSER_") and k not in {"WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "QT_QUICK_BACKEND", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"}}
    env.update({MARKER: run_id, "XDG_CONFIG_HOME": str(state / "config"), "XDG_CACHE_HOME": str(state / "cache"),
                "XDG_DATA_HOME": str(state / "data"), "XDG_RUNTIME_DIR": str(runtime), "QT_QPA_PLATFORM": "xcb",
                "QSG_RHI_BACKEND": "opengl", "QT_OPENGL": "software", "LIBGL_ALWAYS_SOFTWARE": "1",
                "SDL_AUDIODRIVER": "dummy", "LP_NUM_THREADS": "2", "OMP_NUM_THREADS": "2",
                "AGENT_BROWSER_PLUGINS": "[]", "AGENT_BROWSER_NO_XVFB": "1", "AGENT_BROWSER_SOCKET_DIR": str(socket_dir)})
    config = state / "agent-browser.json"
    config.write_text('{"plugins":[],"headed":true}\n')
    session = "hf-" + run_id[:8]
    receipt.update(session=session, namespace=session, disposable_socket_dir=str(socket_dir))
    card = comparison_card(args.url)
    (args.output / "comparison-card.html").write_text(card)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/":
                self.send_error(404)
                return
            body = card.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    card_server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=card_server.serve_forever, daemon=True).start()
    card_url = f"http://127.0.0.1:{card_server.server_port}/"
    browser_process = xvfb = recording = shotcut = None
    attached = False
    cdp_port = None
    clone_id = None
    baseline = None
    protected_file = ROOT / "data/projects" / PROTECTED / "project.json"
    protected_hash = None if preflight else digest(protected_file)
    capture_started = None

    def command(argv, timeout=40):
        started = time.monotonic()
        result = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=timeout)
        item = {"at_utc": now(), "command": argv, "seconds": time.monotonic() - started, "exit_code": result.returncode}
        receipt["commands"].append(item)
        if result.returncode:
            item["error"] = (result.stderr or result.stdout)[-2500:]
            raise RuntimeError(item["error"])
        return result.stdout.strip()

    def browser(*argv):
        payload = json.loads(command([shutil.which("agent-browser"), "--namespace", session, "--session", session,
                                      "--config", str(config), "--cdp", str(cdp_port), "--pin-tab", "--restore-save", "never", "--json", *argv]))
        if not payload.get("success"):
            raise RuntimeError(str(payload.get("error")))
        if argv and argv[0] == "eval":
            receipt["commands"][-1]["result"] = payload.get("data", {}).get("result")
        return payload.get("data", {})

    def evaluate(expression):
        return browser("eval", expression).get("result")

    def wait(expression):
        browser("wait", "--fn", expression)

    def capture(label):
        hold(.2)
        name = args.output / (label + ".png")
        command(["import", "-display", env["DISPLAY"], "-window", "root", str(name)])
        receipt.setdefault("captures", []).append({"label": label, "path": str(name), "controller_seconds": None if capture_started is None else time.monotonic() - capture_started})

    def hold(seconds=2):
        # Deliberate short display time; never interpreted as human operator time.
        time.sleep(seconds)

    def view():
        return get_json(args.url + "/api/projects/" + clone_id)

    def raw():
        return json.loads((ROOT / "data/projects" / clone_id / "project.json").read_text())

    def saved_action(selector):
        before = view()["revision"]
        browser("click", selector)
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            current = view()
            if current["revision"] == before + 1:
                duration_label = f"{int(current['duration'])//60}:{int(current['duration'])%60:02d}"
                wait("!document.getElementById('save-status').classList.contains('saving') && document.querySelectorAll('#cut-list .cut-card').length===" + str(len(current["cuts"])) + " && document.getElementById('edit-duration').textContent===" + json.dumps(duration_label))
                receipt["project_mutations"].append({"clone_id": clone_id, "control": selector, "revision": current["revision"]})
                return current
            hold(.1)
        raise RuntimeError("Native action did not save one revision")

    def selected(first, last):
        browser("click", f'[data-word-id="{first}"]')
        if last > first:
            browser("focus", f'[data-word-id="{last-1}"]')
            browser("press", "Shift+ArrowRight")
        actual = evaluate("[...document.querySelectorAll('.word.selected')].map(n=>Number(n.dataset.wordId))")
        if actual != list(range(first, last + 1)):
            raise RuntimeError("Actual native selection differs from expected source anchors")

    def finalize_recording():
        nonlocal recording
        if recording is None:
            return
        if recording.poll() is None:
            item = proc_info(recording.pid)
            if item and item["marker"] == run_id:
                registry.send(item, signal.SIGINT)
        recording.wait(timeout=15)
        receipt["recording_exit_code"] = recording.returncode
        recording = None

    try:
        with ExitStack() as stack:
            xlog = stack.enter_context((args.output / "xvfb.log").open("w"))
            xvfb = subprocess.Popen(["Xvfb", "-displayfd", "1", "-screen", "0", "1440x1000x24", "-nolisten", "tcp"],
                                    env=env, stdout=subprocess.PIPE, stderr=xlog, text=True, start_new_session=True)
            registry.remember(xvfb, "Xvfb")
            selector = selectors.DefaultSelector()
            selector.register(xvfb.stdout, selectors.EVENT_READ)
            if not selector.select(10):
                raise RuntimeError("Owned Xvfb did not become ready")
            number = xvfb.stdout.readline().strip()
            selector.close()
            if not number.isdecimal():
                raise RuntimeError("Invalid owned Xvfb display")
            env["DISPLAY"] = ":" + number
            receipt["display"] = env["DISPLAY"]
            profile = state / "browser-profile"
            clog = stack.enter_context((args.output / "chromium.log").open("w"))
            chrome_argv = [shutil.which("chromium"), "--user-data-dir=" + str(profile), "--remote-debugging-port=0",
                           "--remote-debugging-address=127.0.0.1", "--ozone-platform=x11", "--no-first-run", "--no-default-browser-check",
                           "--disable-background-networking", "--disable-sync", "--disable-default-apps", "--metrics-recording-only",
                           "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost", "--password-store=basic",
                           "--window-size=1440,1000", "--window-position=0,0", card_url]
            browser_process = subprocess.Popen(chrome_argv, env=env, stdin=subprocess.DEVNULL, stdout=clog, stderr=subprocess.STDOUT, start_new_session=True)
            registry.remember(browser_process, "headed Chromium launcher")
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                if (profile / "DevToolsActivePort").is_file():
                    cdp_port = int((profile / "DevToolsActivePort").read_text().splitlines()[0])
                    break
                hold(.1)
            if cdp_port is None:
                raise RuntimeError("Owned headed Chromium CDP endpoint did not appear")
            receipt["cdp_endpoint"] = {"host": "127.0.0.1", "port": cdp_port, "browser": get_json(f"http://127.0.0.1:{cdp_port}/json/version")["Browser"]}
            browser("open", card_url)
            attached = True
            wait("document.getElementById('open-demo') && document.title.includes('comparison card')")
            window = command(["xdotool", "search", "--onlyvisible", "--class", "chromium"]).splitlines()[-1]
            command(["xdotool", "windowsize", window, "1440", "1000"])
            command(["xdotool", "windowmove", window, "0", "0"])
            command(["xdotool", "windowraise", window])
            command(["xdotool", "windowfocus", window])
            receipt["browser_window"] = {"id": window, "title": command(["xdotool", "getwindowname", window])}
            video = args.output / "continuous-native-video-only.mp4"
            rlog = stack.enter_context((args.output / "ffmpeg-recording.log").open("w"))
            ffmpeg_argv = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "warning", "-n", "-f", "x11grab", "-framerate", "10",
                           "-video_size", "1440x1000", "-i", env["DISPLAY"], "-t", str(7 if preflight else args.max_seconds),
                           "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-threads", "2", "-pix_fmt", "yuv420p", str(video)]
            recording = subprocess.Popen(ffmpeg_argv, env=env, stdin=subprocess.DEVNULL, stdout=rlog, stderr=subprocess.STDOUT, start_new_session=True)
            registry.remember(recording, "single continuous FFmpeg recorder")
            receipt["capture_command"] = ffmpeg_argv
            capture_started = time.monotonic()
            hold(1)
            capture("01-comparison-card")
            if preflight:
                hold(6)
                finalize_recording()
                receipt["checks"]["headed_card_and_single_display_capture"] = True
            else:
                existing = {x["id"] for x in get_json(args.url + "/api/bootstrap")["projects"]}
                hold(5)
                browser("click", "#open-demo")
                wait("document.readyState==='complete' && document.getElementById('app-version')?.textContent.startsWith('v') && document.getElementById('project-list')?.children.length>0 && !document.getElementById('import-media').disabled")
                browser("click", "#open-project")
                wait("document.getElementById('edit-dialog').open && document.querySelector('#dialog-fields > button')?.textContent==='Open a .mhte file'")
                browser("click", "#dialog-fields > button")
                browser("upload", "#project-input", str(args.portable))
                wait("!document.getElementById('editor').hidden && !document.getElementById('player').seeking && document.getElementById('player').readyState>=2")
                clone_id = parse_qs(urlparse(evaluate("location.href")).query)["project"][0]
                if clone_id == PROTECTED or clone_id in existing:
                    raise RuntimeError("Refusing to edit a pre-existing/protected project")
                # The browser file-input upload can leave its native GTK picker
                # visible. Escape is scoped to this run's private Xvfb display.
                command(["xdotool", "key", "Escape"])
                receipt["clone_project_id"] = clone_id
                baseline, baseline_raw = view(), raw()
                if baseline_raw["edits"] != original["edits"] or baseline_raw["words"] != original["words"] or baseline_raw["media"]["sha256"] != SOURCE_SHA:
                    raise RuntimeError("Native portable import did not preserve exact r36 input state")
                if [(r["source_start"], r["source_end"]) for r in baseline["ranges"]] != EXPECTED_RANGES:
                    raise RuntimeError("Native clone retained ranges changed")
                write(args.output / "clone-baseline-project.json", baseline_raw)
                receipt["checks"]["native_file_input_created_exact_new_clone"] = True
                capture("02-imported-clone")
                browser("click", '[data-word-id="29"]')
                wait("!document.getElementById('player').seeking")
                word = next(w for w in baseline["words"] if w["id"] == 29)
                position = evaluate("document.getElementById('player').currentTime")
                if abs(position - word["start"]) > .05:
                    raise RuntimeError("Visible word click did not seek to its actual timestamp")
                browser("click", "#play-pause")
                wait(f"document.getElementById('player').currentTime>{word['start']+.5}")
                hold(2)
                browser("click", "#play-pause")
                capture("03-word-seek-play")
                receipt["checks"]["actual_word_seek_and_visible_play"] = True
                browser("click", "#captions-tab")
                cue = baseline["caption_cues"][0]
                character = next(i for i,c in enumerate(cue["text"]) if c.isalpha())
                formatted = cue["text"][:character] + cue["text"][character].swapcase() + cue["text"][character+1:]
                browser("fill", ".caption-row:first-child textarea", formatted)
                hold(2)
                saved_action(".caption-row:first-child .save-caption")
                if raw()["edits"]["cuts"] != baseline_raw["edits"]["cuts"]:
                    raise RuntimeError("Caption formatting changed media cuts")
                capture("04-caption-format-only")
                hold(2)
                saved_action("#undo-edit")
                if raw()["edits"] != baseline_raw["edits"]:
                    raise RuntimeError("Caption Undo did not restore the original exact edit state")
                browser("click", "#transcript-tab")
                candidates = [w["id"] for w in baseline["words"] if not w["cut"] and w["end"]>30 and w["start"]<33]
                selected(candidates[0], candidates[-1])
                hold(2)
                cut = saved_action("#cut-selection")
                if cut["duration"] >= baseline["duration"]:
                    raise RuntimeError("Native Cut did not remove actual media")
                capture("05-real-word-cut")
                hold(2)
                saved_action("#undo-edit")
                if raw()["edits"] != baseline_raw["edits"]:
                    raise RuntimeError("Media-cut Undo did not restore exact original edits")
                receipt["checks"]["caption_format_and_cut_each_restore_exact_edits"] = True
                capture("06-cut-restored")
                join = next(c for c in view()["cuts"] if 10<c["start"]<12 and c["end"]<12)
                browser("click", f'[data-cut-id="{join["id"]}"] button:first-of-type')
                wait("!document.getElementById('join-preview').hidden && document.getElementById('join-player').readyState>=2")
                browser("scrollintoview", "#join-player")
                evaluate("(()=>{const v=document.getElementById('join-player');window.__demoJoinEvents=[];for(const type of ['play','playing','pause'])v.addEventListener(type,e=>window.__demoJoinEvents.push({type,trusted:e.isTrusted,time:v.currentTime,mainPaused:document.getElementById('player').paused}));})()")
                browser("focus", "#join-player")
                browser("press", "Space")
                wait("document.getElementById('join-player').currentTime>.5 && !document.getElementById('join-player').paused && document.getElementById('player').paused")
                hold(2)
                capture("07-rendered-join-playing")
                receipt["native_join_playback"] = evaluate("({time:document.getElementById('join-player').currentTime,paused:document.getElementById('join-player').paused,mainPaused:document.getElementById('player').paused,events:window.__demoJoinEvents})")
                browser("click", "#close-join-preview")
                receipt["checks"]["native_rendered_join_played"] = True
                saved_portable = args.output / "demo-clone-restored.mhte"
                browser("download", "#save-project", str(saved_portable))
                with zipfile.ZipFile(saved_portable) as bundle:
                    saved = json.loads(bundle.read("project.json"))
                    hashes = json.loads(bundle.read("checksums.json"))
                    for name, expected in hashes.items():
                        with bundle.open(name) as source:
                            if hashlib.file_digest(source, "sha256").hexdigest() != expected:
                                raise RuntimeError("Restored native download checksum mismatch")
                    if saved["id"] != clone_id or saved["edits"] != original["edits"] or saved["words"] != original["words"]:
                        raise RuntimeError("Native downloaded clone changed restored edits or words")
                receipt["restored_portable"] = {"path": str(saved_portable), "sha256": digest(saved_portable), "checksums_verified": len(hashes)}
                final = raw()
                if final["edits"] != original["edits"] or final["words"] != original["words"] or digest(ROOT / "data/projects" / clone_id / final["media"]["file"]) != SOURCE_SHA:
                    raise RuntimeError("Final clone state/source differs from original r36")
                write(args.output / "clone-restored-project.json", final)
                receipt["checks"]["clone_edits_words_and_source_restored"] = True
                receipt["clone_history"] = {"past": len(final["history"]["past"]), "future": len(final["history"]["future"]), "note": "Demonstration Undo leaves its reversible future state; original source project history is not changed."}
                receipt["page_errors"] = browser("errors").get("errors", [])
                if receipt["page_errors"]:
                    raise RuntimeError("Native app reported JavaScript errors")
                slog = stack.enter_context((args.output / "shotcut.log").open("w"))
                shotcut = subprocess.Popen(["shotcut", str(args.mlt)], env=env, stdin=subprocess.DEVNULL, stdout=slog, stderr=subprocess.STDOUT, start_new_session=True)
                registry.remember(shotcut, "native Shotcut")
                native_window = None
                deadline = time.monotonic() + 25
                while time.monotonic() < deadline:
                    found = subprocess.run(["xdotool", "search", "--onlyvisible", "--pid", str(shotcut.pid)], env=env, capture_output=True, text=True)
                    for candidate in found.stdout.splitlines():
                        title = command(["xdotool", "getwindowname", candidate])
                        if args.mlt.name in title and "Shotcut" in title:
                            native_window = candidate
                            break
                    if native_window:
                        break
                    hold(.2)
                if not native_window:
                    raise RuntimeError("Original r36 MLT did not open in owned native Shotcut")
                for operation, extra in (("windowsize", ["1440", "1000"]), ("windowmove", ["0", "0"]), ("windowraise", []), ("windowfocus", [])):
                    command(["xdotool", operation, native_window, *extra])
                hold(4)
                capture("08-native-shotcut-mlt-open")
                command(["xdotool", "key", "--window", native_window, "space"])
                hold(4)
                capture("09-native-shotcut-playing")
                command(["xdotool", "key", "--window", native_window, "space"])
                hold(2)
                receipt["native_shotcut"] = {"window_id": native_window, "window_title": command(["xdotool", "getwindowname", native_window]),
                                             "input_mlt": str(args.mlt), "play_key_sent": True,
                                             "package_version": command(["dpkg-query", "-W", "-f=${Version}", "shotcut"]),
                                             "runtime_banner": next((line.split("Starting Shotcut version ", 1)[1].split()[0] for line in (args.output / "shotcut.log").read_text(errors="replace").splitlines() if "Starting Shotcut version " in line), "unknown"),
                                             "visual_playback_verification": "pending; compare actual captures/continuous recording"}
                if recording.poll() is not None:
                    raise RuntimeError("Continuous recording reached its bound before the workflow completed")
                finalize_recording()
                if (digest(protected_file) != protected_hash or digest(args.mlt) != inputs["mlt"]["sha256"]
                        or digest(args.portable) != inputs["portable"]["sha256"]
                        or any(digest(path) != SOURCE_SHA for path in inputs["mlt"]["resources"])):
                    raise RuntimeError("Protected source project or original handoff inputs changed")
                receipt["coordinated_server_at_finish"] = json.loads((ROOT / "data/server.json").read_text())
                if receipt["coordinated_server_at_finish"] != receipt["coordinated_server_at_start"]:
                    raise RuntimeError("The coordinated backend changed during the continuous run")
                if any(digest(ROOT / "magic_transcript_editor/static" / name) != expected for name, expected in receipt["ui_source_sha256"].items()):
                    raise RuntimeError("Application UI source changed during the continuous run")
                receipt["checks"]["protected_original_project_and_handoff_inputs_unchanged"] = True
            receipt["video"] = {"path": str(video), "sha256": digest(video), "probe": json.loads(command(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(video)]))}
            streams = receipt["video"]["probe"]["streams"]
            if [s["codec_type"] for s in streams] != ["video"] or float(receipt["video"]["probe"]["format"]["duration"])<5:
                raise RuntimeError("Expected one usable video-only capture")
            command(["ffmpeg", "-v", "error", "-i", str(video), "-map", "0:v:0", "-f", "null", "-"], timeout=60)
            receipt["checks"]["complete_capture_decodes"] = True
            receipt["status"] = "preflight_passed_visual_review_pending" if preflight else "captured_pending_visual_review"
    except BaseException as error:
        receipt.update(status="failed", error=str(error))
        try:
            if capture_started is not None:
                capture("failure-state")
        except Exception as capture_error:
            receipt["failure_capture_error"] = str(capture_error)
        raise
    finally:
        try:
            finalize_recording()
        except Exception as error:
            receipt["recording_finalize_error"] = str(error)
        # Attempt only bounded native Undo recovery on this run's clone if a
        # prior native step failed. Never write project JSON or touch original.
        if clone_id and clone_id != PROTECTED and baseline and receipt["status"] == "failed" and attached:
            try:
                for _ in range(4):
                    if raw()["edits"] == original["edits"]:
                        break
                    saved_action("#undo-edit")
                receipt["failed_run_clone_restored"] = raw()["edits"] == original["edits"]
            except Exception as error:
                receipt["failed_run_restore_error"] = str(error)
        if attached:
            try:
                browser("close")
                receipt["agent_browser_session_closed"] = True
            except Exception as error:
                receipt["agent_browser_close_error"] = str(error)
        try:
            registry.stop_except(() if xvfb is None else (xvfb.pid,))
            registry.stop_except()
            receipt["owned_processes_remaining"] = registry.scan()
            receipt["owned_processes_seen"] = list(registry.known.values())
            if receipt["owned_processes_remaining"]:
                raise RuntimeError("Owned processes remain")
            # This new directory contains only this script's browser/XDG state;
            # keep all logs, source snapshots, screenshots and native artifacts.
            shutil.rmtree(state)
            shutil.rmtree(socket_dir)
            receipt["disposable_state_removed"] = True
        except Exception as error:
            receipt["cleanup_error"] = str(error)
            receipt["status"] = "failed"
        card_server.shutdown()
        card_server.server_close()
        receipt["finished_at_utc"] = now()
        write(args.output / "receipt.json", receipt)
        print(json.dumps({k:v for k,v in receipt.items() if k not in {"commands", "owned_processes_seen", "video"}}, indent=2), flush=True)
    if receipt["status"] == "failed":
        raise RuntimeError("Recording failed; preserved receipt identifies cleanup/recovery limits")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="Default: only inspect existing inputs and print the reviewable plan")
    mode.add_argument("--preflight", action="store_true", help="Seven-second owned display/card capture only; does not contact the editor")
    mode.add_argument("--record", action="store_true", help="Explicitly run the final native clone workflow after parent coordinates timing/server")
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--portable", type=Path, default=ROOT / "evidence/amended-cut-ui/magic-transcript-editor-five-minute.mhte")
    parser.add_argument("--mlt", type=Path, default=ROOT / "data/projects" / PROTECTED / "exports/cut-r36.mlt")
    parser.add_argument("--output", type=Path, default=ROOT / "evidence/workflow-handoff")
    parser.add_argument("--max-seconds", type=int, default=180)
    args = parser.parse_args()
    address = urlparse(args.url)
    if (address.scheme != "http" or address.hostname not in {"127.0.0.1", "localhost"}
            or address.path not in {"", "/"} or address.username or address.password or address.query or address.fragment):
        parser.error("Use only the explicitly coordinated loopback editor origin")
    args.url = args.url.rstrip("/")
    args.portable, args.mlt, args.output = args.portable.resolve(), args.mlt.resolve(), args.output.resolve()
    if not 60<=args.max_seconds<=240:
        parser.error("Bound the continuous demo to60–240seconds")
    if args.preflight or args.record:
        execute(args, preflight=args.preflight)
    else:
        print(json.dumps(plan(args), indent=2))


if __name__ == "__main__":
    main()
