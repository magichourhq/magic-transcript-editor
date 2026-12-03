#!/usr/bin/env python3
"""Apply the documented five-minute amendment through native browser controls.

Reads HTTP/files only for verification. Every project mutation uses the editor
UI. Requires the untouched r21 benchmark; refuses to manufacture transcript
errors, overwrite evidence or silently continue a partial run.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import time
from urllib.request import urlopen
import zipfile


ROOT = Path(__file__).resolve().parents[1]
PROJECT = "bef20b29eb544d18"
SOURCE_SHA = "e0f2f50065a8cbd9dfd3560bfb9f28443a030f1b249e2a3897c8edaf24f4565f"
EXPECTED = [(4.84, 11.48), (11.52, 121.68), (600, 689.2), (1199.4, 1294)]


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    with Path(path).open("rb") as stream:
        value = hashlib.file_digest(stream, "sha256").hexdigest()
    return value


def canonical(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--output", type=Path, default=ROOT / "evidence/amended-cut-ui")
    args = parser.parse_args()
    origin = args.url.rstrip("/")
    if origin != "http://127.0.0.1:8765":
        parser.error("This pinned benchmark uses the already running loopback editor")
    output = args.output.resolve()
    if output.exists():
        parser.error("Existing evidence must not be overwritten")
    browser = shutil.which("agent-browser")
    chromium = shutil.which("chromium") or shutil.which("chromium-browser")
    if not browser or not chromium:
        parser.error("Use the existing agent-browser and Chromium installation")
    output.mkdir(parents=True)
    profile = output / "browser-profile"
    session = "magic-transcript-editor-amended-cut"
    receipt = {"started_at_utc": now(), "project_id": PROJECT, "script_sha256": digest(__file__),
               "app_sha256": digest(ROOT / "magic_transcript_editor/static/app.js"),
               "method": "Native browser clicks, keyboard selection, form controls and download; HTTP/files are read-only verification.",
               "editorial_limit": "Text-based amendment; reference-supported their-to-the correction; bounded inferred speakers. No human listening or Descript comparison.",
               "commands": [], "checks": {}, "session": session, "profile": str(profile)}
    opened = recording = False

    def write(name, value):
        with (output / name).open("x", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, ensure_ascii=False)
            stream.write("\n")

    def run(*command, launch=False):
        argv = [browser, "--session", session, "--json"]
        if launch:
            argv += ["--profile", str(profile), "--executable-path", chromium]
        start = time.monotonic()
        result = subprocess.run(argv + list(command), capture_output=True, text=True, timeout=60)
        item = {"at_utc": now(), "command": list(command), "seconds": time.monotonic() - start, "exit_code": result.returncode}
        receipt["commands"].append(item)
        try:
            payload = json.loads(result.stdout)
        except ValueError:
            raise RuntimeError((result.stdout + result.stderr)[-3000:])
        if result.returncode or not payload.get("success"):
            item["error"] = payload.get("error") or result.stderr[-3000:]
            raise RuntimeError(str(item["error"]))
        return payload.get("data", {})

    def evaluate(expression):
        return run("eval", expression).get("result")

    def view():
        with urlopen(f"{origin}/api/projects/{PROJECT}", timeout=15) as response:
            return json.load(response)

    def raw():
        return json.loads((ROOT / "data/projects" / PROJECT / "project.json").read_text())

    def wait_save(revision):
        run("wait", "--fn", "!document.getElementById('save-status').classList.contains('saving') && !document.getElementById('edit-dialog').open")
        current = view()
        if current["revision"] != revision:
            raise RuntimeError(f"Expected saved revision {revision}, got {current['revision']}")
        return current

    def action(control, revision):
        run("click", control)
        return wait_save(revision + 1)

    def select(first, last):
        run("click", f'[data-word-id="{first}"]')
        if last > first:
            run("focus", f'[data-word-id="{last-1}"]')
            run("press", "Shift+ArrowRight")
        ids = evaluate("[...document.querySelectorAll('.word.selected')].map(n=>Number(n.dataset.wordId))")
        if ids != list(range(first, last + 1)):
            raise RuntimeError("Visible keyboard word selection did not match expected original anchors")

    def ranges(current):
        return [(r["source_start"], r["source_end"]) for r in current["ranges"]]

    def wait_job(kind, after, timeout=120):
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            matches = [j for path in (ROOT / "data/jobs").glob("*.json")
                       if (j := json.loads(path.read_text()))["project_id"] == PROJECT and j["kind"] == kind and j["created_at"] >= after]
            if len(matches) > 1:
                raise RuntimeError("Unexpected duplicate task submission")
            if matches:
                job = matches[0]
                if job["status"] in ("failed", "cancelled", "interrupted"):
                    raise RuntimeError(f"Actual {kind} task failed: {job}")
                if job["status"] == "complete":
                    run("wait", "--fn", "document.getElementById('job-panel').hidden && !document.getElementById('export-project').disabled")
                    return job
            time.sleep(.5)
        raise RuntimeError("Local task did not finish within the bounded observation")

    try:
        before, original = view(), raw()
        if before["revision"] != 21 or len(before["words"]) != 4239 or before["media"]["sha256"] != SOURCE_SHA:
            raise RuntimeError("The benchmark is no longer at its pinned r21 input")
        if original["edits"]["corrections"] or original["edits"]["assignments"] or before["words"][3101]["text"] != "their":
            raise RuntimeError("The actual correction candidate or speaker baseline changed")
        if digest(ROOT / "data/projects" / PROJECT / original["media"]["file"]) != SOURCE_SHA:
            raise RuntimeError("Imported source bytes differ from frozen interview")
        write("before-project-r21.json", original)
        write("before-view-r21.json", before)
        immutable_words = canonical(original["words"])
        run("open", f"{origin}/?project={PROJECT}", launch=True)
        opened = True
        run("set", "viewport", "1440", "1000")
        run("wait", "--fn", "!document.getElementById('editor').hidden && document.getElementById('player').readyState >= 2 && !document.getElementById('player').seeking")
        run("record", "start", str(output / "native-amended-workflow.mp4"), "--fps", "10", "--cursor")
        recording = True
        run("screenshot", str(output / "01-before.png"))
        select(0, 0)
        run("press", "Control+a")
        if evaluate("document.querySelectorAll('.word.selected').length") != 4239:
            raise RuntimeError("Select all did not include the complete transcript")
        current = action("#restore-selection", before["revision"])
        if current["cuts"] or current["duration"] != 1800:
            raise RuntimeError("Restoring rough cuts did not recover the source")
        for first, last in [(0, 11), (28, 28), (270, 1426), (1613, 2894), (3113, 4238)]:
            select(first, last)
            current = action("#cut-selection", current["revision"])
        separator = next(c for c in current["cuts"] if c["word_ids"] == [28])
        run("click", f'[data-cut-id="{separator["id"]}"] button:nth-child(2)')
        run("fill", "#dialog-input-0", "11.48")
        run("fill", "#dialog-input-1", "11.52")
        if not evaluate("document.getElementById('dialog-submit').disabled"):
            raise RuntimeError("Boundary was applicable before the required join preview")
        after = now()
        run("click", "#dialog-fields .dialog-extra-actions button")
        receipt["boundary_preview_job"] = wait_job("preview", after)
        run("wait", "--fn", "document.querySelector('#boundary-join video')?.readyState >= 2")
        run("focus", "#boundary-join video")
        run("press", "Space")
        run("wait", "--fn", "document.querySelector('#boundary-join video').currentTime > .15 && !document.getElementById('dialog-submit').disabled")
        receipt["native_proposed_join_playback"] = evaluate("(()=>{const v=document.querySelector('#boundary-join video');return {time:v.currentTime,ready:v.readyState,paused:v.paused,width:v.videoWidth,height:v.videoHeight}})()")
        run("screenshot", str(output / "02-boundary-preview.png"))
        current = action("#dialog-submit", current["revision"])
        if ranges(current) != EXPECTED or abs(current["duration"] - 300.6) > .0001:
            raise RuntimeError(f"Actual boundary amendment differs: {ranges(current)}")
        receipt["checks"]["native_word_cuts_and_played_boundary_amendment"] = True
        write("amended-media-view.json", current)
        correction_before = raw()["edits"]
        select(3101, 3101)
        run("click", "#correct-text")
        run("fill", "#dialog-fields textarea", "the")
        current = action("#dialog-submit", current["revision"])
        corrected = raw()
        if corrected["edits"]["cuts"] != correction_before["cuts"] or ranges(current) != EXPECTED or canonical(corrected["words"]) != immutable_words:
            raise RuntimeError("Text correction changed media cuts or original recognized words")
        receipt["correction"] = {"word_id": 3101, "source_start": 1289.26, "source_end": 1289.56,
                                 "original": "their", "displayed": "the", "basis": "Contemporary secondary quotation linked in docs/recognition-review.md; not human-auditioned ground truth.",
                                 "revision": current["revision"]}
        receipt["checks"]["text_correction_preserves_media"] = True
        for first, last, speaker in [(12, 27, "s2"), (29, 43, "s3")]:
            select(first, last)
            run("select", "#assign-speaker", speaker)
            current = wait_save(current["revision"] + 1)
        receipt["speaker_assignments"] = {"basis": "Bounded inferred labels from question/answer text and sampled source pictures; not automatic or voice-confirmed.",
                                          "s2": list(range(12, 28)), "s3": list(range(29, 44))}
        before_restore = raw()["edits"]
        candidates = [w["id"] for w in current["words"] if w["end"] > 30 and w["start"] < 33]
        select(candidates[0], candidates[-1])
        current = action("#cut-selection", current["revision"])
        mistaken = current["cuts"]
        if current["duration"] >= 300.6:
            raise RuntimeError("The mistaken word cut did not remove actual media")
        for control in ["#undo-edit", "#redo-edit", "#undo-edit"]:
            current = action(control, current["revision"])
        if raw()["edits"] != before_restore or ranges(current) != EXPECTED:
            raise RuntimeError("Cut/undo/redo/undo did not restore the exact prior edit state")
        receipt["restored_mistake"] = {"word_ids": candidates, "temporary_cuts": mistaken, "final_revision": current["revision"]}
        receipt["checks"]["mistaken_cut_undo_redo_undo_exact"] = True
        run("click", "#captions-tab")
        cue = current["caption_cues"][0]
        text = cue["text"][0].upper() + cue["text"][1:]
        run("fill", ".caption-row:first-child textarea", text)
        current = action(".caption-row:first-child .save-caption", current["revision"])
        if ranges(current) != EXPECTED or current["caption_cues"][0]["text"] != text:
            raise RuntimeError("Editable caption did not save independently")
        receipt["checks"]["editable_caption_preserves_media"] = True
        run("screenshot", str(output / "03-caption-edit.png"))
        run("click", "#transcript-tab")
        run("click", "#mode-edit")
        select(12, 12)
        run("screenshot", str(output / "04-final-edit.png"))
        after = now()
        run("click", "#export-project")
        receipt["export_job"] = wait_job("export", after)
        final = raw()
        write("final-project.json", final)
        write("final-view.json", view())
        if canonical(final["words"]) != immutable_words or digest(ROOT / "data/projects" / PROJECT / final["media"]["file"]) != SOURCE_SHA:
            raise RuntimeError("Final workflow mutated immutable recognition or source bytes")
        portable = output / "magic-transcript-editor-five-minute.mhte"
        run("download", "#save-project", str(portable))
        with zipfile.ZipFile(portable) as archive:
            sums = json.loads(archive.read("checksums.json"))
            for name, expected in sums.items():
                if hashlib.sha256(archive.read(name)).hexdigest() != expected:
                    raise RuntimeError("Saved native project member checksum failed")
            saved = json.loads(archive.read("project.json"))
        if saved["edits"] != final["edits"] or saved["history"] != final["history"]:
            raise RuntimeError("Native Save omitted edits or undo/redo history")
        receipt["portable"] = {"path": str(portable), "bytes": portable.stat().st_size, "sha256": digest(portable), "verified_members": len(sums)}
        receipt["final_revision"] = final["revision"]
        receipt["duration"] = current["duration"]
        receipt["ranges"] = EXPECTED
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
        if opened:
            try:
                run("close")
                receipt["browser_closed"] = True
            except Exception as error:
                receipt["browser_close_error"] = str(error)
        receipt["finished_at_utc"] = now()
        write("receipt.json", receipt)
        print(json.dumps({key: value for key, value in receipt.items() if key != "commands"}, indent=2), flush=True)


if __name__ == "__main__":
    main()
