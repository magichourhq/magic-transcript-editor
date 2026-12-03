#!/usr/bin/env python3
"""Compare retained local recognition outputs, never accuracy or a human reference.

Reads immutable original words and actual source/chunk bytes. Editing fields are
excluded. No application import, model execution, browser or network is used.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
from difflib import SequenceMatcher
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys


MAX_WORDS = 12000
MAX_MATCH_PAIRS = 2_000_000
HASH = re.compile(r"[0-9a-f]{64}")
IDENTITY_KEYS = ("chunk", "start", "end", "read_start", "read_end", "sha256", "fingerprint")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def checksum(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def read_file(path, limit, *, retain=False):
    """Hash one ordinary file with bounded, stable descriptor reads."""
    path = Path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and 0 <= before.st_size <= limit, "Input is not an ordinary bounded file: " + str(path))
        digest, blocks, total = hashlib.sha256(), [], 0
        while block := stream.read(min(1024 * 1024, limit + 1 - total)):
            total += len(block)
            require(total <= limit, "Input exceeded read limit")
            digest.update(block)
            if retain:
                blocks.append(block)
        after = os.fstat(stream.fileno())
        require(total == before.st_size and all(getattr(before, key) == getattr(after, key)
                for key in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")), "Input changed while reading")
    return b"".join(blocks), {"path": str(path), "bytes": total, "sha256": digest.hexdigest(), "limit_bytes": limit}


def read_json(path, limit=32 * 1024 * 1024):
    raw, identity = read_file(path, limit, retain=True)
    try:
        value = json.loads(raw, parse_constant=lambda value: (_ for _ in ()).throw(ValueError("Nonfinite JSON")))
    except (UnicodeError, RecursionError) as error:
        raise ValueError("Malformed bounded JSON") from error
    require(isinstance(value, dict), "Expected a JSON object")
    return value, identity


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def local_file(root, name):
    require(isinstance(name, str), "Source path must be a string")
    relative = Path(name)
    require(not relative.is_absolute() and relative.parts and ".." not in relative.parts, "Source must stay within its project")
    current = root
    for part in relative.parts:
        current /= part
        require(not current.is_symlink(), "Symlink in input path")
    require(root in current.resolve().parents, "Input escaped its project")
    return current


def load_run(directory, work=None, *, require_raw=False):
    root = Path(directory).resolve()
    project, project_identity = read_json(root / "project.json")
    media, metadata = project.get("media", {}), project.get("transcription", {})
    duration = media.get("duration")
    require(finite(duration) and duration > 0, "Invalid source duration")
    _, source = read_file(local_file(root, media.get("file")), 16 * 1024 ** 3)
    require(source["sha256"] == media.get("sha256"), "Actual source bytes do not match project checksum")
    words = project.get("words")
    require(isinstance(words, list) and 0 < len(words) <= MAX_WORDS, "Recognition words missing or exceed comparison bound")
    anchors, fallback, stored_text_changes = [], 0, 0
    for index, word in enumerate(words):
        require(isinstance(word, dict), "Invalid immutable word")
        original = word.get("original", word.get("text"))
        fallback += "original" not in word
        require(isinstance(original, str) and original and len(original) <= 2048, "Invalid original word text")
        start, end = word.get("start"), word.get("end")
        require(finite(start) and finite(end) and 0 <= start <= end <= duration, "Invalid/nonfinite original word timestamps")
        stored_text_changes += word.get("text") != original
        anchors.append({"index": index, "word_id": word.get("id"), "original": original, "start": start, "end": end})
    require(isinstance(metadata, dict) and HASH.fullmatch(str(metadata.get("model_sha256")))
            and re.fullmatch(r"[0-9a-f]{40}", str(metadata.get("runtime_commit")))
            and isinstance(metadata.get("alignment"), str), "Missing model/runtime/alignment provenance")
    identities = [project_identity, source]
    provenance = {key: metadata.get(key) for key in ("model", "model_sha256", "runtime_commit", "language", "alignment",
                  "assembly_version", "assembly_fingerprint", "resumed_chunks", "recognized_seconds", "chunks")}
    counts = {"words": len(words), "collapsed_anchors": sum(w["start"] == w["end"] for w in anchors),
              "timing_warning_words": sum(bool(w.get("timing_warnings")) for w in words),
              "assembly_warning_words": sum(bool(w.get("assembly_warnings")) for w in words),
              "recorded_timing_warning_words": metadata.get("timing_warning_words"),
              "recorded_assembly_warning_words": metadata.get("assembly_warning_words"),
              "recorded_stitch_warnings": len(metadata.get("stitch_warnings", [])),
              "fallback_to_immutable_text_words": fallback, "stored_text_differs_from_original_words": stored_text_changes}
    chunks = []
    chosen_work = Path(work).resolve() if work is not None else root / ".work/transcription-v1"
    if work is not None or chosen_work.is_dir():
        require(chosen_work.is_dir() and not chosen_work.is_symlink(), "Requested raw work directory is missing")
        receipts = metadata.get("chunk_receipts")
        require(isinstance(receipts, list) and 0 < len(receipts) <= 100, "Missing/bounded chunk receipt list")
        require(metadata.get("chunks") == len(receipts), "Chunk count disagrees with project receipts")
        seen = set()
        for embedded in receipts:
            require(isinstance(embedded, dict) and type(embedded.get("chunk")) is int
                    and 0 <= embedded["chunk"] < 100 and embedded["chunk"] not in seen, "Invalid/repeated chunk index")
            index = embedded["chunk"]
            seen.add(index)
            saved, receipt_identity = read_json(chosen_work / f"chunk-{index:04d}.receipt.json", 1024 * 1024)
            raw, raw_identity = read_json(chosen_work / f"chunk-{index:04d}.json", 16 * 1024 * 1024)
            identities += [receipt_identity, raw_identity]
            require(all(saved.get(key) == embedded.get(key) for key in IDENTITY_KEYS), "Local chunk receipt differs from project identity")
            require(raw_identity["sha256"] == saved.get("sha256"), "Raw chunk checksum mismatch")
            bounds = [saved.get(key) for key in ("read_start", "start", "end", "read_end")]
            require(all(finite(value) for value in bounds) and 0 <= bounds[0] <= bounds[1] < bounds[2] <= bounds[3] <= duration,
                    "Invalid chunk source bounds")
            fingerprint = saved.get("fingerprint")
            require(isinstance(fingerprint, dict) and fingerprint.get("source_sha256") == source["sha256"]
                    and all(fingerprint.get(key) == metadata[key] for key in ("model_sha256", "runtime_commit", "alignment")),
                    "Chunk fingerprint disagrees with actual source/model/runtime/alignment")
            payload = raw.get("transcription")
            require(isinstance(payload, list) and payload and all(isinstance(part, dict) for part in payload), "Raw chunk has no recognition payload")
            chunks.append({"chunk": index, "start": saved["start"], "end": saved["end"],
                           "read_start": saved["read_start"], "read_end": saved["read_end"],
                           "raw_sha256": raw_identity["sha256"], "recognition_payload_sha256": checksum(payload),
                           "raw_metadata_sha256": checksum({key: value for key, value in raw.items() if key != "transcription"}),
                           "receipt_sha256": receipt_identity["sha256"], "fingerprint": fingerprint})
        require(seen == set(range(len(receipts))), "Chunk indices must cover the recorded run")
        chunks.sort(key=lambda chunk: chunk["chunk"])
    require(not require_raw or chunks, "Actual raw chunk evidence required but unavailable")
    return {"directory": str(root), "project_id": project.get("id"), "revision": project.get("revision"),
            "source": source, "duration": duration, "words": anchors, "counts": counts, "provenance": provenance,
            "chunks": chunks, "raw_verification": "verified_local_bytes" if chunks else "unavailable",
            "input_files": identities, "assembled_original_anchor_sha256": checksum([
                {key: w[key] for key in ("original", "start", "end")} for w in anchors])}


def summary(values):
    if not values:
        return {"count": 0, "mean_absolute_seconds": None, "median_absolute_seconds": None,
                "p95_absolute_seconds": None, "maximum_absolute_seconds": None}
    ordered = sorted(abs(value) for value in values)
    middle = len(ordered) // 2
    return {"count": len(values), "mean_absolute_seconds": sum(ordered) / len(ordered),
            "median_absolute_seconds": ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2,
            "p95_absolute_seconds": ordered[math.ceil(len(ordered) * .95) - 1], "maximum_absolute_seconds": ordered[-1]}


def compare(left_directory, right_directory, *, left_work=None, right_work=None, require_raw=False, timing_bound=2):
    require(finite(timing_bound) and 0 < timing_bound <= 60, "Timing summary bound must be positive and at most60s")
    left = load_run(left_directory, left_work, require_raw=require_raw)
    right = load_run(right_directory, right_work, require_raw=require_raw)
    require(left["source"]["sha256"] == right["source"]["sha256"] and left["duration"] == right["duration"],
            "Cross-run comparison requires the same actual source bytes and source clock")
    a, b = left["words"], right["words"]
    ca, cb = Counter(w["original"] for w in a), Counter(w["original"] for w in b)
    candidate_pairs = sum(count * cb[token] for token, count in ca.items())
    require(candidate_pairs <= MAX_MATCH_PAIRS, "Repeated-token matching exceeds the explicit comparison work bound")
    matcher = SequenceMatcher(None, [w["original"] for w in a], [w["original"] for w in b], autojunk=False)
    text_diffs, anchor_diffs, matches = [], [], []
    for tag, i, j, k, l in matcher.get_opcodes():
        if tag == "equal":
            matches.extend(zip(range(i, j), range(k, l)))
        else:
            text_diffs.append({"operation": tag, "left_range": [i, j], "right_range": [k, l],
                               "left_words": a[i:j], "right_words": b[k:l],
                               "left_context": a[max(0, i - 3):min(len(a), j + 3)],
                               "right_context": b[max(0, k - 3):min(len(b), l + 3)]})
    starts, ends, excluded = [], [], 0
    for i, k in matches:
        start, end = b[k]["start"] - a[i]["start"], b[k]["end"] - a[i]["end"]
        bounded = max(abs(start), abs(end)) <= timing_bound
        if bounded:
            starts.append(start)
            ends.append(end)
        else:
            excluded += 1
        if start != 0 or end != 0:
            anchor_diffs.append({"left": a[i], "right": b[k], "start_delta_seconds": start,
                                 "end_delta_seconds": end, "within_timing_summary_bound": bounded})
    pairs, comparable = [], bool(left["chunks"] and right["chunks"])
    aa, bb = {c["chunk"]: c for c in left["chunks"]}, {c["chunk"]: c for c in right["chunks"]}
    for index in sorted(aa.keys() | bb.keys()):
        x, y = aa.get(index), bb.get(index)
        same_bounds = bool(x and y and all(x[key] == y[key] for key in ("start", "end", "read_start", "read_end")))
        comparable &= same_bounds
        pairs.append({"chunk": index, "same_source_bounds": same_bounds,
                      "raw_bytes_equal": x["raw_sha256"] == y["raw_sha256"] if x and y else None,
                      "recognition_payload_equal": x["recognition_payload_sha256"] == y["recognition_payload_sha256"] if x and y else None,
                      "raw_metadata_equal": x["raw_metadata_sha256"] == y["raw_metadata_sha256"] if x and y else None,
                      "fingerprint_equal": x["fingerprint"] == y["fingerprint"] if x and y else None,
                      "fingerprint_differences": {key: {"left": x["fingerprint"].get(key), "right": y["fingerprint"].get(key),
                                                       "left_recorded": key in x["fingerprint"], "right_recorded": key in y["fingerprint"]}
                                                 for key in sorted(x["fingerprint"].keys() | y["fingerprint"].keys())
                                                 if x["fingerprint"].get(key) != y["fingerprint"].get(key)} if x and y else None})
    for run in (left, right):
        for item in run["input_files"]:
            _, current = read_file(item["path"], item["limit_bytes"])
            require(current == item, "Comparison input changed before completion")
    provenance_diffs = {key: {"left": left["provenance"].get(key), "right": right["provenance"].get(key)}
                        for key in left["provenance"] if left["provenance"].get(key) != right["provenance"].get(key)}
    return {"schema_version": 1, "compared_at_utc": datetime.now(timezone.utc).isoformat(),
            "helper_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "scope": "Actual local output reproducibility only; no human reference, WER, accuracy, cleanup or proprietary parity measurement.",
            "left": {key: value for key, value in left.items() if key != "words"},
            "right": {key: value for key, value in right.items() if key != "words"},
            "inputs_unchanged": True, "provenance_differences": provenance_diffs,
            "assembled_text_equal": not text_diffs, "assembled_original_anchors_equal": left["assembled_original_anchor_sha256"] == right["assembled_original_anchor_sha256"],
            "matching_policy": {"method": "SequenceMatcher exact original tokens, autojunk=False; monotonic sequence blocks, never global word IDs",
                                "case_punctuation_normalized": False, "candidate_token_pairs": candidate_pairs,
                                "max_candidate_pairs": MAX_MATCH_PAIRS, "max_words_per_run": MAX_WORDS,
                                "repeated_words_limit": "One deterministic alignment; repeated words can admit other equally valid mappings."},
            "matched_original_tokens": len(matches), "text_differences": text_diffs, "matched_anchor_differences": anchor_diffs,
            "timing_summary": {"bound_seconds": timing_bound, "excluded_distant_matches": excluded,
                               "start_delta": summary(starts), "end_delta": summary(ends)},
            "raw_chunk_comparison": {"comparable_verified_bounds": comparable, "chunks": pairs,
                                     "all_raw_bytes_equal": all(x["raw_bytes_equal"] for x in pairs) if comparable else None,
                                     "all_recognition_payloads_equal": all(x["recognition_payload_equal"] for x in pairs) if comparable else None},
            "limits": ["Original words are used; corrections, cuts, speakers, captions and undo history are excluded.",
                       "Raw transcription payload hashes exclude local JSON model paths/system metadata; whole-file equality is reported separately.",
                       "Fingerprint or assembly-fingerprint differences are metadata, not proof of different audio/model output or accuracy.",
                       "Prepared audio bytes are not compared; audio-preparation metadata differences do not prove PCM differences.",
                       "Model/runtime identities are recorded provenance, not fresh executable/model verification or proof of independent inference execution.",
                       "Timing statistics cover bounded deterministic token matches, not ground-truth alignment or every unmatched word."]}


def write_report(path, report):
    encoded = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False).encode() + b"\n"
    require(len(encoded) <= 64 * 1024 * 1024, "Comparison report exceeds64MiB bound")
    with Path(path).open("xb") as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--left", type=Path, required=True, help="Actual project directory containing project.json")
    parser.add_argument("--right", type=Path, required=True)
    parser.add_argument("--left-work", type=Path, help="Explicit original raw chunk directory, useful after native reopen")
    parser.add_argument("--right-work", type=Path)
    parser.add_argument("--require-raw", action="store_true")
    parser.add_argument("--timing-bound", type=float, default=2)
    parser.add_argument("--output", type=Path, required=True, help="New JSON file; existing outputs are never overwritten")
    args = parser.parse_args()
    try:
        require(not args.output.exists() and not args.output.is_symlink(), "Output already exists")
        report = compare(args.left, args.right, left_work=args.left_work, right_work=args.right_work,
                         require_raw=args.require_raw, timing_bound=args.timing_bound)
        write_report(args.output, report)
        print(json.dumps({"output": str(args.output), "text_equal": report["assembled_text_equal"],
                          "text_difference_groups": len(report["text_differences"]),
                          "matched_anchor_differences": len(report["matched_anchor_differences"]),
                          "raw": report["raw_chunk_comparison"]}, indent=2))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print("Recognition comparison failed: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
