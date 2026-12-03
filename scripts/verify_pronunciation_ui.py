#!/usr/bin/env python3
"""Native UI proof on a newly imported, explicitly synthetic local fixture.

All mutations use visible controls or native file inputs in one owned browser.
HTTP/project reads are inspection only. Never restarts or stops the shared app.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen
import zipfile


ROOT = Path(__file__).resolve().parents[1]
FIXTURE_SHA = "a5dab37ef675ddba891eccb39cd04a35a826f09c103b1afd490dfe7dbd7afcd5"


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def canonical(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def write(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False)
        stream.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--session", default="magic-transcript-editor-pronunciation-ui")
    parser.add_argument("--output", type=Path, default=ROOT / "evidence/pronunciation-ui")
    parser.add_argument("--fixture", type=Path, default=ROOT / "evidence/pronunciation/en-us-150/fixture.wav")
    parser.add_argument("--resume-import", type=Path, help="Continue this verifier's own untranscribed import after a harness-only failure")
    parser.add_argument("--resume-saved", type=Path, help="Finish only native reopen from this verifier's checksummed saved-project receipt")
    args = parser.parse_args()
    if args.resume_import and args.resume_saved:
        parser.error("Choose only one continuation stage")
    origin = args.url.rstrip("/")
    parsed = urlparse(origin)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost") or parsed.path not in ("", "/"):
        parser.error("Use the running loopback editor origin")
    output = args.output.resolve()
    if output.exists():
        parser.error("Output must be new; existing evidence is never overwritten")
    fixture = args.fixture.resolve()
    if not fixture.is_file() or digest(fixture) != FIXTURE_SHA:
        parser.error("Use the pinned original synthetic US150 fixture")
    binary = shutil.which("agent-browser")
    chromium = shutil.which("chromium") or shutil.which("chromium-browser")
    if not binary or not chromium:
        parser.error("Existing agent-browser and Chromium are required; no install is performed")
    output.mkdir(parents=True)
    profile = output / "browser-profile"
    commands = []
    receipt = {"started_at_utc": now(), "scope": "Auxiliary synthetic generator-input correction/cut UI proof. Not the interview benchmark or a human pronunciation test.",
               "url": origin, "session": args.session, "profile": str(profile), "script_sha256": digest(__file__),
               "fixture": {"path": str(fixture), "sha256": FIXTURE_SHA}, "commands": commands, "checks": {}}
    project_id = None
    recording = False
    browser_open = False

    def run(*command, launch=False):
        argv = [binary, "--session", args.session, "--json"]
        if launch:
            argv += ["--profile", str(profile), "--executable-path", chromium]
        started = time.monotonic()
        result = subprocess.run(argv + list(command), capture_output=True, text=True, timeout=45)
        entry = {"at_utc": now(), "command": list(command), "exit_code": result.returncode,
                 "elapsed_seconds": time.monotonic() - started}
        commands.append(entry)
        try:
            payload = json.loads(result.stdout)
        except ValueError:
            entry["error"] = (result.stderr + result.stdout)[-3000:]
            raise RuntimeError("Browser did not return valid CLI JSON: " + entry["error"])
        if result.returncode or not payload.get("success"):
            entry["error"] = payload.get("error") or result.stderr[-3000:]
            raise RuntimeError(str(entry["error"]))
        return payload.get("data", {})

    def evaluate(expression):
        return run("eval", expression).get("result")

    def fetch_project():
        with urlopen(f"{origin}/api/projects/{project_id}", timeout=15) as response:
            return json.load(response)

    def raw_project():
        return json.loads((ROOT / "data/projects" / project_id / "project.json").read_text())

    def project_from_url():
        return parse_qs(urlparse(evaluate("location.href")).query)["project"][0]

    def wait_save(revision):
        started = time.monotonic()
        while time.monotonic() - started < 25:
            project = fetch_project()
            if project["revision"] == revision:
                run("wait", "--fn", "!document.getElementById('edit-dialog').open && !document.getElementById('save-status').classList.contains('saving')")
                return project
            time.sleep(.1)
        raise RuntimeError("Native edit revision did not match saved project")

    def wait_job(kind, timeout, submitted_after):
        start = time.monotonic()
        job = None
        while time.monotonic() - start < timeout:
            matches = []
            for path in (ROOT / "data/jobs").glob("*.json"):
                candidate = json.loads(path.read_text())
                if candidate["project_id"] == project_id and candidate["kind"] == kind and candidate["created_at"] >= submitted_after:
                    matches.append(candidate)
            if len(matches) > 1:
                raise RuntimeError("Unexpected duplicate submission from the owned UI")
            if matches:
                job = matches[0]["id"]
            if job:
                with urlopen(f"{origin}/api/jobs/{job}", timeout=15) as response:
                    status = json.load(response)
                if status["status"] in ("failed", "cancelled", "interrupted"):
                    raise RuntimeError(f"Owned {kind} task did not complete: {status}")
                if status["status"] == "complete":
                    run("wait", "--fn", "document.getElementById('job-panel').hidden && !document.getElementById('export-project').disabled")
                    return status
            time.sleep(2)
        raise RuntimeError(f"Timed out observing the owned {kind} task; shared server remains running")

    def export(label):
        revision = fetch_project()["revision"]
        submitted_after = now()
        run("click", "#export-project")
        job = wait_job("export", 90, submitted_after)
        view = fetch_project()
        directory = ROOT / "data/projects" / project_id / "exports"
        exported = []
        for path in sorted(directory.glob(f"cut-r{revision}*")):
            if path.is_file():
                target = output / f"{label}-{path.name}"
                shutil.copyfile(path, target)
                exported.append({"name": path.name, "path": str(target), "bytes": target.stat().st_size, "sha256": digest(target)})
        if not any(item["name"].endswith(".wav") for item in exported):
            raise RuntimeError("Actual audio export did not produce its WAV")
        write(output / f"{label}-export.json", {"project_id": project_id, "revision": revision, "job": job, "files": exported})
        return exported, view

    def native_reopen(portable, saved, expected_view, previous_id):
        nonlocal project_id, browser_open
        run("open", origin + "/", launch=True)
        browser_open = True
        run("set", "viewport", "1440", "1000")
        run("wait", "--fn", "!document.getElementById('import-media').disabled")
        run("click", "#open-project")
        run("click", "#dialog-fields > button.button.subtle")
        run("upload", "#project-input", str(portable))
        run("wait", "--fn", "!document.getElementById('editor').hidden && document.getElementById('player').readyState >= 2")
        project_id = project_from_url()
        reopened = fetch_project()
        reopened_raw = raw_project()
        if project_id == previous_id or reopened_raw["edits"] != saved["edits"] or reopened_raw["history"] != saved["history"]:
            raise RuntimeError("Native file input reopen did not preserve exact edits/history in a new project")
        if reopened["ranges"] != expected_view["ranges"] or reopened["duration"] != expected_view["duration"] or reopened["media"]["sha256"] != FIXTURE_SHA:
            raise RuntimeError("Portable reopen changed the source or media mapping")
        write(output / "05-reopened-project.json", reopened_raw)
        run("screenshot", str(output / "portable-reopened.png"))
        receipt["reopened_project_id"] = project_id
        receipt["checks"]["native_save_close_browser_portable_file_input_reopen"] = True
        receipt["page_errors"] = run("errors")
        if receipt["page_errors"].get("errors"):
            raise RuntimeError("Native browser reported JavaScript errors")

    try:
        with urlopen(origin + "/api/bootstrap", timeout=15) as response:
            bootstrap = json.load(response)
        if not bootstrap.get("runtime", {}).get("ready"):
            raise RuntimeError("Shared app does not have the verified local model ready")
        if args.resume_saved:
            prior = json.loads(args.resume_saved.read_text())
            needed = ("normal_native_file_input_new_project", "single_and_two_anchor_corrections_preserve_source_media",
                      "corrected_phrase_cut_and_undo_redo_undo", "actual_exported_audio_bytes_unchanged")
            if not all(prior.get("checks", {}).get(name) for name in needed):
                raise RuntimeError("Saved-stage continuation requires all earlier native invariant checks")
            portable = Path(prior["portable"]["path"])
            if digest(portable) != prior["portable"]["sha256"]:
                raise RuntimeError("Previously saved native project bytes changed")
            with zipfile.ZipFile(portable) as archive:
                saved = json.loads(archive.read("project.json"))
                for name, expected in json.loads(archive.read("checksums.json")).items():
                    if hashlib.sha256(archive.read(name)).hexdigest() != expected:
                        raise RuntimeError("Saved native project member checksum changed")
            if saved["media"]["sha256"] != FIXTURE_SHA or not saved["title"].startswith("AUX SYNTHETIC ONLY:"):
                raise RuntimeError("Refusing to reopen a different or unmarked source")
            project_id = prior["project_id"]
            expected_view = fetch_project()
            receipt.update(project_id=project_id, portable=prior["portable"], checks=prior["checks"].copy(),
                           prior_native_workflow_receipt={"path": str(args.resume_saved.resolve()), "sha256": digest(args.resume_saved)})
            args.session += "-portable-reopen"
            receipt["session"] = args.session
            native_reopen(portable, saved, expected_view, project_id)
            receipt["passed"] = True
            return
        resumed_import = None
        if args.resume_import:
            resumed_import = json.loads(args.resume_import.read_text())
            if not resumed_import.get("checks", {}).get("normal_native_file_input_new_project") or resumed_import.get("fixture", {}).get("sha256") != FIXTURE_SHA:
                raise RuntimeError("Resume must refer to this verifier's native synthetic import receipt")
            project_id = resumed_import["project_id"]
            receipt["resumed_native_import_receipt"] = {"path": str(args.resume_import.resolve()), "sha256": digest(args.resume_import)}
        run("open", origin + (f"/?project={project_id}" if resumed_import else "/"), launch=True)
        browser_open = True
        run("set", "viewport", "1440", "1000")
        run("snapshot", "-i")
        if not resumed_import:
            run("click", "#import-media")
            run("upload", "#media-input", str(fixture))
        run("wait", "--fn", "!document.getElementById('editor').hidden && document.getElementById('player').readyState >= 2")
        project_id = project_from_url()
        imported = fetch_project()
        if imported["media"]["sha256"] != FIXTURE_SHA or imported["words"]:
            raise RuntimeError("Native import did not create a new untranscribed copy of the pinned synthetic source")
        receipt["project_id"] = project_id
        receipt["checks"]["normal_native_file_input_new_project"] = True
        if not resumed_import:
            run("click", "#rename-project")
            run("fill", "#dialog-fields input", "AUX SYNTHETIC ONLY: generator-input correction test")
            run("click", "#dialog-submit")
            wait_save(imported["revision"] + 1)
        elif not imported["title"].startswith("AUX SYNTHETIC ONLY:"):
            raise RuntimeError("Refusing to resume an unmarked project")
        write(output / "01-import.json", {"project_id": project_id, "source_sha256": FIXTURE_SHA, "scope": receipt["scope"]})
        print(json.dumps({"stage": "native import complete; starting actual app recognition", "project_id": project_id, "at_utc": now()}), flush=True)
        submitted_after = now()
        run("click", "#transcribe-project")
        receipt["transcription_job"] = wait_job("transcribe", 360, submitted_after)
        before = fetch_project()
        raw_before = raw_project()
        write(output / "02-actual-app-transcript.json", raw_before)
        single = [word for word in before["words"] if word["text"].strip('".,').casefold() == "autopolis" and 27 < word["start"] < 32]
        pair = [(a, b) for a, b in zip(before["words"], before["words"][1:])
                if a["text"].strip('".,').casefold() == "nicole" and b["text"].strip('".,').casefold() == "vanilov" and 11 < a["start"] < 14]
        if len(single) != 1 or len(pair) != 1:
            raise RuntimeError("Actual app recognition differs from the proposed synthetic correction candidates; no artificial error will be seeded")
        single, pair = single[0], pair[0]
        receipt["actual_candidates"] = {"single": single, "pair": list(pair)}
        immutable = {"words_sha256": canonical(raw_before["words"]), "source_sha256": raw_before["media"]["sha256"],
                     "ranges": before["ranges"], "duration": before["duration"], "cuts": raw_before["edits"]["cuts"]}
        baseline_files, _ = export("baseline")
        run("record", "start", str(output / "native-correction-cut-undo.mp4"), "--fps", "10", "--cursor")
        recording = True
        run("screenshot", str(output / "before-correction.png"))
        run("click", f'[data-word-id="{single["id"]}"]')
        receipt["single_word_seek"] = evaluate("({position:document.getElementById('player').currentTime,selected:[...document.querySelectorAll('.word.selected')].map(n=>Number(n.dataset.wordId))})")
        run("click", "#correct-text")
        run("fill", "#dialog-fields textarea", "Audapolis")
        run("click", "#dialog-submit")
        after_single = wait_save(before["revision"] + 1)
        after_single_raw = raw_project()
        write(output / "02a-single-corrected-project.json", after_single_raw)
        run("click", f'[data-word-id="{pair[0]["id"]}"]')
        run("press", "Shift+ArrowRight")
        selected = evaluate("[...document.querySelectorAll('.word.selected')].map(n=>Number(n.dataset.wordId))")
        if selected != [pair[0]["id"], pair[1]["id"]]:
            raise RuntimeError("Native keyboard selection did not select both actual source anchors")
        run("click", "#correct-text")
        run("fill", "#dialog-fields textarea", "Nikola Danaylov")
        run("click", "#dialog-submit")
        corrected = wait_save(after_single["revision"] + 1)
        corrected_raw = raw_project()
        for view, raw in ((after_single, after_single_raw), (corrected, corrected_raw)):
            if view["ranges"] != immutable["ranges"] or view["duration"] != immutable["duration"] or view["cuts"] != immutable["cuts"]:
                raise RuntimeError("Text correction changed the media edit")
            if canonical(raw["words"]) != immutable["words_sha256"] or raw["media"]["sha256"] != FIXTURE_SHA:
                raise RuntimeError("Text correction changed original words or source metadata")
        if canonical(corrected_raw["words"]) != immutable["words_sha256"] or corrected_raw["media"]["sha256"] != FIXTURE_SHA:
            raise RuntimeError("A text correction mutated immutable recognized words or source metadata")
        source_copy = ROOT / "data/projects" / project_id / corrected_raw["media"]["file"]
        if digest(source_copy) != FIXTURE_SHA:
            raise RuntimeError("The imported source audio bytes changed")
        receipt["checks"]["single_and_two_anchor_corrections_preserve_source_media"] = True
        write(output / "03-corrected-project.json", corrected_raw)
        run("screenshot", str(output / "after-correction.png"))
        run("click", f'[data-word-id="{pair[0]["id"]}"]')
        selected = evaluate("[...document.querySelectorAll('.word.selected')].map(n=>Number(n.dataset.wordId))")
        if selected != [pair[0]["id"], pair[1]["id"]]:
            raise RuntimeError("Clicking the corrected phrase did not select its full source anchor group")
        run("click", "#cut-selection")
        cut = wait_save(corrected["revision"] + 1)
        ids = {pair[0]["id"], pair[1]["id"]}
        if {word["id"] for word in cut["words"] if word["cut"]} != ids or not cut["duration"] < corrected["duration"]:
            raise RuntimeError("Cutting the corrected phrase did not remove both source anchors from media")
        write(output / "04-cut-view.json", cut)
        run("screenshot", str(output / "corrected-phrase-cut.png"))
        for control, expected_cut in (("#undo-edit", False), ("#redo-edit", True), ("#undo-edit", False)):
            revision = fetch_project()["revision"]
            run("click", control)
            current = wait_save(revision + 1)
            if bool(current["cuts"]) != expected_cut:
                raise RuntimeError("Native undo/redo did not restore the expected media cut state")
        final = fetch_project()
        final_raw = raw_project()
        if final_raw["edits"] != corrected_raw["edits"] or final["ranges"] != immutable["ranges"] or final["duration"] != immutable["duration"]:
            raise RuntimeError("Undo/redo/undo failed to restore the correction-only edit state")
        receipt["checks"]["corrected_phrase_cut_and_undo_redo_undo"] = True
        final_files, final = export("corrected-restored")
        baseline_wav = next(row for row in baseline_files if row["name"].endswith(".wav"))
        final_wav = next(row for row in final_files if row["name"].endswith(".wav"))
        if baseline_wav["sha256"] != final_wav["sha256"]:
            raise RuntimeError("Correction and restored cuts changed the actual exported WAV bytes")
        receipt["checks"]["actual_exported_audio_bytes_unchanged"] = True
        srt = Path(next(row["path"] for row in final_files if row["name"].endswith(".srt"))).read_text()
        if "Audapolis" not in srt or "Nikola Danaylov" not in " ".join(srt.split()):
            raise RuntimeError("Actual exported captions did not include both corrected spellings")
        portable = output / "aux-synthetic-corrected.mhte"
        run("download", "#save-project", str(portable))
        with zipfile.ZipFile(portable) as archive:
            checksums = json.loads(archive.read("checksums.json"))
            for name, expected in checksums.items():
                if hashlib.sha256(archive.read(name)).hexdigest() != expected:
                    raise RuntimeError("Native portable project checksum failed")
            saved = json.loads(archive.read("project.json"))
        if saved["edits"] != final_raw["edits"] or saved["history"] != final_raw["history"]:
            raise RuntimeError("Native Save did not include the exact edit state and undo/redo history")
        receipt["portable"] = {"path": str(portable), "bytes": portable.stat().st_size, "sha256": digest(portable)}
        run("record", "stop")
        recording = False
        run("close")
        browser_open = False
        args.session += "-portable-reopen"
        receipt["reopen_browser_session"] = args.session
        native_reopen(portable, saved, final, project_id)
        receipt["passed"] = True
    except BaseException as error:
        receipt["passed"] = False
        receipt["error"] = str(error)
        raise
    finally:
        if recording:
            try:
                run("record", "stop")
            except Exception as error:
                receipt["record_stop_error"] = str(error)
        if browser_open:
            try:
                run("close")
                receipt["browser_closed"] = True
            except Exception as error:
                receipt["browser_closed"] = False
                receipt["close_error"] = str(error)
        receipt["finished_at_utc"] = now()
        write(output / "receipt.json", receipt)
        print(json.dumps({key: value for key, value in receipt.items() if key != "commands"}, indent=2), flush=True)


if __name__ == "__main__":
    main()
