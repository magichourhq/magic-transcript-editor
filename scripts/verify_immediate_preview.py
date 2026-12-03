#!/usr/bin/env python3
"""Native paused-preview checks on a new eight-second, rights-cleared project.

Only native controls mutate the newly imported owned project. Existing projects,
shared browsers and the running app process are preserved.
"""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import time
import zipfile
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen

from verify_pronunciation_ui import canonical, digest, now, write


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "evidence/immediate-preview")
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--session", default="magic-transcript-editor-immediate-preview")
    parser.add_argument("--resume-prefix", type=Path, help="Prior failed receipt for this script-owned project, still at its saved first prefix cut; never repeats recognition")
    args = parser.parse_args()
    origin = args.url.rstrip("/")
    url = urlparse(origin)
    if url.scheme != "http" or url.hostname not in ("127.0.0.1", "localhost") or url.path not in ("", "/"):
        parser.error("Use the running loopback editor origin")
    output = args.output.resolve()
    if output.exists():
        parser.error("Output must be new; existing evidence is preserved")
    binary, chromium = shutil.which("agent-browser"), shutil.which("chromium")
    if not binary or not chromium:
        parser.error("Existing browser prerequisites are required. No install is performed.")
    fixture = ROOT / "tests/browser-smoke/fixture-8s.mp4"
    if not fixture.is_file():
        parser.error("The existing rights-cleared eight-second smoke fixture is required")
    output.mkdir(parents=True)
    profile = output / "browser-profile"
    receipt = {"started_at_utc": now(), "scope": "Native paused-preview behavior on a new eight-second rights-cleared test project; no listening or benchmark quality claim.",
               "source": {"path": str(fixture), "sha256": digest(fixture)}, "commands": [], "checks": {},
               "session": args.session, "profile": str(profile), "script_sha256": digest(__file__),
               "ui_source_sha256": {name: digest(ROOT / "magic_transcript_editor/static" / name) for name in ("app.js", "index.html", "styles.css")}}
    project_id, opened = None, False
    previous = None
    if args.resume_prefix:
        args.resume_prefix = args.resume_prefix.resolve()
        previous = json.loads(args.resume_prefix.read_text())
        if previous.get("passed") is not False or not previous.get("project_id") or previous.get("source", {}).get("sha256") != digest(fixture):
            parser.error("Resume requires the prior failed owned-project receipt for exactly this source")
        baseline_raw = json.loads((args.resume_prefix.parent / "baseline-project.json").read_text())
        project_id = previous["project_id"]
        if baseline_raw.get("id") != project_id or baseline_raw.get("title") != "AUX: immediate paused-preview test" or baseline_raw.get("edits", {}).get("cuts"):
            parser.error("Resume ownership/baseline does not match this test")
        receipt["previous_receipt"] = {"path": str(args.resume_prefix), "sha256": digest(args.resume_prefix)}
        receipt["project_id"] = project_id
        receipt["actual_transcription_job"] = previous["actual_transcription_job"]

    def run(*command, launch=False):
        argv = [binary, "--session", args.session, "--json"]
        if launch:
            argv += ["--profile", str(profile), "--executable-path", chromium]
        result = subprocess.run(argv + list(command), capture_output=True, text=True, timeout=45)
        entry = {"at_utc": now(), "command": list(command), "exit_code": result.returncode}
        receipt["commands"].append(entry)
        try:
            response = json.loads(result.stdout)
        except ValueError:
            entry["error"] = (result.stderr + result.stdout)[-2000:]
            raise RuntimeError("Invalid browser CLI JSON: " + entry["error"])
        if result.returncode or not response.get("success"):
            entry["error"] = response.get("error") or result.stderr[-2000:]
            raise RuntimeError(str(entry["error"]))
        data = response.get("data", {})
        if command and command[0] == "eval":
            entry["result"] = data.get("result")
        return data

    def evaluate(expression):
        return run("eval", expression).get("result")

    def view():
        with urlopen(f"{origin}/api/projects/{project_id}", timeout=15) as response:
            return json.load(response)

    def raw():
        return json.loads((ROOT / "data/projects" / project_id / "project.json").read_text())

    def stable():
        run("wait", "--fn", "document.getElementById('player').readyState>=2 && !document.getElementById('player').seeking")
        return evaluate("(()=>{const p=document.getElementById('player');return {position:p.currentTime,paused:p.paused,source:document.getElementById('mode-source').getAttribute('aria-pressed')==='true',empty:!document.getElementById('empty-edit').hidden,videoWidth:p.videoWidth,readyState:p.readyState,seeking:p.seeking,networkState:p.networkState,mediaURL:p.currentSrc,error:p.error?{code:p.error.code,message:p.error.message}:null}})()")

    def check(label, position=None, source=False, empty=False, screenshot=True):
        state = stable()
        if not state["paused"] or state["source"] != source or state["empty"] != empty:
            raise RuntimeError(f"Unexpected paused preview state for {label}: {state}")
        if position is not None and abs(state["position"] - position) > .002:
            raise RuntimeError(f"Wrong immediate source position for {label}: {state['position']} versus {position}")
        receipt["checks"][label] = state
        if screenshot:
            run("screenshot", str(output / f"{label}.png"))
        return state

    def save_action(selector):
        revision = view()["revision"]
        run("click", selector)
        started = time.monotonic()
        while time.monotonic() - started < 25:
            result = view()
            if result["revision"] == revision + 1:
                run("wait", "--fn", "!document.getElementById('save-status').classList.contains('saving')")
                return result
            time.sleep(.1)
        raise RuntimeError("Native action did not save exactly one new project revision")

    def select(first, last):
        run("click", f'[data-word-id="{first}"]')
        if last > first:
            run("focus", f'[data-word-id="{last-1}"]')
            run("press", "Shift+ArrowRight")
        selected = evaluate("[...document.querySelectorAll('.word.selected')].map(n=>Number(n.dataset.wordId))")
        if selected != list(range(first, last + 1)):
            raise RuntimeError("Native selection did not cover the expected source words")

    try:
        if previous:
            current = raw()
            if (current["media"]["sha256"] != digest(fixture) or current["words"] != baseline_raw["words"]
                    or len(current["edits"]["cuts"]) != 1 or current["edits"]["cuts"][0]["word_ids"] != [0, 1]
                    or current["history"]["past"] != [baseline_raw["edits"]]):
                raise RuntimeError("Owned resume project changed; refusing to mutate it")
            run("open", origin + "/?project=" + project_id, launch=True)
            opened = True
            run("set", "viewport", "1440", "1000")
            run("wait", "--fn", "!document.getElementById('editor').hidden && document.querySelectorAll('.word.cut').length===2")
            check("fresh-owned-prefix-reopen", view()["ranges"][0]["source_start"])
            baseline = save_action("#undo-edit")
            if raw()["edits"] != baseline_raw["edits"]:
                raise RuntimeError("Could not return owned project to its retained baseline")
            write(output / "baseline-project.json", baseline_raw)
        else:
            with urlopen(origin + "/api/bootstrap", timeout=15) as response:
                bootstrap = json.load(response)
            existing = {item["id"] for item in bootstrap["projects"]}
            run("open", origin + "/", launch=True)
            opened = True
            run("set", "viewport", "1440", "1000")
            run("wait", "--fn", "!document.getElementById('import-media').disabled")
            run("click", "#import-media")
            run("upload", "#media-input", str(fixture))
            run("wait", "--fn", "!document.getElementById('editor').hidden && document.getElementById('player').readyState>=2")
            project_id = parse_qs(urlparse(evaluate("location.href")).query)["project"][0]
            if project_id in existing:
                raise RuntimeError("Refusing to mutate any pre-existing project")
            receipt["project_id"] = project_id
            imported = view()
            if imported["media"]["sha256"] != digest(fixture) or abs(imported["media"]["duration"] - 8) > .001 or imported["words"]:
                raise RuntimeError("Unexpected source or seeded transcript in the newly imported project")
            run("click", "#rename-project")
            run("fill", "#dialog-fields input", "AUX: immediate paused-preview test")
            save_action("#dialog-submit")
            after = now()
            run("click", "#transcribe-project")
            started = time.monotonic()
            while time.monotonic() - started < 150:
                matches = [json.loads(path.read_text()) for path in (ROOT / "data/jobs").glob("*.json")]
                matches = [item for item in matches if item["project_id"] == project_id and item["kind"] == "transcribe" and item["created_at"] >= after]
                if matches and matches[0]["status"] == "complete":
                    receipt["actual_transcription_job"] = matches[0]
                    break
                if matches and matches[0]["status"] in ("failed", "cancelled", "interrupted"):
                    raise RuntimeError("The actual eight-second recognition task did not complete")
                time.sleep(1)
            else:
                raise RuntimeError("Timed out observing the owned short recognition job")
            run("wait", "--fn", "document.getElementById('job-panel').hidden && document.querySelectorAll('.word').length>=6")
            baseline, baseline_raw = view(), raw()
            write(output / "baseline-project.json", baseline_raw)
        words = baseline["words"]
        if len(words) < 6:
            raise RuntimeError("Actual recognition did not supply enough source words for the bounded native checks")
        prefix, suffix = (0, 1), (len(words)-2, len(words)-1)
        select(*prefix)
        cut = save_action("#cut-selection")
        retained_start = cut["ranges"][0]["source_start"]
        check("paused-prefix-cut", retained_start)
        run("click", '[data-word-id="0"]')
        check("struck-word-source-seek", words[0]["start"], source=True)
        run("click", "#mode-edit")
        check("return-to-current-edit", retained_start, screenshot=False)
        run("reload")
        run("wait", "--fn", "!document.getElementById('editor').hidden && document.querySelectorAll('.word.cut').length===2")
        check("reopened-prefix-cut", retained_start)
        save_action("#undo-edit")
        run("click", "#mode-source")
        select(*prefix)
        before_position = stable()["position"]
        save_action("#cut-selection")
        check("paused-source-cut-preserves-position", before_position, source=True)
        save_action("#undo-edit")
        run("click", "#mode-edit")
        select(*suffix)
        cut = save_action("#cut-selection")
        expected = cut["ranges"][-1]["source_end"] - 1 / 25
        check("paused-suffix-last-retained-frame", expected)
        run("click", f'[data-word-id="{suffix[1]}"]')
        check("suffix-struck-word-source-seek", words[suffix[1]]["start"], source=True, screenshot=False)
        run("click", "#mode-edit")
        check("suffix-return-to-current-edit", expected, screenshot=False)
        save_action("#undo-edit")
        select(0, len(words)-1)
        before_position = stable()["position"]
        all_cut = save_action("#cut-selection")
        if all_cut["ranges"]:
            raise RuntimeError("The native all-word cut did not remove all media")
        check("all-cut-current-edit-overlay", before_position, empty=True)
        run("click", "#mode-source")
        check("all-cut-source-reveals-original", before_position, source=True)
        run("click", "#mode-edit")
        run("reload")
        run("wait", "--fn", "!document.getElementById('editor').hidden && !document.getElementById('empty-edit').hidden")
        check("all-cut-reopened-overlay", 0, empty=True)
        restored = save_action("#undo-edit")
        final_raw = raw()
        if final_raw["edits"] != baseline_raw["edits"] or final_raw["words"] != baseline_raw["words"] or restored["ranges"] != baseline["ranges"]:
            raise RuntimeError("The owned test project was not restored to its no-cut baseline")
        check("baseline-restored", 0, screenshot=False)
        write(output / "restored-project.json", final_raw)
        run("download", "#save-project", str(output / "baseline-restored.mhte"))
        archive = output / "baseline-restored.mhte"
        with zipfile.ZipFile(archive) as bundle:
            checksums = json.loads(bundle.read("checksums.json"))
            for name, expected in checksums.items():
                if hashlib.sha256(bundle.read(name)).hexdigest() != expected:
                    raise RuntimeError("Portable project checksum mismatch: " + name)
            if json.loads(bundle.read("project.json"))["edits"] != baseline_raw["edits"]:
                raise RuntimeError("Portable project does not retain the restored baseline")
        receipt["portable_project"] = {"path": str(archive), "sha256": digest(archive), "members_verified": len(checksums)}
        receipt["page_errors"] = run("errors")
        if receipt["page_errors"].get("errors"):
            raise RuntimeError("The native browser reported JavaScript errors")
        receipt["baseline_source_words_sha256"] = canonical(baseline_raw["words"])
        receipt["source_unchanged"] = final_raw["media"]["sha256"] == digest(fixture)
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
                receipt.update(browser_closed=False, close_error=str(error))
        receipt["finished_at_utc"] = now()
        write(output / "receipt.json", receipt)
        print(json.dumps({key:value for key,value in receipt.items() if key != "commands"}, indent=2), flush=True)


if __name__ == "__main__":
    main()
