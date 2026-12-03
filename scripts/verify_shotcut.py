#!/usr/bin/env python3
"""Capture actual Shotcut MLT/MP4 opening in an isolated, task-owned display.

Output is evidence pending visual review, not an automatic native-handoff pass.
Does not publish, contact services, reuse user displays, or edit the input MLT.
"""

import argparse
import csv
from contextlib import ExitStack
import datetime
import hashlib
import json
import os
from pathlib import Path
import selectors
import signal
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET


def command(args, env=None, timeout=10):
    return subprocess.run(args, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=timeout, check=True).stdout.strip()


def stop_owned(process):
    if process is None or process.poll() is not None:
        return
    os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=4)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=4)


def capture(mlt, output, label, seconds, joins=False, edit_proof=False):
    mlt, output = mlt.resolve(), output.resolve()
    is_project = mlt.suffix.lower() == ".mlt"
    if not is_project and mlt.suffix.lower() not in (".mp4", ".wav"):
        raise ValueError("Open a local generated MLT, MP4, or WAV")
    tree = ET.parse(mlt) if is_project else ET.ElementTree(ET.Element("local-media"))
    resources = [node.text or "" for node in tree.findall(".//property[@name='resource']")] if is_project else [str(mlt)]
    if any(resource.startswith(("http:", "https:", "ftp:", "sftp:")) for resource in resources):
        raise ValueError("The handoff check only opens local generated projects")
    output.mkdir(parents=True, exist_ok=True)
    receipt_path = output / f"{label}-receipt.json"
    if edit_proof and not is_project:
        raise ValueError("Editable proof requires generated MLT input")
    opened_path = output / f"{label}-editable-proof.mlt" if edit_proof else mlt
    if edit_proof:
        shutil.copyfile(mlt, opened_path)
    receipt = {
        "started_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "input_file": str(mlt), "input_kind": "editable_mlt" if is_project else "rendered_media",
        "input_sha256": hashlib.file_digest(mlt.open("rb"), "sha256").hexdigest(),
        "shotcut_package_version": command(["dpkg-query", "-W", "-f=${Version}", "shotcut"]),
        "resources": resources,
        "status": "capture_started", "captures": [],
        "limitations": ["Visual review required", "SDL dummy audio sink; no human audio-device listening claim",
                        "Pinned Shotcut 24.02.29 does not support native SRT subtitle import"],
    }
    xvfb = shotcut = recording = None
    try:
        with tempfile.TemporaryDirectory(prefix=".shotcut-check-", dir=output) as temporary, ExitStack() as lifecycle:
            state = Path(temporary)
            runtime = state / "runtime"
            runtime.mkdir(mode=0o700)
            env = {**os.environ, "XDG_CONFIG_HOME": str(state / "config"),
                   "XDG_CACHE_HOME": str(state / "cache"), "XDG_DATA_HOME": str(state / "data"),
                   "XDG_RUNTIME_DIR": str(runtime), "QT_QPA_PLATFORM": "xcb",
                   "QSG_RHI_BACKEND": "opengl", "QT_OPENGL": "software", "LIBGL_ALWAYS_SOFTWARE": "1",
                   "SDL_AUDIODRIVER": "dummy", "LP_NUM_THREADS": "2", "OMP_NUM_THREADS": "2"}
            env.pop("DBUS_SESSION_BUS_ADDRESS", None)
            env.pop("QT_QUICK_BACKEND", None)
            with (output / f"{label}-xvfb.log").open("w") as xlog, (output / f"{label}-shotcut.log").open("w") as slog:
                xvfb = subprocess.Popen(["Xvfb", "-displayfd", "1", "-screen", "0", "1440x1000x24", "-nolisten", "tcp"],
                                        stdout=subprocess.PIPE, stderr=xlog, text=True, start_new_session=True)
                lifecycle.callback(stop_owned, xvfb)
                selector = selectors.DefaultSelector()
                selector.register(xvfb.stdout, selectors.EVENT_READ)
                if not selector.select(timeout=10):
                    raise RuntimeError("Task-owned Xvfb did not become ready")
                display_number = xvfb.stdout.readline().strip()
                selector.close()
                if not display_number.isdecimal():
                    raise RuntimeError("Xvfb returned no display number")
                env["DISPLAY"] = ":" + display_number
                receipt.update(display=env["DISPLAY"], xvfb_pid=xvfb.pid)
                shotcut = subprocess.Popen(["shotcut", str(opened_path)], env=env, stdin=subprocess.DEVNULL,
                                           stdout=slog, stderr=subprocess.STDOUT, start_new_session=True)
                lifecycle.callback(stop_owned, shotcut)
                receipt["shotcut_pid"] = shotcut.pid
                window = None
                for _ in range(120):
                    if shotcut.poll() is not None:
                        raise RuntimeError("Shotcut exited before the native window opened")
                    result = subprocess.run(["xdotool", "search", "--onlyvisible", "--pid", str(shotcut.pid)], env=env,
                                            capture_output=True, text=True, timeout=3)
                    if result.returncode == 0 and result.stdout.strip():
                        candidates = result.stdout.splitlines()
                        for candidate in candidates:
                            title = command(["xdotool", "getwindowname", candidate], env)
                            if "Shotcut" in title and (opened_path.name in title or (not is_project and title.strip() != "Shotcut")):
                                window = candidate
                                receipt["window_title"] = title
                                break
                    if window:
                        break
                    time.sleep(.25)
                if not window:
                    raise RuntimeError("No task-owned Shotcut main window found")
                import re
                startup = (output / f"{label}-shotcut.log").read_text(encoding="utf-8", errors="replace")
                version_match = re.search(r"Starting Shotcut version ([^\s]+)", startup)
                receipt["shotcut_runtime_version"] = version_match[1] if version_match else "unknown"
                receipt["window_id"] = window
                command(["xdotool", "windowsize", window, "1440", "1000"], env)
                command(["xdotool", "windowfocus", window], env)
                time.sleep(3)
                receipt["loaded_window_title"] = command(["xdotool", "getwindowname", window], env)
                loaded = output / f"{label}-loaded.png"
                command(["import", "-display", env["DISPLAY"], "-window", "root", str(loaded)], env)
                receipt["captures"].append(str(loaded))
                # This pinned Shotcut build autoplays a directly opened media
                # file but leaves an MLT paused. Normalize to paused before
                # the explicit play interaction and native timecode seeks.
                if not is_project:
                    command(["xdotool", "key", "--window", window, "space"], env)
                    time.sleep(.2)
                recording_path = output / f"{label}-playback.mp4"
                with (output / f"{label}-recording.log").open("w") as rlog:
                    recording = subprocess.Popen([
                        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "warning", "-y", "-f", "x11grab",
                        "-framerate", "10", "-video_size", "1440x1000", "-i", env["DISPLAY"],
                        "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25",
                        "-threads", "2", "-pix_fmt", "yuv420p", str(recording_path),
                    ], env=env, stdin=subprocess.DEVNULL, stdout=rlog, stderr=subprocess.STDOUT, start_new_session=True)
                    lifecycle.callback(stop_owned, recording)
                    time.sleep(.5)
                    command(["xdotool", "key", "--window", window, "space"], env)
                    time.sleep(min(3, seconds / 2))
                    playing = output / f"{label}-playing.png"
                    command(["import", "-display", env["DISPLAY"], "-window", "root", str(playing)], env)
                    receipt["captures"].append(str(playing))
                    recording.wait(timeout=seconds + 15)
                    if recording.returncode:
                        raise RuntimeError("Native playback recording failed")
                    command(["xdotool", "key", "--window", window, "space"], env)
                receipt["recording"] = str(recording_path)
                command(["xdotool", "mousemove", "--window", window, "933", "766", "click", "1"], env)
                time.sleep(.5)
                fitted = output / f"{label}-all-clips.png"
                command(["import", "-display", env["DISPLAY"], "-window", "root", str(fitted)], env)
                receipt["captures"].append(str(fitted))
                # This coordinate exercise is tied to this isolated 1440x1000
                # default Editing layout. Its screenshots require review.
                tracks = []
                for playlist in tree.findall(".//playlist"):
                    entries = [entry for entry in playlist.findall("entry")
                               if entry.attrib.get("producer") != "black" and "in" in entry.attrib and "out" in entry.attrib]
                    if entries:
                        tracks.append(entries)
                entries = max(tracks, key=len, default=[])
                if entries and all(entry.attrib["in"].isdecimal() and entry.attrib["out"].isdecimal() for entry in entries):
                    lengths = [int(entry.attrib["out"]) - int(entry.attrib["in"]) + 1 for entry in entries]
                    profile = tree.find("profile")
                    selection_rate = int(profile.attrib["frame_rate_num"]) / int(profile.attrib["frame_rate_den"])
                    if selection_rate != round(selection_rate):
                        raise ValueError("Native clip Properties capture currently supports an integer frame rate")
                    def select_at(frame):
                        native_rate = round(selection_rate)
                        seconds_part, frame_part = divmod(frame, native_rate)
                        position = f"{seconds_part // 3600:02}:{seconds_part // 60 % 60:02}:{seconds_part % 60:02}:{frame_part:02}"
                        command(["xdotool", "mousemove", "--window", window, "650", "674", "click", "1"], env)
                        command(["xdotool", "key", "--window", window, "ctrl+a"], env)
                        command(["xdotool", "type", "--window", window, "--clearmodifiers", position], env)
                        command(["xdotool", "key", "--window", window, "Return"], env)
                        # Shotcut's documented Select under playhead action is
                        # independent of timeline zoom and clip pixel width.
                        # https://shotcut.org/howtos/keyboard-shortcuts/
                        command(["xdotool", "key", "--window", window, "ctrl+space"], env)
                        return position
                    cursor = 0
                    receipt["native_selected_positions"] = []
                    for index, length in enumerate(lengths):
                        position = select_at(cursor + length // 2)
                        receipt["native_selected_positions"].append({"clip": index + 1, "edited_timecode": position, "expected_clip_frames": length})
                        command(["xdotool", "mousemove", "--window", window, "445", "40", "click", "1"], env)
                        time.sleep(.5)
                        selected = output / f"{label}-clip-{index + 1}-properties.png"
                        command(["import", "-display", env["DISPLAY"], "-window", "root", str(selected)], env)
                        receipt["captures"].append(str(selected))
                        cursor += length
                    receipt["expected_source_clip_count"] = len(lengths)
                if joins:
                    profile = tree.find("profile") if is_project else None
                    if profile is not None:
                        fps = int(profile.attrib["frame_rate_num"]) / int(profile.attrib["frame_rate_den"])
                        lengths = [int(entry.attrib["out"]) - int(entry.attrib["in"]) + 1 for entry in entries]
                        total_frames = sum(lengths)
                        positions = []
                        cursor = 0
                        for index, length in enumerate(lengths[:-1]):
                            cursor += length
                            positions.append((f"join-{index + 1}", max(0, cursor - round(fps * 2)), cursor))
                    else:
                        probe = json.loads(command(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(mlt)]))
                        video = next(stream for stream in probe["streams"] if stream["codec_type"] == "video")
                        rate_num, rate_den = map(int, video["avg_frame_rate"].split("/"))
                        fps = rate_num / rate_den
                        total_frames = round(float(probe["format"]["duration"]) * fps)
                        markers = mlt.with_name(mlt.stem + "-markers.csv")
                        if not markers.is_file():
                            raise ValueError("Rendered-media join sampling requires its generated marker CSV")
                        with markers.open(newline="") as marker_file:
                            rows = list(csv.DictReader(marker_file))
                        positions = [(f"join-{index}", max(0, round(float(row["edit_in_seconds"]) * fps) - round(fps * 2)),
                                      round(float(row["edit_in_seconds"]) * fps)) for index, row in enumerate(rows[1:], 1)]
                    positions.append(("ending", max(0, total_frames - round(fps * 3)), total_frames))
                    if fps != round(fps):
                        raise ValueError("Native timecode capture currently supports an integer frame rate")
                    native_rate = round(fps)
                    def native_timecode(frame):
                        frame_part = frame % native_rate
                        seconds_part = frame // native_rate
                        return f"{seconds_part // 3600:02}:{seconds_part // 60 % 60:02}:{seconds_part % 60:02}:{frame_part:02}"
                    joins_path = output / f"{label}-joins.mp4"
                    sample_receipts = []
                    with (output / f"{label}-joins-recording.log").open("w") as rlog:
                        recording = subprocess.Popen([
                            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "warning", "-y", "-f", "x11grab",
                            "-framerate", "10", "-video_size", "1440x1000", "-i", env["DISPLAY"],
                            "-t", str(len(positions) * 7 + 4), "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25",
                            "-threads", "2", "-pix_fmt", "yuv420p", str(joins_path),
                        ], env=env, stdin=subprocess.DEVNULL, stdout=rlog, stderr=subprocess.STDOUT, start_new_session=True)
                        lifecycle.callback(stop_owned, recording)
                        record_started = time.monotonic()
                        time.sleep(.5)
                        for name, start_frame, boundary_frame in positions:
                            # These coordinates were inspected in this script's isolated
                            # 1440x1000 default Editing layout before use. The native
                            # timecode box is the player position, not clip trim controls.
                            command(["xdotool", "mousemove", "--window", window, "650", "674", "click", "1"], env)
                            command(["xdotool", "key", "--window", window, "ctrl+a"], env)
                            command(["xdotool", "type", "--window", window, "--clearmodifiers", native_timecode(start_frame)], env)
                            command(["xdotool", "key", "--window", window, "Return"], env)
                            time.sleep(.5)
                            before = output / f"{label}-{name}-before.png"
                            command(["import", "-display", env["DISPLAY"], "-window", "root", str(before)], env)
                            receipt["captures"].append(str(before))
                            play_started = time.monotonic() - record_started
                            command(["xdotool", "mousemove", "--window", window, "778", "637", "click", "1"], env)
                            time.sleep(4.5)
                            if name != "ending":
                                command(["xdotool", "mousemove", "--window", window, "778", "637", "click", "1"], env)
                            time.sleep(.2)
                            after = output / f"{label}-{name}-after.png"
                            command(["import", "-display", env["DISPLAY"], "-window", "root", str(after)], env)
                            receipt["captures"].append(str(after))
                            sample_receipts.append({"name": name, "requested_native_start": native_timecode(start_frame),
                                                    "expected_boundary_native_timecode": native_timecode(boundary_frame),
                                                    "record_play_started_seconds": round(play_started, 3),
                                                    "play_observation_seconds": 4.5,
                                                    "before_capture": str(before), "after_capture": str(after)})
                        recording.wait(timeout=20)
                        if recording.returncode:
                            raise RuntimeError("Native join playback recording failed")
                    receipt["join_recording"] = str(joins_path)
                    receipt["join_samples"] = sample_receipts
                if edit_proof:
                    profile = tree.find("profile")
                    fps = int(profile.attrib["frame_rate_num"]) / int(profile.attrib["frame_rate_den"])
                    if fps != round(fps):
                        raise ValueError("Native editing proof currently supports an integer frame rate")
                    total_frames = sum(lengths)
                    native_rate = round(fps)
                    def native_timecode(frame):
                        seconds_part, frame_part = divmod(frame, native_rate)
                        return f"{seconds_part // 3600:02}:{seconds_part // 60 % 60:02}:{seconds_part % 60:02}:{frame_part:02}"
                    # Work only in the separately copied document. Split the second
                    # clip at an interior position and save with Shotcut itself.
                    # Original handoff input stays byte-for-byte unchanged.
                    proof_position = round((lengths[0] + lengths[1] / 2) / fps * fps)
                    command(["xdotool", "mousemove", "--window", window, "650", "674", "click", "1"], env)
                    command(["xdotool", "key", "--window", window, "ctrl+a"], env)
                    command(["xdotool", "type", "--window", window, "--clearmodifiers", native_timecode(proof_position)], env)
                    command(["xdotool", "key", "--window", window, "Return"], env)
                    select_at(proof_position)
                    # Select-under-playhead leaves focus in the native timecode
                    # field. Focus the clip body at the fitted playhead before
                    # the timeline's S key. Track-header controls mute or rename
                    # the track. The earlier fit and joins have settled here.
                    command(["xdotool", "mousemove", "--window", window,
                             str(round(140 + proof_position / total_frames * 1230)), "850", "click", "1"], env)
                    command(["xdotool", "key", "--window", window, "s"], env)
                    time.sleep(.5)
                    command(["xdotool", "key", "--window", window, "ctrl+s"], env)
                    time.sleep(.8)
                    proof_capture = output / f"{label}-editable-proof.png"
                    command(["import", "-display", env["DISPLAY"], "-window", "root", str(proof_capture)], env)
                    receipt["captures"].append(str(proof_capture))
                    saved = ET.parse(opened_path)
                    native_playlists = [[entry for entry in playlist.findall("entry")
                                         if entry.attrib.get("producer") != "black" and "in" in entry.attrib and "out" in entry.attrib]
                                        for playlist in saved.findall(".//playlist")]
                    edited_entries = max(native_playlists, key=len, default=[])
                    original_track_hides = [track.attrib.get("hide", "none") for track in tree.findall(".//tractor/track")]
                    saved_track_hides = [track.attrib.get("hide", "none") for track in saved.findall(".//tractor/track")]
                    original_track_names = [node.text for node in tree.findall(".//playlist/property[@name='shotcut:name']")]
                    saved_track_names = [node.text for node in saved.findall(".//playlist/property[@name='shotcut:name']")]
                    receipt["editable_proof"] = {"saved_copy": str(opened_path),
                        "saved_copy_sha256": hashlib.file_digest(opened_path.open("rb"), "sha256").hexdigest(),
                        "native_split_position": native_timecode(proof_position),
                        "expected_entries_after_split": len(lengths) + 1, "actual_saved_entries": len(edited_entries),
                        "track_hide_before": original_track_hides, "track_hide_after": saved_track_hides,
                        "track_visibility_unchanged": original_track_hides == saved_track_hides,
                        "track_names_before": original_track_names, "track_names_after": saved_track_names,
                        "track_names_unchanged": original_track_names == saved_track_names,
                        "input_remained_unchanged": hashlib.file_digest(mlt.open("rb"), "sha256").hexdigest() == receipt["input_sha256"]}
                    if len(edited_entries) != len(lengths) + 1:
                        raise RuntimeError("Native saved copy did not contain the expected independent split")
                    if original_track_hides != saved_track_hides:
                        raise RuntimeError("Native split proof changed a track's audio/video visibility")
                    if original_track_names != saved_track_names:
                        raise RuntimeError("Native split proof changed a track name")
                receipt["status"] = "captured_pending_visual_review"
    except Exception as error:
        receipt.update(status="capture_failed", error=f"{type(error).__name__}: {error}")
        raise
    finally:
        stop_owned(recording)
        stop_owned(shotcut)
        stop_owned(xvfb)
        receipt["finished_at_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        receipt["task_processes_stopped"] = all(process is None or process.poll() is not None for process in (recording, shotcut, xvfb))
        receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return receipt_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mlt", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--label", default="shotcut")
    parser.add_argument("--seconds", default=8, type=int, choices=range(5, 31))
    parser.add_argument("--joins", action="store_true", help="Capture playback samples at native timecode joins and ending")
    parser.add_argument("--edit-proof", action="store_true", help="Split and natively save a separate copy after join capture")
    args = parser.parse_args()
    if not args.label.replace("-", "").replace("_", "").isalnum():
        parser.error("Use a simple alphanumeric capture label")
    print(capture(args.mlt, args.output, args.label, args.seconds, args.joins, args.edit_proof))
