#!/usr/bin/env python3
"""Observe a complete current edit or original source at real 1x.

This read-only check never transcribes, exports, edits a project, or changes a
shared browser. It needs the existing agent-browser and Chromium installations.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import time
from urllib.parse import urlparse
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]


def initial_source_position(mode, ranges):
    """A removed prefix is already reconciled in paused current-edit preview."""
    return 0.0 if mode == "source" else float(ranges[0]["source_start"])


def native_seek_pairs(events):
    """Pair actual player events, keeping target and completion evidence."""
    pending, pairs = {}, []
    for event in events:
        seek_id = event.get("seekId")
        if seek_id is None or not event.get("nativeEventTrusted") or not event.get("eventTargetIsPlayer"):
            continue
        if event["type"] == "seeking":
            pending[seek_id] = event
        elif event["type"] == "seeked" and seek_id in pending:
            started = pending.pop(seek_id)
            if event["ms"] >= started["ms"]:
                pairs.append({"seeking": started, "seeked": event,
                              "duration_ms": event["ms"] - started["ms"]})
    return pairs


def expected_join_observations(ranges, events):
    """A tiny cut needs a native seek to its target, not a large timer delta."""
    pairs, expected = native_seek_pairs(events), []
    for index, (left, right) in enumerate(zip(ranges, ranges[1:]), 1):
        gap = float(right["source_start"]) - float(left["source_end"])
        # Resolve a 40 ms cut independently of either edge; normal media event
        # targets are captured at the assigned currentTime, before playback.
        tolerance = min(0.015, gap / 4) if gap > 0 else 0.0001
        completion_advance = 0.1
        matching = [pair for pair in pairs
                    if abs(pair["seeking"]["source"] - right["source_start"]) <= tolerance
                    and abs(pair["seeking"].get("seekTargetSource", -1) - right["source_start"]) <= tolerance
                    and abs(pair["seeked"].get("seekTargetSource", -1) - right["source_start"]) <= tolerance
                    and -tolerance <= pair["seeked"]["source"] - right["source_start"] <= completion_advance]
        expected.append({"join": index, "source_end": left["source_end"],
                         "source_start": right["source_start"], "cut_gap_seconds": gap,
                         "native_target_tolerance_seconds": tolerance,
                         "native_completion_advance_tolerance_seconds": completion_advance,
                         "observed": matching})
    return expected


INSTRUMENTATION = r'''(() => {
  const p=document.getElementById('player');
  const ranges=RANGES;
  const x=window.__nativeEditProof={ranges,samples:[],events:[],frames:[],errors:[],start:performance.now(),startedAt:new Date().toISOString(),stopped:false,seekSequence:0,activeSeek:null};
  function mapped(t) {for(let i=0;i<ranges.length;i++){const r=ranges[i];if(t<r.source_start)return {edited:r.edit_start,range:-1};if(t<=r.source_end)return {edited:r.edit_start+Math.max(0,t-r.source_start),range:i};}return {edited:ranges.at(-1).edit_end,range:-1};}
  function snap(){const m=mapped(p.currentTime);const q=p.getVideoPlaybackQuality?.();return {ms:performance.now()-x.start,source:p.currentTime,edited:m.edited,range:m.range,paused:p.paused,seeking:p.seeking,ready:p.readyState,rate:p.playbackRate,totalFrames:q?.totalVideoFrames??null,droppedFrames:q?.droppedVideoFrames??null,editLabel:document.getElementById('edit-position').textContent,sourceLabel:document.getElementById('source-position').textContent};}
  x.listeners=[];
  for(const type of ['play','pause','seeking','seeked','waiting','stalled','error','ratechange','ended']){
    const listener=event=>{
      if(type==='seeking')x.activeSeek={id:++x.seekSequence,source:p.currentTime};
      const seek=(type==='seeking'||type==='seeked')?x.activeSeek:null;
      x.events.push({type,...snap(),nativeEventTrusted:event.isTrusted,eventTargetIsPlayer:event.target===p,seekId:seek?.id??null,seekTargetSource:seek?.source??null});
      if(type==='seeked')x.activeSeek=null;
    };
    p.addEventListener(type,listener);x.listeners.push([type,listener]);
  }
  x.onError=e=>x.errors.push({message:e.message,filename:e.filename,lineno:e.lineno});addEventListener('error',x.onError);
  x.onReject=e=>x.errors.push({message:String(e.reason)});addEventListener('unhandledrejection',x.onReject);
  x.interval=setInterval(()=>x.samples.push(snap()),100);x.samples.push(snap());
  if(p.requestVideoFrameCallback){const each=(now,m)=>{if(x.stopped)return;const map=mapped(m.mediaTime);x.frames.push({ms:now-x.start,source:m.mediaTime,edited:map.edited,range:map.range,presentedFrames:m.presentedFrames});x.frameRequest=p.requestVideoFrameCallback(each);};x.frameRequest=p.requestVideoFrameCallback(each);}
  x.finish=()=>{x.stopped=true;clearInterval(x.interval);if(x.frameRequest)p.cancelVideoFrameCallback?.(x.frameRequest);x.samples.push(snap());for(const [type,listener] of x.listeners)p.removeEventListener(type,listener);removeEventListener('error',x.onError);removeEventListener('unhandledrejection',x.onReject);return {ranges:x.ranges,samples:x.samples,events:x.events,nativeSeekEvents:x.events.filter(event=>event.type==='seeking'||event.type==='seeked'),frames:x.frames,errors:x.errors,startedAt:x.startedAt,finishedAt:new Date().toISOString(),elapsedMs:performance.now()-x.start};};
  return snap();
})()'''


def build_instrumentation(ranges):
    return INSTRUMENTATION.replace("RANGES", json.dumps(ranges, separators=(",", ":")))


def utc():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def owned_processes(profile):
    matches = []
    wanted = f"--user-data-dir={profile}"
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            # Snap Chromium rewrites cmdline as a single space-separated argv
            # entry. Tokenize that representation before matching the exact
            # owned profile, and reject diagnostics or other executables.
            raw = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
            args = shlex.split(raw)
            if args and Path(args[0]).name in ("chrome", "chromium", "chromium-browser") and wanted in args:
                matches.append({"pid": int(entry.name), "uid": entry.stat().st_uid,
                                "start_ticks": (entry / "stat").read_text().split()[21]})
        except (OSError, IndexError, ValueError):
            pass
    return matches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--project", default="bef20b29eb544d18")
    parser.add_argument("--mode", choices=("edit", "source"), default="edit",
                        help="Play the current edit, or the entire original source at real 1x.")
    parser.add_argument("--session", default="magic-native-edit-playback")
    parser.add_argument("--evidence", type=Path, default=ROOT / "evidence/native-edit-playback")
    args = parser.parse_args()
    origin = args.url.rstrip("/")
    parsed = urlparse(origin)
    if parsed.scheme != "http" or parsed.hostname not in ("localhost", "127.0.0.1") or parsed.path not in ("", "/"):
        parser.error("Only an existing loopback editor is supported.")
    if not args.project.isalnum():
        parser.error("Use a native project ID.")
    binary = shutil.which("agent-browser")
    chromium = shutil.which("chromium") or shutil.which("chromium-browser")
    if not binary or not chromium:
        parser.error("Existing agent-browser and Chromium are required; nothing is installed.")
    out = args.evidence.resolve()
    out.mkdir(parents=True, exist_ok=True)
    profile = out / "browser-profile"
    if profile.exists():
        parser.error("Use a new evidence directory so the browser profile is isolated.")
    config = out / "browser-config.json"
    config.write_text(json.dumps({"plugins": [], "headed": False}) + "\n")
    project_file = ROOT / "data/projects" / args.project / "project.json"
    if not project_file.is_file():
        parser.error("The native project file must exist in this checkout.")
    receipt = {"started_at_utc": utc(), "script_sha256": sha(Path(__file__).resolve()),
               "url": origin, "project_id": args.project,
               "session": args.session, "checks": {}, "commands": [],
               "limitations": ["No listening, voice identity, recognition accuracy, semantic edit quality, or lip-sync judgment.",
                               "Playback skips source cuts; exported frame accuracy is a separate check.",
                               "Timer and frame callbacks are measurements, not human review of every frame.",
                               "Each cut join requires paired trusted native seek events; large sampled jumps are diagnostic only."]}
    receipt["project_sha256_before"] = sha(project_file)
    launched = False
    env = dict(os.environ, AGENT_BROWSER_PLUGINS="[]")

    def browser(*command, launch=False):
        # Keep the launch configuration identical on every command. Otherwise
        # this agent-browser version can relaunch a temporary default profile.
        cmd = [binary, "--session", args.session, "--namespace", args.session,
               "--json", "--config", str(config), "--profile", str(profile),
               "--executable-path", chromium]
        result = subprocess.run(cmd + list(command), capture_output=True, text=True,
                                timeout=45, check=False, env=env)
        receipt["commands"].append({"command": command[0], "exit_code": result.returncode,
                                    "at_utc": utc()})
        if result.returncode:
            raise RuntimeError((result.stderr or result.stdout)[-3000:])
        payload = json.loads(result.stdout)
        if not payload.get("success"):
            raise RuntimeError(f"agent-browser {command[0]} failed: {payload.get('error')}")
        return payload.get("data", {})

    def evaluate(js):
        return browser("eval", js).get("result")

    def save_json(name, value):
        (out / name).write_text(json.dumps(value, indent=2) + "\n")

    try:
        with urlopen(origin + "/api/projects/" + args.project, timeout=10) as response:
            project = json.load(response)
        duration = float(project["media"]["duration"] if args.mode == "source" else project["duration"])
        ranges = ([{"source_start": 0, "source_end": duration, "edit_start": 0, "edit_end": duration}]
                  if args.mode == "source" else project["ranges"])
        maximum = 3600 if args.mode == "source" else 600
        if not ranges or not 5 <= duration <= maximum:
            raise RuntimeError(f"Use an existing 5–{maximum} second {args.mode} for this bounded real-time check.")
        receipt.update(mode=args.mode, revision=project["revision"], duration_seconds=duration, ranges=ranges)
        if args.mode == "source":
            receipt["limitations"].append("Source-mode mapped times refer to the full source, while visible edited labels remain the project's edit clock.")
        receipt["served_code_sha256"] = {}
        for name in ("app.js", "styles.css", "index.html"):
            route = "/" if name == "index.html" else "/static/" + name
            with urlopen(origin + route, timeout=10) as response:
                receipt["served_code_sha256"][name] = hashlib.sha256(response.read()).hexdigest()
        browser("open", origin + "/?project=" + args.project, launch=True)
        launched = True
        browser("set", "viewport", "1440", "1000")
        browser("wait", "--fn", '!document.getElementById("editor").hidden && document.getElementById("player").readyState >= 2')
        receipt["owned_browser_processes"] = owned_processes(profile)
        if not receipt["owned_browser_processes"]:
            raise RuntimeError("Could not establish ownership of the isolated browser profile.")
        browser("click", "#mode-" + args.mode)
        if args.mode == "source":
            # Mode changes preserve the current playhead. Use the real source
            # scrubber to include a removed prefix in a full-source run.
            browser("focus", "#seek-range")
            browser("press", "Home")
        initial_source = initial_source_position(args.mode, ranges)
        receipt["expected_initial_source_seconds"] = initial_source
        initial_ready_js = ('(()=>{const p=document.getElementById("player");return p.paused && !p.seeking && p.readyState>=2 && Math.abs(p.currentTime-'
                            + json.dumps(initial_source) + ')<=0.05;})()')
        browser("wait", "--fn", initial_ready_js)
        initial = evaluate('({t:player.currentTime,rate:player.playbackRate,paused:player.paused,seeking:player.seeking,ready:player.readyState,videoWidth:player.videoWidth,duration:player.duration,mode:document.getElementById("mode-' + args.mode + '").getAttribute("aria-pressed")})')
        receipt["initial_player"] = initial
        if abs(initial["t"] - initial_source) > 0.05 or not initial["paused"] or initial["seeking"] or initial["ready"] < 2 or initial["rate"] != 1 or initial["mode"] != "true" or not initial["videoWidth"]:
            raise RuntimeError("Fresh paused playback did not start at its expected source position at real 1x with decoded video.")
        browser("screenshot", str(out / "beginning.png"))
        instrument = build_instrumentation(ranges)
        evaluate(instrument)
        browser("wait", "--fn", initial_ready_js)
        click_wall = time.monotonic()
        receipt["play_clicked_at_utc"] = utc()
        browser("click", "#play-pause")
        print(json.dumps({"stage": "playing", "at_utc": utc(), "duration": duration}), flush=True)
        screenshot_ranges = {0}
        last_progress = 0
        while time.monotonic() - click_wall < duration + 45:
            progress = evaluate('(()=>{const x=window.__nativeEditProof;const p=document.getElementById("player");return {source:p.currentTime,paused:p.paused,seeking:p.seeking,rate:p.playbackRate,samples:x.samples.length,last:x.samples.at(-1),frames:x.frames.length,errors:x.errors};})()')
            elapsed = time.monotonic() - click_wall
            if progress["rate"] != 1 or progress["errors"]:
                raise RuntimeError("Playback changed speed or produced a JavaScript error.")
            idx = progress["last"]["range"]
            if idx > 0 and idx not in screenshot_ranges:
                browser("screenshot", str(out / f"after-join-{idx}.png"))
                screenshot_ranges.add(idx)
            if elapsed - last_progress >= 30:
                print(json.dumps({"stage": "progress", "elapsed_seconds": round(elapsed, 3),
                                  "source": progress["source"], "frames": progress["frames"]}), flush=True)
                last_progress = elapsed
            if progress["paused"] and elapsed > 1:
                if progress["source"] < ranges[-1]["source_end"] - 0.1:
                    raise RuntimeError("Playback paused before reaching the retained ending.")
                break
            time.sleep(1)
        else:
            raise RuntimeError("The bounded full-playback deadline elapsed without the retained ending pause.")
        receipt["controller_elapsed_seconds"] = time.monotonic() - click_wall
        browser("screenshot", str(out / "ending.png"))
        observations = evaluate("window.__nativeEditProof.finish()")
        save_json("observations.json", observations)
        samples = observations["samples"]
        frames = observations["frames"]
        playing = [s for s in samples if not s["paused"]]
        jumps = []
        for left, right in zip(samples, samples[1:]):
            if right["source"] - left["source"] > 1:
                jumps.append({"before": left, "after": right})
        expected = expected_join_observations(ranges, observations["events"])
        negative = [s for s in samples if s["edited"] < -0.0001]
        backward = [{"before": a, "after": b} for a, b in zip(samples, samples[1:]) if b["edited"] < a["edited"] - 0.02]
        frame_gaps = [f for f in frames if f["range"] == -1]
        end = samples[-1]
        play_events = [e for e in observations["events"] if e["type"] == "play"]
        pause_events = [e for e in observations["events"] if e["type"] == "pause"]
        active_elapsed = (pause_events[-1]["ms"] - play_events[0]["ms"]) / 1000 if play_events and pause_events else None
        first_ms = play_events[0]["ms"] if play_events else 0
        drifts = [(s["ms"] - first_ms) / 1000 - s["edited"] for s in playing]
        receipt["measurements"] = {
            "sample_count": len(samples), "decoded_frame_callbacks": len(frames),
            "frames_per_retained_range": [sum(f["range"] == i for f in frames) for i in range(len(ranges))],
            "decoded_frames_in_cut_gaps": len(frame_gaps), "gap_frame_examples": frame_gaps[:20],
            "expected_source_jumps": expected, "all_sampled_source_jumps": jumps,
            "native_seek_events": observations["nativeSeekEvents"],
            "native_seek_pairs": native_seek_pairs(observations["events"]),
            "negative_edited_samples": len(negative), "backward_edited_samples": backward,
            "maximum_timer_interval_seconds": max((b["ms"] - a["ms"]) / 1000 for a, b in zip(samples, samples[1:])),
            "active_playback_wall_seconds": active_elapsed,
            "wall_minus_edited_seconds_min": min(drifts) if drifts else None,
            "wall_minus_edited_seconds_max": max(drifts) if drifts else None,
            "final_player": end, "events": observations["events"],
        }
        receipt["browser_errors"] = browser("errors")
        receipt["checks"] = {
            "real_one_times_playback": all(s["rate"] == 1 for s in samples),
            "all_expected_source_jumps_observed": all(e["observed"] for e in expected),
            "no_negative_or_backward_edited_time": not negative and not backward,
            "decoded_advance_in_every_retained_range": bool(frames) and all(any(f["range"] == i for f in frames) for i in range(len(ranges))),
            "real_full_duration_elapsed": active_elapsed is not None and active_elapsed >= duration - 0.15,
            "retained_ending_paused": end["paused"] and abs(end["source"] - ranges[-1]["source_end"]) <= 0.35,
            "no_javascript_page_errors": not observations["errors"] and not receipt["browser_errors"].get("errors"),
        }
        receipt["passed"] = all(receipt["checks"].values())
        print(json.dumps({"stage": "finished", "passed": receipt["passed"], "active_seconds": active_elapsed,
                          "cut_gap_frames": len(frame_gaps)}), flush=True)
    except Exception as error:
        receipt["passed"] = False
        receipt["error"] = str(error)
        if launched:
            try:
                save_json("failed-observations.json", evaluate("window.__nativeEditProof?.finish()"))
            except Exception as collect_error:
                receipt["collection_error"] = str(collect_error)
        raise
    finally:
        receipt["project_sha256_after"] = sha(project_file)
        receipt["checks"]["native_project_bytes_unchanged"] = receipt["project_sha256_before"] == receipt["project_sha256_after"]
        if not receipt["checks"]["native_project_bytes_unchanged"]:
            receipt["passed"] = False
        if launched:
            try:
                browser("close")
                receipt["browser_closed"] = True
            except Exception as error:
                receipt["browser_closed"] = False
                receipt["close_error"] = str(error)
            for _ in range(20):
                if not owned_processes(profile):
                    break
                time.sleep(0.2)
            remaining = owned_processes(profile)
            receipt["remaining_owned_browser_processes"] = remaining
            if not remaining and receipt.get("browser_closed") and profile.is_dir():
                shutil.rmtree(profile)
                receipt["disposable_profile_removed"] = True
            else:
                receipt["disposable_profile_removed"] = False
        receipt["finished_at_utc"] = utc()
        save_json("receipt.json", receipt)
        print(out / "receipt.json", flush=True)
    return 0 if receipt.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
