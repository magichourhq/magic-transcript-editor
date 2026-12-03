#!/usr/bin/env python3
"""Plan or run a paced, source-pinned native save/edit/reopen soak.

Default/--plan is read-only: no server, browser, project import or model runs.
--run needs an explicitly chosen committed runtime and a NEW output directory.
There is no resume mode. A failed cycle preserves its project and checkpoint.
This is an implementation soak, not an installed-package or fresh-OS test.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from urllib.request import urlopen
import zipfile


ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "evidence/amended-cut-ui/magic-transcript-editor-five-minute.mhte"
INPUT_SHA = "13be7f7d2a372c822b1c760e9e17fb9728cb623eaf7ce5645a2ecd39a6c3f144"
NOT_BEFORE = datetime.fromisoformat("2026-12-02T12:32:03.751167+00:00")
CYCLES, PERIOD, PORT = 64, 140, 8777
PROTECTED_IDS = {"bef20b29eb544d18", "d6a0404767ac4ad7"}
TERMINAL_JOBS = {"complete", "failed", "cancelled", "interrupted"}


def utc():
    return datetime.now(timezone.utc).isoformat()


def require(value, message):
    if not value:
        raise RuntimeError(message)


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def atomic_json(path, value):
    temporary = path.with_suffix(path.suffix + ".temporary")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    os.replace(temporary, path)


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True, capture_output=True,
                          env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"}).stdout


def runtime_files(ref):
    commit = git("rev-parse", ref + "^{commit}").decode().strip()
    paths = git("ls-tree", "-r", "--name-only", commit, "magic_transcript_editor").decode().splitlines()
    paths = [p for p in paths if (Path(p).parent.as_posix() == "magic_transcript_editor" and p.endswith(".py"))
             or p.startswith("magic_transcript_editor/static/")]
    require(paths and "magic_transcript_editor/server.py" in paths, "Runtime source tree is incomplete")
    entries = []
    for name in paths:
        content = git("show", commit + ":" + name)
        pinned = hashlib.sha256(content).hexdigest()
        current = ROOT / name
        entries.append({"path": name, "bytes": len(content), "sha256": pinned,
                        "working_copy_matches": current.is_file() and not current.is_symlink() and sha(current) == pinned})
    return commit, entries


def inspect_portable(path, expected_sha=None):
    require(path.is_file() and not path.is_symlink(), "Native portable must be an ordinary existing local file")
    archive_sha = sha(path)
    require(expected_sha is None or archive_sha == expected_sha, "Native portable bytes differ from the pinned input")
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        require(len(names) == len(set(names)) and len(names) <= 20, "Unexpected native archive members")
        raw = archive.read("project.json")
        project = json.loads(raw)
        source = project["media"]["file"]
        checks = json.loads(archive.read("checksums.json"))
        require(set(checks) == {"project.json", source}, "Native checksum names differ")
        require(hashlib.sha256(raw).hexdigest() == checks["project.json"], "Native project checksum failed")
        require(archive.getinfo(source).compress_type == zipfile.ZIP_STORED, "Expected stored native source")
        with archive.open(source) as stream:
            source_sha = hashlib.file_digest(stream, "sha256").hexdigest()
        require(source_sha == checks[source] == project["media"]["sha256"], "Native source checksum failed")
    return {"path": str(path.resolve()), "bytes": path.stat().st_size, "sha256": archive_sha,
            "project_sha256": hashlib.sha256(raw).hexdigest(), "source_sha256": source_sha,
            "word_count": len(project["words"]), "revision": project["revision"],
            "past": len(project["history"]["past"]), "future": len(project["history"]["future"]),
            "words_sha256": digest(project["words"]), "edits_sha256": digest(project["edits"]),
            "history_sha256": digest(project["history"])}, project


def identity(pid):
    proc = Path("/proc") / str(pid)
    return {"pid": pid, "uid": proc.stat().st_uid,
            "start_ticks": (proc / "stat").read_text().split()[21],
            "argv": shlex.split((proc / "cmdline").read_bytes().replace(b"\0", b" ").decode()),
            "cwd": str((proc / "cwd").resolve())}


def same_process(original):
    try:
        current = identity(original["pid"])
        return all(current[key] == original[key] for key in ("uid", "start_ticks", "argv", "cwd"))
    except (OSError, ValueError, IndexError):
        return False


def browser_processes(profile):
    processes, roots = {}, set()
    wanted = "--user-data-dir=" + str(profile)
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            item = identity(int(proc.name))
            item["ppid"] = int((proc / "stat").read_text().split()[3])
            processes[item["pid"]] = item
            if item["argv"] and Path(item["argv"][0]).name in ("chrome", "chromium", "chromium-browser") and wanted in item["argv"]:
                roots.add(item["pid"])
        except (OSError, ValueError, IndexError):
            pass
    owned = set(roots)
    while True:
        children = {pid for pid, item in processes.items() if item["ppid"] in owned}
        if children <= owned:
            break
        owned |= children
    return [processes[pid] for pid in sorted(owned)]


def port_free():
    with socket.socket() as sock:
        sock.settimeout(.3)
        return sock.connect_ex(("127.0.0.1", PORT)) != 0


def signature(project):
    return {"edits": digest(project["edits"]), "words": digest(project["words"]),
            "media": digest(project["media"]), "source": project["media"]["sha256"]}


def cleanup_passed(cleanup, launched, server_started):
    return ((not launched or (cleanup.get("browser_closed") and
                             cleanup.get("remaining_browser_processes") == [] and
                             cleanup.get("profile_removed"))) and
            (not server_started or cleanup.get("server_stopped")) and
            not cleanup.get("browser_error") and not cleanup.get("server_error"))


def click_geometry_script(selector):
    return ('(()=>{const e=document.querySelector(' + json.dumps(selector) + ');if(!e)return {ready:false};'
            'const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2,h=document.elementFromPoint(x,y);'
            'return {ready:r.width>0&&r.height>0&&r.x>=0&&r.y>=0&&r.right<=innerWidth&&r.bottom<=innerHeight&&!!h&&(h===e||e.contains(h)),'
            'rect:{x:r.x,y:r.y,width:r.width,height:r.height,right:r.right,bottom:r.bottom},'
            'viewport:{width:innerWidth,height:innerHeight},center:{x,y},hit:h?.id||h?.className||h?.nodeName};})()')


def click_setup_script(selector):
    return ('(async()=>{const e=document.querySelector(' + json.dumps(selector) + ');'
            'if(!e)throw new Error("Click target missing");e.scrollIntoView({block:"center",inline:"nearest"});'
            'await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));return true;})()')


def eligible_word(word, ranges):
    return (not word["cut"] and not word.get("corrected") and bool(word["text"].strip())
            and len(word.get("correction_group_ids", [])) == 1 and word["end"]-word["start"] >= .08
            and any(word["start"] >= r["source_start"]+.2 and word["end"] <= r["source_end"]-1.5 for r in ranges))


def word_seek_target(word, ranges):
    require(eligible_word(word, ranges), "Word is not wholly inside a retained range with playback margins")
    # The full word lies inside retained footage, so no removed-prefix or
    # midpoint-only retention clamp can change this deterministic oracle.
    return float(word["start"])


def run_boundary(args):
    value = getattr(args, "not_before_utc", None)
    if not value:
        return NOT_BEFORE
    boundary = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(boundary.tzinfo is not None and boundary.utcoffset().total_seconds() == 0,
            "Run boundary must be an explicit UTC timestamp")
    require(boundary >= NOT_BEFORE, "Run boundary cannot precede the original phase4 boundary")
    return boundary


def plan(args):
    native, _ = inspect_portable(args.portable.resolve(), INPUT_SHA)
    ref = args.source_ref or "HEAD"
    commit, files = runtime_files(ref)
    free = shutil.disk_usage(ROOT).free
    return {"planned_at_utc": utc(), "mode": "plan_only_no_processes_started", "script_sha256": sha(Path(__file__)),
            "native_input": native, "runtime_ref": ref, "runtime_commit": commit, "runtime_files": files,
            "runtime_pin_ready": bool(args.source_ref) and all(f["working_copy_matches"] for f in files),
            "pin_note": "Root must supply final feedback-fix runtime and a new explicit start clock; no failed cycles are resumed or combined.",
            "server": {"host": "127.0.0.1", "port": PORT, "currently_free": port_free(),
                       "data_directory": str(args.evidence.resolve() / "data"), "model_pack": str(args.model_pack.resolve())},
            "not_before_utc": run_boundary(args).isoformat(), "explicit_run_clock_ready": bool(getattr(args,"not_before_utc",None)),
            "cycles": CYCLES, "period_seconds": PERIOD,
            "paced_cycle_seconds": CYCLES * PERIOD, "planned_soak_project_mutations": CYCLES * 14 + 2,
            "native_archives": "Save and checksummed native reopen at start/end only; no per-cycle archive",
            "cycle": ["explicit viewport centering plus2rAF/full-rect/hit-test; trusted native word click and selected-word proof",
                      "retained noncollapsed word seek and brief native decoded playback", "Cut / Undo / Redo / Undo",
                      "Correct Unicode transcript text / Undo", "two speaker rename-restore round trips to reach the actual past cap",
                      "Unicode caption edit / Undo", "real idle interval", "native reload and exact baseline/source checks",
                      "retained caption Redo / Undo after reload"],
            "restart": "After cycle32: stop only owned idle server, restart same snapshot/data; old tab Redo/Undo proves403/bootstrap/retry before reload",
            "history": {"initial_past": native["past"], "requires_observed_past_200": True, "expected_final_past": 199, "expected_final_future": 1},
            "capacity": {"available_bytes": free, "minimum_reserve_bytes": 100 * 1024**3,
                         "estimated_peak_extra_bytes": native["bytes"] * 7 + 256 * 1024**2},
            "on_failure": "Stop at first failed cycle; preserve failed project/checkpoint; no resume or inferred pass",
            "cleanup": "Close owned browser/server; retain end native archive/JSON/receipts; retire only proven redundant owned source/archive copies",
            "limitations": ["Implementation snapshot, not an installed bundle or freshOS", "No inference/model parity/listening/lip-sync claim",
                            "Only short playback percycle; full-source/current-edit playback proven separately", "No sustained run starts from --plan or --dry-run"]}


PROBE = r"""(()=>{
 const x=window.__soakProbe={requests:[],errors:[],frames:0,pointers:[],seeks:[]};const original=window.fetch.bind(window);
 window.fetch=async(...args)=>{const start=performance.now();const request=args[0];const path=new URL(typeof request==='string'?request:request.url,location.href).pathname;const method=args[1]?.method||request?.method||'GET';try{const response=await original(...args);x.requests.push({path,method,status:response.status,ms:performance.now()-start});return response;}catch(error){x.requests.push({path,method,error:String(error),ms:performance.now()-start});throw error;}};
 addEventListener('error',e=>x.errors.push({message:e.message,filename:e.filename,lineno:e.lineno}));
 addEventListener('unhandledrejection',e=>x.errors.push({message:String(e.reason)}));
 const p=document.getElementById('player');if(p.requestVideoFrameCallback){const each=()=>{x.frames++;p.requestVideoFrameCallback(each);};p.requestVideoFrameCallback(each);}
 for(const kind of ['pointerdown','pointerup','click']) document.addEventListener(kind,e=>{x.pointers.push({type:e.type,ms:performance.now(),trusted:e.isTrusted,word:e.target.closest?.('.word')?.dataset.wordId,path:e.composedPath().slice(0,7).map(n=>n.id||n.className||n.nodeName),x:e.clientX,y:e.clientY,hitWord:document.elementFromPoint(e.clientX,e.clientY)?.closest?.('.word')?.dataset.wordId});if(x.pointers.length>64)x.pointers.shift();},true);
 for(const kind of ['seeking','seeked']) p.addEventListener(kind,e=>{x.seeks.push({type:e.type,ms:performance.now(),trusted:e.isTrusted,source:p.currentTime,seeking:p.seeking,ready:p.readyState});if(x.seeks.length>64)x.seeks.shift();});
 return true;
})()"""


class Soak:
    def __init__(self, args, specification):
        self.args, self.spec = args, specification
        self.out = args.evidence.resolve()
        self.data, self.snapshot = self.out / "data", self.out / "runtime-snapshot"
        self.profile, self.config = self.out / "browser-profile", self.out / "browser-config.json"
        self.origin, self.session = f"http://127.0.0.1:{PORT}", "mte-soak"
        self.server = self.server_identity = self.log = None
        self.launched, self.owned, self.project_id = False, [], None
        self.baseline = None
        self.receipt = {"started_at_utc": utc(), "status": "preparing", "plan": specification,
                        "cycles": [], "server_processes": [], "archives": [], "commands": 0,
                        "history_mutations": 0, "max_past_observed": 0, "max_future_observed": 0}

    def checkpoint(self, stage, **extra):
        atomic_json(self.out / "checkpoint.json", {"at_utc": utc(), "stage": stage, "resume_allowed": False,
                    "project_id": self.project_id, "completed_cycles": len(self.receipt["cycles"]), **extra})
        atomic_json(self.out / "receipt.json", self.receipt)

    def api(self, path):
        require(self.server_identity and same_process(self.server_identity), "Owned server identity changed")
        require(path.startswith(("/api/bootstrap", "/api/projects/")), "Read outside owned endpoint scope")
        with urlopen(self.origin + path, timeout=30) as response:
            return json.load(response)

    def browser(self, *command):
        if command[0] in ("click", "download"):
            selector = str(command[1])
            self.ev(click_setup_script(selector))
            self.wait(click_geometry_script(selector) + ".ready")
            self.last_click_preflight = {"selector": selector, **self.ev(click_geometry_script(selector))}
            require(self.last_click_preflight["ready"], "Native click target moved outside the hit-tested viewport")
        binary = shutil.which("agent-browser")
        chromium = shutil.which("chromium") or shutil.which("chromium-browser")
        require(binary and chromium, "Existing agent-browser/Chromium required; no installs are performed")
        result = subprocess.run([binary, "--session", self.session, "--namespace", self.session,
                    "--json", "--config", str(self.config), "--profile", str(self.profile),
                    "--executable-path", chromium, *map(str, command)], capture_output=True, text=True,
                    timeout=150 if command[0] in ("upload", "download") else 45,
                    env={**os.environ, "AGENT_BROWSER_PLUGINS": "[]"})
        self.receipt["commands"] += 1
        require(result.returncode == 0, (result.stderr or result.stdout)[-3000:])
        payload = json.loads(result.stdout)
        require(payload.get("success"), "agent-browser failed: " + str(payload.get("error")))
        return payload.get("data", {})

    def ev(self, script):
        return self.browser("eval", script).get("result")

    def wait(self, expression):
        self.browser("wait", "--fn", expression)

    def no_jobs(self):
        jobs = []
        for path in (self.data / "jobs").glob("*.json"):
            job = json.loads(path.read_text())
            if job.get("status") not in TERMINAL_JOBS:
                jobs.append({"id": job.get("id"), "status": job.get("status")})
        require(not jobs, "Unexpected active jobs in owned server; preserve and inspect: " + str(jobs))

    def start_server(self):
        require(port_free(), "Port8777 is in use; no existing server will be stopped")
        self.log = (self.out / "server.log").open("ab")
        environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        environment.pop("PYTHONPATH", None)
        command = [sys.executable, "-m", "magic_transcript_editor", "--no-browser", "--port", str(PORT),
                   "--data-dir", str(self.data), "--model-pack", str(self.args.model_pack.resolve())]
        self.server = subprocess.Popen(command, cwd=self.snapshot, env=environment, stdin=subprocess.DEVNULL,
                                       stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        self.server_identity = identity(self.server.pid)
        require(self.server_identity["uid"] == os.getuid(), "Owned server UID differs")
        require(self.server_identity["cwd"] == str(self.snapshot), "Owned server source directory differs")
        self.receipt["server_processes"].append(self.server_identity)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            require(self.server.poll() is None, "Owned server exited during startup")
            try:
                bootstrap = self.api("/api/bootstrap")
                stamp = json.loads((self.data / "server.json").read_text())
                require(stamp["pid"] == self.server.pid and stamp["url"] == self.origin, "Owned server receipt differs")
                require(bootstrap["runtime"]["ready"], "Pinned model pack status is not ready")
                return bootstrap
            except (OSError, ValueError):
                time.sleep(.25)
        raise RuntimeError("Owned server did not become ready")

    def stop_server(self):
        if not self.server or self.server.poll() is not None:
            if self.log:
                self.log.close()
            return
        self.no_jobs()
        require(same_process(self.server_identity), "Refusing to signal a changed server identity")
        self.server.send_signal(signal.SIGTERM)
        self.server.wait(timeout=40)
        require(not same_process(self.server_identity), "Owned server survived shutdown")
        if self.log:
            self.log.close()

    def raw(self):
        require(self.project_id in self.owned and self.project_id not in PROTECTED_IDS, "Project is outside owned clone scope")
        return json.loads((self.data / "projects" / self.project_id / "project.json").read_text())

    def ready(self):
        self.wait('!document.getElementById("editor").hidden && !document.getElementById("save-status").classList.contains("saving") && document.getElementById("player").readyState>=2 && !document.getElementById("player").seeking && document.getElementById("player").paused')

    def assert_baseline(self, source_hash=False):
        project = self.raw()
        require(signature(project) == signature(self.baseline), "Saved baseline edits, immutable words or media changed")
        require(len(project["words"]) == 4239, "Recognized source word count changed")
        if source_hash:
            source = self.data / "projects" / self.project_id / project["media"]["file"]
            require(sha(source) == project["media"]["sha256"], "Owned source bytes changed")
        return project

    def errors(self):
        probe = self.ev('({errors:window.__soakProbe?.errors||[],requests:window.__soakProbe?.requests||[]})')
        page = self.browser("errors")
        require(not probe["errors"] and not page.get("errors"), "Native JavaScript page error observed")
        return probe

    def mutate(self, name, action):
        before = self.raw()
        started = time.monotonic()
        action()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            after = self.raw()
            if after["revision"] == before["revision"] + 1:
                break
            require(after["revision"] == before["revision"], "Unexpected concurrent revision increment")
            time.sleep(.1)
        else:
            raise RuntimeError("Native edit did not save: " + name)
        self.wait('!document.getElementById("save-status").classList.contains("saving")')
        require(digest(after["words"]) == digest(self.baseline["words"]), "Edit mutated recognized source words")
        require(digest(after["media"]) == digest(self.baseline["media"]), "Edit mutated source metadata")
        past, future = len(after["history"]["past"]), len(after["history"]["future"])
        require(past <= 200 and future <= 200, "History stack exceeded cap")
        self.receipt["max_past_observed"] = max(self.receipt["max_past_observed"], past)
        self.receipt["max_future_observed"] = max(self.receipt["max_future_observed"], future)
        self.receipt["history_mutations"] += 1
        self.actions.append({"action": name, "revision": after["revision"], "seconds": time.monotonic() - started,
                             "edits_sha256": digest(after["edits"]), "past": past, "future": future})
        return after

    def undo(self):
        return self.mutate("undo", lambda: self.browser("click", "#undo-edit"))

    def redo(self):
        return self.mutate("redo", lambda: self.browser("click", "#redo-edit"))

    def native_import(self, path, expected):
        previous = set(self.owned)
        self.browser("upload", "#project-input", path)
        self.wait('!document.getElementById("editor").hidden && document.getElementById("cancel-import").hidden && '
                  '(()=>{const id=new URL(location.href).searchParams.get("project");return id && !'
                  + json.dumps(sorted(previous | PROTECTED_IDS)) + '.includes(id);})()')
        imported = self.ev('new URL(location.href).searchParams.get("project")')
        require(imported and imported not in previous and imported not in PROTECTED_IDS, "Native import did not create a new owned clone")
        self.owned.append(imported)
        self.project_id = imported
        self.ready()
        raw = self.raw()
        require(len(raw["words"]) == 4239 and digest(raw["words"]) == digest(expected["words"]), "Native import changed recognized words")
        require(raw["edits"] == expected["edits"] and raw["history"] == expected["history"], "Native import changed edits/history")
        require(raw["media"]["sha256"] == expected["media"]["sha256"], "Native import changed source identity")
        return raw

    def native_save_reopen(self, label):
        raw = self.raw()
        path = self.out / (label + ".mhte")
        self.browser("download", "#save-project", path)
        receipt, archived = inspect_portable(path)
        require(archived == raw, "Native Save did not preserve exact saved project")
        self.receipt["archives"].append(receipt)
        atomic_json(self.out / (label + "-project.json"), archived)
        return self.native_import(path, archived)

    def rename(self, value):
        def action():
            self.browser("click", "#speaker-settings")
            self.wait('document.getElementById("edit-dialog").open')
            self.browser("fill", "#dialog-input-1", value)
            self.browser("click", "#dialog-submit")
            self.wait('!document.getElementById("edit-dialog").open')
        changed = self.mutate("rename_speaker", action)
        require(changed["edits"]["speakers"]["s2"] == value, "Native speaker name differs from requested value")
        return changed

    def cycle(self, index, origin):
        self.actions = []
        self.no_jobs()
        self.assert_baseline()
        view = self.api("/api/projects/" + self.project_id)
        candidates = [w for w in view["words"] if eligible_word(w, view["ranges"])]
        require(candidates, "No retained noncollapsed seek/edit candidate")
        word = candidates[((index - 1) * 37) % len(candidates)]
        target = word_seek_target(word, view["ranges"])
        self.browser("click", "#transcript-tab")
        self.ev('window.__soakProbe.pointers=[];window.__soakProbe.seeks=[]')
        self.browser("click", f'[data-word-id="{word["id"]}"]')
        word_preflight = self.last_click_preflight
        delivered = self.ev('({pointers:window.__soakProbe.pointers,selected:document.querySelector(\'[data-word-id="'
                            + str(word["id"]) + '"]\').getAttribute("aria-pressed"),mode:document.getElementById("mode-edit").getAttribute("aria-pressed")})')
        require(delivered["selected"] == "true" and delivered["mode"] == "true" and any(
            e["type"] == "pointerdown" and e["trusted"] and e.get("word") == str(word["id"])
            and e.get("hitWord") == str(word["id"]) for e in delivered["pointers"]),
            "Intended word did not receive a trusted native pointerdown/selection")
        self.wait('(()=>{const p=document.getElementById("player");return p.readyState>=2&&!p.seeking&&Math.abs(p.currentTime-'
                  + json.dumps(target) + ')<0.05;})()')
        native_seeks = self.ev('window.__soakProbe.seeks')
        require(all(any(e["type"] == kind and e["trusted"] and abs(e["source"]-target)<.05
                        for e in native_seeks) for kind in ("seeking","seeked")),
                "Intended word did not produce a completed trusted native seek at its retained source target")
        before = self.ev('({source:player.currentTime,frames:window.__soakProbe.frames})')
        self.browser("click", "#play-pause")
        self.wait('!player.paused && player.currentTime>' + json.dumps(before["source"] + .45))
        played = self.ev('({source:player.currentTime,frames:window.__soakProbe.frames,rate:player.playbackRate})')
        self.browser("click", "#play-pause")
        self.wait('player.paused')
        require(played["rate"] == 1 and played["frames"] > before["frames"], "Native brief playback did not decode/advance at1x")
        cut = self.mutate("cut", lambda: self.browser("click", "#cut-selection"))
        require(cut["edits"]["cuts"] != self.baseline["edits"]["cuts"], "Cut did not remove retained media")
        self.undo(); self.assert_baseline()
        require(self.redo()["edits"] == cut["edits"], "Redo did not restore the same cut")
        self.undo(); self.assert_baseline()

        correction_text = f"Soak correction {index:02d} café 漢字 👩🏽‍💻"
        def correct():
            self.browser("click", "#correct-text")
            self.wait('document.getElementById("edit-dialog").open')
            self.browser("fill", "#dialog-fields textarea", correction_text)
            self.browser("click", "#dialog-submit")
            self.wait('!document.getElementById("edit-dialog").open')
        corrected = self.mutate("correct", correct)
        require(corrected["edits"]["cuts"] == self.baseline["edits"]["cuts"], "Correction changed media cuts")
        require(corrected["edits"]["corrections"].get(str(word["id"])) == correction_text,
                "Native correction text differs from requested Unicode value")
        self.undo(); self.assert_baseline()
        for suffix in ("A", "B"):
            self.rename(f"Soak speaker {index:02d} {suffix}")
            self.rename(self.baseline["edits"]["speakers"]["s2"])
            self.assert_baseline()

        cue_index = ((index - 1) * 11) % len(view["caption_cues"])
        selector = f"#captions-list .caption-row:nth-child({cue_index + 1})"
        text = f"Soak {index:02d} — café 漢字 👩🏽‍💻\nUnicode stays local."
        def caption():
            self.browser("click", "#captions-tab")
            self.browser("fill", selector + " textarea", text)
            self.browser("click", selector + " .save-caption")
        changed = self.mutate("caption", caption)
        require(changed["edits"]["cuts"] == self.baseline["edits"]["cuts"], "Caption changed media cuts")
        require(changed["edits"]["captions"][view["caption_cues"][cue_index]["id"]]["text"] == text,
                "Native caption text differs from requested Unicode value")
        self.undo(); baseline = self.assert_baseline()
        require(baseline["history"]["future"][-1] == changed["edits"], "Caption redo state was not retained")
        before_history = digest(baseline["history"])
        probe = self.errors()
        require(all(not item.get("error") and item.get("status", 0) < 400 for item in probe["requests"]),
                "Unexpected failed request during a native cycle")
        deadline = origin + index * PERIOD
        idle = deadline - time.monotonic()
        require(idle >= 30, "Cycle work left no meaningful idle window; stop rather than compressing the soak")
        self.checkpoint("idle", cycle=index, idle_until_monotonic=deadline, actions=self.actions)
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            print(json.dumps({"stage": "idle", "cycle": index, "remaining_seconds": round(remaining, 1), "at_utc": utc()}), flush=True)
            time.sleep(min(30, remaining))
        self.assert_baseline(source_hash=True)
        self.browser("reload"); self.ready(); self.ev(PROBE)
        reloaded = self.assert_baseline(source_hash=True)
        require(digest(reloaded["history"]) == before_history, "Reload changed persisted undo/redo stacks")
        require(self.redo()["edits"] == changed["edits"], "Retained caption redo failed after native reload")
        self.undo(); final = self.assert_baseline()
        require(final["history"]["future"][-1] == changed["edits"], "Redo state lost after redo/undo")
        self.errors()
        require(len(self.actions) == 14, "Cycle mutation count differs from reviewed protocol")
        record = {"cycle": index, "completed_at_utc": utc(), "elapsed_seconds": time.monotonic() - origin,
                  "word_id": word["id"], "word_source_start": word["start"], "brief_playback": {"before": before, "after": played},
                  "word_click_preflight": word_preflight, "word_click_delivery": delivered, "word_native_seeks": native_seeks,
                  "seek_oracle": {"expected_source": target,"basis":"Entire word inside retained source with0.2s/1.5s margins"},
                  "idle_seconds": idle, "actions": self.actions, "baseline_signature": signature(final),
                  "history_sha256": digest(final["history"]), "past": len(final["history"]["past"]),
                  "future": len(final["history"]["future"]), "request_statuses": probe["requests"]}
        atomic_json(self.out / "cycles" / f"{index:03d}.json", record)
        self.receipt["cycles"].append({key: record[key] for key in ("cycle", "completed_at_utc", "elapsed_seconds", "past", "future")})
        self.checkpoint("cycle_complete", cycle=index)
        print(json.dumps({"stage": "cycle_complete", **self.receipt["cycles"][-1]}), flush=True)

    def restart(self):
        self.actions = []
        before = self.assert_baseline(source_hash=True)
        old_token_hash = hashlib.sha256(self.api("/api/bootstrap")["token"].encode()).hexdigest()
        future = before["history"]["future"][-1]
        self.ev('window.__soakProbe.requests=[]')
        self.stop_server()
        bootstrap = self.start_server()
        require(hashlib.sha256(bootstrap["token"].encode()).hexdigest() != old_token_hash, "Owned restart did not rotate token")
        require(self.raw() == before, "Controlled server restart changed saved project")
        require(self.redo()["edits"] == future, "Old-tab redo did not succeed after token refresh")
        self.undo(); self.assert_baseline()
        requests = self.errors()["requests"]
        statuses = [(r["method"], r["path"], r.get("status")) for r in requests]
        path = f"/api/projects/{self.project_id}/edit"
        require(("POST", path, 403) in statuses and ("GET", "/api/bootstrap", 200) in statuses
                and statuses.count(("POST", path, 200)) == 2, "Native403/bootstrap/retry andundo were not observed")
        self.receipt["controlled_restart"] = {"completed_at_utc": utc(), "requests": requests,
                                               "project_bytes_persisted": True, "mutations": self.actions}
        self.browser("reload"); self.ready(); self.ev(PROBE)
        self.assert_baseline(source_hash=True)
        self.checkpoint("owned_server_restarted", after_cycle=32)

    def run(self):
        require(datetime.now(timezone.utc) >= run_boundary(self.args), "The phase4 start boundary has not arrived")
        require(self.args.source_ref and self.spec["runtime_pin_ready"], "Choose root's final explicit committed runtime pin before running")
        require(getattr(self.args,"not_before_utc",None), "Choose root's new explicit UTC run clock before running")
        require(not self.out.exists(), "Use a NEW evidence directory; failed checkpoints are never resumed")
        require(shutil.disk_usage(ROOT).free >= 102 * 1024**3, "Insufficient reserve for the bounded soak's peak copies")
        require(port_free(), "Owned port8777 is occupied")
        self.out.mkdir(parents=True); (self.out / "cycles").mkdir(); self.snapshot.mkdir()
        self.config.write_text('{"plugins":[],"headed":false}\n')
        try:
            self.receipt["controller_process"] = identity(os.getpid())
            for item in self.spec["runtime_files"]:
                path = self.snapshot / item["path"]; path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(git("show", self.spec["runtime_commit"] + ":" + item["path"]))
                require(sha(path) == item["sha256"], "Runtime snapshot checksum failed")
                path.chmod(0o444)
            atomic_json(self.out / "runtime-manifest.json", {"commit": self.spec["runtime_commit"], "files": self.spec["runtime_files"]})
            self.receipt["model_manifest_sha256_before"] = sha(self.args.model_pack / "manifest.json")
            bootstrap = self.start_server()
            require(not bootstrap["projects"], "Owned data directory was not empty")
            _, expected = inspect_portable(self.args.portable.resolve(), INPUT_SHA)
            self.launched = True
            self.browser("open", self.origin)
            self.browser("set", "viewport", "1440", "1000")
            self.wait('!document.getElementById("import-media").disabled')
            self.receipt["owned_browser_processes"] = browser_processes(self.profile)
            require(self.receipt["owned_browser_processes"], "Owned browser process identity unavailable")
            self.native_import(self.args.portable.resolve(), expected)
            self.baseline = self.native_save_reopen("native-start")
            atomic_json(self.out / "baseline-project.json", self.baseline)
            self.assert_baseline(source_hash=True); self.ev(PROBE)
            self.browser("screenshot", self.out / "start.png")
            self.receipt["status"] = "running"
            origin = time.monotonic()
            self.receipt["paced_started_at_utc"] = utc()
            for index in range(1, CYCLES + 1):
                require(shutil.disk_usage(ROOT).free >= 100 * 1024**3, "Disk reserve fell below100GiB; stop safely")
                for item in self.spec["runtime_files"]:
                    require(sha(self.snapshot / item["path"]) == item["sha256"], "Pinned runtime changed during soak")
                self.cycle(index, origin)
                if index == 32:
                    self.restart()
            final = self.assert_baseline(source_hash=True)
            require(self.receipt["max_past_observed"] == 200 and len(final["history"]["past"]) == 199,
                    "The actual historycap was not exercised")
            require(len(final["history"]["future"]) == 1 and self.receipt["history_mutations"] == CYCLES * 14 + 2,
                    "Final redo or mutation count differs")
            self.receipt["paced_elapsed_seconds"] = time.monotonic() - origin
            require(self.receipt["paced_elapsed_seconds"] >= CYCLES * PERIOD, "Required real pacing did not elapse")
            self.native_save_reopen("native-end")
            self.assert_baseline(source_hash=True)
            self.browser("screenshot", self.out / "end-native-reopened.png")
            atomic_json(self.out / "native-reopened-end-project.json", self.raw())
            self.errors(); self.no_jobs()
            self.receipt["model_manifest_sha256_after"] = sha(self.args.model_pack / "manifest.json")
            require(self.receipt["model_manifest_sha256_before"] == self.receipt["model_manifest_sha256_after"], "Model manifest changed")
            self.receipt.update(status="passed", passed=True, final_project_id=self.project_id,
                                final_revision=self.raw()["revision"], owned_projects=self.owned)
            self.checkpoint("complete")
        except BaseException as error:
            self.receipt.update(status="failed_stopped", passed=False, error=f"{type(error).__name__}: {error}")
            if self.project_id:
                try:
                    atomic_json(self.out / "failed-project.json", self.raw())
                    atomic_json(self.out / "failed-click-preflight.json", getattr(self,"last_click_preflight",None))
                    atomic_json(self.out / "failed-player-state.json", self.ev('({source:player.currentTime,seeking:player.seeking,ready:player.readyState,paused:player.paused,mode:document.getElementById("mode-edit").getAttribute("aria-pressed"),selection:document.getElementById("selection-label").textContent,probe:window.__soakProbe||null})'))
                    self.browser("screenshot", self.out / "failed-state.png")
                except Exception as collect:
                    self.receipt["failure_collection_error"] = str(collect)
            self.checkpoint("failed_stopped", failure=self.receipt["error"])
            raise
        finally:
            cleanup = {}
            if self.launched:
                try:
                    seen = {item["pid"]: item for item in self.receipt.get("owned_browser_processes", [])}
                    seen.update({item["pid"]: item for item in browser_processes(self.profile)})
                    cleanup["observed_browser_processes"] = list(seen.values())
                    self.browser("close"); cleanup["browser_closed"] = True
                    for _ in range(25):
                        if not browser_processes(self.profile) and not any(same_process(item) for item in seen.values()):
                            break
                        time.sleep(.2)
                    cleanup["remaining_browser_processes"] = browser_processes(self.profile)
                    cleanup["previous_browser_processes_still_live"] = [item for item in seen.values() if same_process(item)]
                    require(not cleanup["previous_browser_processes_still_live"], "Previously observed owned browser process survived close")
                    if not cleanup["remaining_browser_processes"]:
                        if self.profile.is_dir():
                            shutil.rmtree(self.profile)
                        cleanup["profile_removed"] = not self.profile.exists()
                except Exception as error:
                    cleanup["browser_error"] = str(error)
            try:
                self.stop_server(); cleanup["server_stopped"] = not self.server_identity or not same_process(self.server_identity)
            except Exception as error:
                cleanup["server_error"] = str(error)
            cleanup["passed"] = cleanup_passed(cleanup, self.launched, self.server_identity is not None)
            if not cleanup["passed"]:
                self.receipt.update(status="failed_cleanup", passed=False)
            self.receipt["cleanup"] = cleanup
            self.receipt["finished_at_utc"] = utc()
            # Failed working data is always retained. A separate reviewed
            # retirement step can remove proven redundant successful copies.
            self.receipt["working_data_retained_for_review"] = True
            atomic_json(self.out / "receipt.json", self.receipt)
            print(self.out / "receipt.json", flush=True)
        require(self.receipt.get("passed"), "Soak or owned-process cleanup did not pass")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true")
    mode.add_argument("--dry-run", action="store_true", help="Alias for the read-only plan; no native actions")
    mode.add_argument("--run", action="store_true", help="Actual64-cycle run, only after root's start signal and phase4 boundary")
    parser.add_argument("--source-ref", help="Explicit root-approved committed runtime, required for --run")
    parser.add_argument("--not-before-utc", help="Root's new explicit UTC start boundary, required for --run")
    parser.add_argument("--portable", type=Path, default=INPUT)
    parser.add_argument("--model-pack", type=Path, default=ROOT / "model-pack")
    parser.add_argument("--evidence", type=Path, default=ROOT / "evidence/phase4-soak/run2")
    parser.add_argument("--plan-output", type=Path, help="Optional NEW JSON plan receipt; does not start a run")
    args = parser.parse_args()
    require(args.evidence.resolve().is_relative_to(ROOT / "evidence/phase4-soak"), "Use the dedicated task-owned evidence area")
    specification = plan(args)
    if not args.run:
        if args.plan_output:
            require(not args.plan_output.exists(), "Preserve prior plan receipts; choose a new path")
            args.plan_output.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(args.plan_output, specification)
        print(json.dumps(specification, ensure_ascii=False, indent=2))
        return 0
    def interrupted(signum, frame):
        raise KeyboardInterrupt(f"Controller received signal {signum}; preserve checkpoint and stop owned processes")
    signal.signal(signal.SIGTERM, interrupted)
    Soak(args, specification).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
