#!/usr/bin/env python3
"""Measure exported content against the project's expected source-time mapping.

This is a bounded preservation check, not a speech/lip-reading quality score.
Uses FFmpeg plus Python 3.10-3.12's standard-library audioop. No network calls.
"""

from __future__ import annotations

import argparse
import array
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import time
import warnings

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    try:
        import audioop
    except ImportError:
        audioop = None

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from magic_transcript_editor.domain import frame_rate, keep_ranges, validate_project


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def command(arguments, timeout=60):
    result = subprocess.run(arguments, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    if result.returncode:
        raise ValueError(f"Media command failed ({result.returncode}): {result.stderr.decode(errors='replace')[-1000:]}")
    return result.stdout


def probe(path):
    return json.loads(command(["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                               "-show_streams", "-show_format", "-of", "json", str(path)]))


def base(path, start):
    return ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-threads", "2",
            "-filter_threads", "2", "-ss", f"{start:.9f}", "-protocol_whitelist", "file,pipe", "-i", str(path)]


def pcm(path, start, samples, rate):
    # first_pts=0 retains any initial source audio delay instead of collapsing it.
    return command(base(path, start) + ["-map", "0:a:0", "-vn", "-af",
                   f"aresample={rate}:first_pts=0,apad,atrim=end_sample={samples}",
                   "-ac", "1", "-ar", str(rate), "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"])


def correlation(a, b):
    first, second = array.array("h", a), array.array("h", b)
    if sys.byteorder != "little":
        first.byteswap()
        second.byteswap()
    if len(first) != len(second) or not first:
        return 0.0
    n = len(first)
    total_a, total_b = sum(first), sum(second)
    aa = sum(v * v for v in first) - total_a * total_a / n
    bb = sum(v * v for v in second) - total_b * total_b / n
    ab = sum(x * y for x, y in zip(first, second)) - total_a * total_b / n
    return ab / math.sqrt(aa * bb) if aa > 0 and bb > 0 else 0.0


def audio_match(source, exported, source_center, edit_center, args):
    count = round(args.window * args.audio_rate)
    radius = round(args.search * args.audio_rate)
    reference = pcm(exported, edit_center - args.window / 2, count, args.audio_rate)
    search = pcm(source, source_center - args.window / 2 - args.search, count + radius * 2, args.audio_rate)
    if len(reference) != count * 2 or len(search) != (count + radius * 2) * 2:
        return {"status": "inconclusive", "reason": "Decoded audio window is incomplete"}
    rms = audioop.rms(reference, 2)
    if rms < 80:
        return {"status": "inconclusive", "reason": "Export window is silent or too quiet", "rms_s16": rms}
    offset, factor = audioop.findfit(search, reference)
    best = correlation(search[offset * 2:(offset + count) * 2], reference)
    # Check a separated competing match. Repetitive tones or repeated speech can
    # otherwise produce a seemingly precise but non-identifiable match.
    exclusion = round(max(.08, 2 * args.audio_tolerance) * args.audio_rate)
    alternatives = []
    left_end = offset - exclusion
    right_start = offset + exclusion
    if left_end >= 0:
        fragment = search[:(left_end + count) * 2]
        candidate, _ = audioop.findfit(fragment, reference)
        alternatives.append(correlation(search[candidate * 2:(candidate + count) * 2], reference))
    if right_start <= radius * 2:
        candidate, _ = audioop.findfit(search[right_start * 2:], reference)
        candidate += right_start
        alternatives.append(correlation(search[candidate * 2:(candidate + count) * 2], reference))
    runner_up = max(alternatives, default=-1)
    seconds = (offset - radius) / args.audio_rate
    reason = None
    if best < .90:
        reason = "Audio correlation is below 0.90"
    elif runner_up >= best - .04:
        reason = "A separated audio match is nearly as strong; timing is ambiguous"
    elif offset <= 2 or offset >= radius * 2 - 2:
        reason = "Best audio match reaches the search boundary; widen search"
    result = {"status": "inconclusive" if reason else ("pass" if abs(seconds) <= args.audio_tolerance else "fail"),
              "offset_seconds": seconds, "correlation": best, "separated_runner_up_correlation": runner_up,
              "rms_s16": rms, "export_to_source_amplitude_factor": factor}
    if reason:
        result["reason"] = reason
    return result


def gray_frames(path, first_frame, count, fps):
    return command(base(path, first_frame / fps) + ["-map", "0:v:0", "-an", "-vf",
                   "scale=96:54:flags=area,format=gray", "-frames:v", str(count),
                   "-threads", "2", "-f", "rawvideo", "pipe:1"])


def video_match(source, exported, source_center, edit_center, fps, args):
    source_frame, edit_frame = round(source_center * fps), round(edit_center * fps)
    first_frame = max(0, source_frame - args.video_search_frames)
    count = source_frame + args.video_search_frames - first_frame + 1
    size = 96 * 54
    target = gray_frames(exported, edit_frame, 1, fps)
    search = gray_frames(source, first_frame, count, fps)
    if len(target) != size or len(search) != count * size:
        return {"status": "inconclusive", "reason": "Decoded video window is incomplete"}
    scores = []
    for i in range(count):
        candidate = search[i * size:(i + 1) * size]
        error = sum(abs(a - b) for a, b in zip(candidate, target)) / (size * 255)
        scores.append({"offset_frames": first_frame + i - source_frame, "mean_absolute_error": error})
    ranked = sorted(scores, key=lambda item: item["mean_absolute_error"])
    best, second = ranked[:2]
    reason = None
    if best["mean_absolute_error"] > .06:
        reason = "Best grayscale frame differs too much from the source"
    elif second["mean_absolute_error"] - best["mean_absolute_error"] < max(.0003, best["mean_absolute_error"] * .15):
        reason = "Adjacent source frames are too similar to identify a unique frame"
    elif abs(best["offset_frames"]) == args.video_search_frames:
        reason = "Best video match reaches the search boundary; widen search"
    result = {"status": "inconclusive" if reason else ("pass" if abs(best["offset_frames"]) <= args.video_tolerance_frames else "fail"),
              "offset_frames": best["offset_frames"], "offset_seconds": best["offset_frames"] / fps,
              "mean_absolute_error": best["mean_absolute_error"], "candidate_scores": scores}
    if reason:
        result["reason"] = reason
    return result


def measure(args):
    if audioop is None:
        raise ValueError("This measurement utility needs Python 3.10-3.12 with standard-library audioop; the editor does not depend on it")
    for name in ("ffmpeg", "ffprobe"):
        if not shutil.which(name):
            raise ValueError(f"Missing prerequisite: {name}")
    project = json.loads(args.project.read_text(encoding="utf-8"))
    validate_project(project)
    ranges = keep_ranges(project)
    if not ranges or len(ranges) > args.max_ranges:
        raise ValueError(f"Expected 1-{args.max_ranges} retained ranges, found {len(ranges)}")
    source_hash = digest(args.source)
    if source_hash != project["media"]["sha256"]:
        raise ValueError("Source SHA-256 does not match the native project")
    source_probe, export_probe = probe(args.source), probe(args.export)
    fps = frame_rate(project)
    video = project["media"].get("has_video", False)
    result = {"schema_version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
              "purpose": "Preservation of source-relative audio/video timing at sampled interior points",
              "limitation": "This does not assess speech recognition, human lip sync, editorial quality, join artifacts or every frame/sample",
              "offset_convention": "Positive offset means export content comes from later source time than expected (leads)",
              "project": {"path": str(args.project), "sha256": digest(args.project), "id": project["id"], "revision": project["revision"]},
              "source": {"path": str(args.source), "sha256": source_hash, "streams": source_probe["streams"]},
              "export": {"path": str(args.export), "sha256": digest(args.export), "streams": export_probe["streams"]},
              "settings": {key: value for key, value in vars(args).items() if key not in {"project", "source", "export", "output"}},
              "utility_sha256": digest(Path(__file__)),
              "ffmpeg_version": command(["ffmpeg", "-version"]).decode().splitlines()[0],
              "python_version": sys.version.split()[0],
              "fps": fps, "samples": [], "skipped_ranges": []}
    # Half a window + search radius + one frame stays clear of each join.
    guard = args.window / 2 + args.search + 1 / fps
    for index, item in enumerate(ranges):
        length = item["source_end"] - item["source_start"]
        if length <= guard * 2:
            result["skipped_ranges"].append({"range_index": index, "range": item, "reason": "Range is too short for join-free measurement windows"})
            continue
        positions = [("start", guard), ("middle", length / 2), ("end", length - guard)]
        seen = set()
        for label, position in positions:
            # Frame quantization makes source and export probes use the same grid.
            position = round(position * fps) / fps
            if position in seen:
                continue
            seen.add(position)
            source_time = item["source_start"] + position
            edit_time = item["edit_start"] + position
            sample = {"range_index": index, "position": label, "source_time": source_time, "edit_time": edit_time,
                      "audio": audio_match(args.source, args.export, source_time, edit_time, args)}
            if video:
                sample["video"] = video_match(args.source, args.export, source_time, edit_time, fps, args)
                if all(sample[k]["status"] != "inconclusive" for k in ("audio", "video")):
                    offset = sample["audio"]["offset_seconds"] - sample["video"]["offset_seconds"]
                    sample["relative_sync"] = {"status": "pass" if abs(offset) <= args.relative_tolerance else "fail",
                                               "audio_minus_video_offset_seconds": offset}
                else:
                    sample["relative_sync"] = {"status": "inconclusive", "reason": "Both streams need an identifiable source match"}
            result["samples"].append(sample)
    statuses = [sample[stream]["status"] for sample in result["samples"] for stream in ("audio", "video", "relative_sync") if stream in sample]
    result["status"] = "fail" if "fail" in statuses else ("inconclusive" if not statuses or result["skipped_ranges"] or "inconclusive" in statuses else "pass")
    result["counts"] = {status: statuses.count(status) for status in ("pass", "fail", "inconclusive")}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--export", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--window", type=float, default=1.2, help="Audio reference window seconds")
    parser.add_argument("--search", type=float, default=.35, help="Audio search radius seconds")
    parser.add_argument("--audio-rate", type=int, default=4000)
    parser.add_argument("--audio-tolerance", type=float, default=.03)
    parser.add_argument("--relative-tolerance", type=float, default=.04, help="Maximum sampled audio-minus-video offset seconds")
    parser.add_argument("--video-search-frames", type=int, default=3)
    parser.add_argument("--video-tolerance-frames", type=int, default=1)
    parser.add_argument("--max-ranges", type=int, default=64)
    args = parser.parse_args()
    if not (.4 <= args.window <= 3 and .1 <= args.search <= 1 and 2000 <= args.audio_rate <= 8000
            and .001 <= args.audio_tolerance <= .1 and .001 <= args.relative_tolerance <= .1 and 2 <= args.video_search_frames <= 10
            and 0 <= args.video_tolerance_frames < args.video_search_frames and 1 <= args.max_ranges <= 128):
        parser.error("Measurement limits exceeded; see --help")
    for name in ("project", "source", "export", "output"):
        setattr(args, name, getattr(args, name).resolve())
    if args.output in (args.project, args.source, args.export):
        parser.error("Output receipt must not overwrite an input")
    started = time.monotonic()
    try:
        result = measure(args)
    except (ValueError, OSError, KeyError, subprocess.TimeoutExpired) as exc:
        result = {"schema_version": 1, "status": "error", "reason": str(exc), "created_at": datetime.now(timezone.utc).isoformat()}
    result["elapsed_seconds"] = time.monotonic() - started
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "counts": result.get("counts"), "receipt": str(args.output), "reason": result.get("reason")}))
    return {"pass": 0, "fail": 1, "inconclusive": 2, "error": 3}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
