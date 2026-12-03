"""Pinned, fully local recognition with resumable five-minute chunks.

Word times are recognizer estimates, not manually validated forced alignment.
Collapsed or clamped anchors remain visible as warnings with raw offsets kept.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import threading
import time
import wave

from .domain import ProjectError, atomic_json, utcnow
from .media import Cancelled, extract_audio, run_command, sha256_file


EXPECTED_MODEL_SHA256 = "bfdff4894dcb76bbf647d56263ea2a96645423f1669176f4844a1bf8e478ad30"
EXPECTED_RUNTIME_COMMIT = "96ec4d9823e9d0211944172da35f9f29134af990"
ASSEMBLY_VERSION = "overlap-token-stitch-v1"


def _stitch_token(text):
    """Ignore case and surrounding punctuation, but do not invent words."""
    return re.sub(r"[^\w']+", "", text.casefold().replace("’", "'"))


def _overlap_runs(left, right):
    """Contiguous common text with timing agreement within the 2s overlap.

    A single common word is not a reliable anchor for repeated short speech.
    At least two consecutive words must agree, and their midpoint estimates
    must be within 1.25 seconds. This is an assembly rule, not alignment proof.
    """
    runs = []
    for li, (_, left_word) in enumerate(left):
        token = _stitch_token(left_word["text"])
        if not token:
            continue
        for ri, (_, right_word) in enumerate(right):
            if token != _stitch_token(right_word["text"]):
                continue
            count = 0
            while li + count < len(left) and ri + count < len(right):
                lw, rw = left[li + count][1], right[ri + count][1]
                normalized = _stitch_token(lw["text"])
                delta = abs((lw["start"] + lw["end"] - rw["start"] - rw["end"]) / 2)
                if not normalized or normalized != _stitch_token(rw["text"]) or delta > 1.25:
                    break
                count += 1
            if count >= 2:
                runs.append((li, ri, count))
    return runs


def stitch_chunk_words(chunks):
    """Assemble already recognized chunks without rerunning recognition.

    Each item has words in source seconds and the chunk receipt's start,
    read_start and read_end. Common overlap text chooses one seam. Without
    a reliable common anchor, retain the left result and every right word
    extending beyond its speech coverage. Preserve conflicting alternatives
    in structured warnings rather than pretending either is ground truth.
    """
    assembled, boundaries, warnings = [], [], []
    previous = None
    for chunk in chunks:
        incoming = copy.deepcopy(chunk["words"])
        for word in incoming:
            word["recognition_chunk"] = chunk["chunk"]
            word["recognition_read_start"] = chunk["read_start"]
        if previous is None:
            assembled = incoming
            previous = chunk
            continue
        overlap_start = chunk["read_start"]
        overlap_end = min(previous["read_end"], chunk["read_end"])
        boundary = chunk["start"]
        left = [(i, word) for i, word in enumerate(assembled)
                if word["end"] > overlap_start and word["start"] < overlap_end]
        right = [(i, word) for i, word in enumerate(incoming)
                 if word["end"] > overlap_start and word["start"] < overlap_end]
        record = {"boundary_seconds": boundary, "left_chunk": previous["chunk"], "right_chunk": chunk["chunk"],
                  "overlap_start": overlap_start, "overlap_end": overlap_end}
        runs = _overlap_runs(left, right)
        warning = None
        if runs:
            # Prefer the longest agreement; use the seam nearest the nominal
            # boundary within that run. Ties use the closer timestamp match.
            def run_key(run):
                li, ri, count = run
                distance = min(abs((left[li + n][1]["start"] + left[li + n][1]["end"] +
                                    right[ri + n][1]["start"] + right[ri + n][1]["end"]) / 4 - boundary)
                               for n in range(count))
                return (-count, distance, li, ri)

            li, ri, count = min(runs, key=run_key)
            seam = min(range(count), key=lambda n: abs((left[li + n][1]["start"] + left[li + n][1]["end"] +
                                                        right[ri + n][1]["start"] + right[ri + n][1]["end"]) / 4 - boundary))
            left_index, right_index = left[li + seam][0], right[ri + seam][0]
            record.update({"method": "common_token_run", "matched_tokens": [
                _stitch_token(left[li + n][1]["text"]) for n in range(count)],
                "seam_after_left_word": left_index, "seam_after_right_word": right_index})
            # Speech outside the common run can be a truncation or extra
            # context. Conflicting nonempty alternatives on BOTH sides are
            # unresolved recognition disagreement, retained in the receipt.
            conflicts = []
            for lpart, rpart in ((left[:li], right[:ri]), (left[li + count:], right[ri + count:])):
                if lpart and rpart:
                    conflicts.append({"left": [copy.deepcopy(word) for _, word in lpart],
                                      "right": [copy.deepcopy(word) for _, word in rpart]})
            selected = assembled[:left_index + 1] + incoming[right_index + 1:]
            removed = assembled[left_index + 1:] + incoming[:right_index + 1]
            unmatched_removed = [word for word in removed if _stitch_token(word["text"]) and not any(
                _stitch_token(word["text"]) == _stitch_token(kept["text"]) and
                abs((word["start"] + word["end"] - kept["start"] - kept["end"]) / 2) <= 1.25
                for kept in selected)]
            if conflicts or unmatched_removed:
                if not conflicts:
                    conflicts.append({"left": [copy.deepcopy(word) for _, word in left],
                                      "right": [copy.deepcopy(word) for _, word in right]})
                warning = {"code": "overlap_disagreement", "message":
                           "Recognizer chunks disagree in this overlap. The selected seam uses the left prefix and right continuation. Audition and correct it.",
                           "alternatives": conflicts, "unmatched_removed_words": copy.deepcopy(unmatched_removed)}
            assembled = selected
        else:
            coverage = max((word["end"] for word in assembled), default=overlap_start)
            # Do not discard a newly recognized word merely because its
            # midpoint is before the nominal chunk boundary. A word extending
            # past previous speech coverage is uncovered, even when it begins
            # slightly earlier than the previous result ends.
            retained = [word for word in incoming if word["end"] > coverage or word["start"] >= coverage]
            record.update({"method": "unmatched_preserve_uncovered" if left or right else "separate_speech",
                           "previous_speech_end": coverage,
                           "retained_right_overlap_words": [copy.deepcopy(word) for word in retained
                                                            if word["start"] < overlap_end]})
            if left or right:
                warning = {"code": "unmatched_overlap", "message":
                           "No reliable common text was found across this chunk overlap. Uncovered right-hand words were retained. Audition for missing or repeated speech.",
                           "alternatives": [{"left": [copy.deepcopy(word) for _, word in left],
                                             "right": [copy.deepcopy(word) for _, word in right]}]}
            assembled.extend(retained)
        if warning:
            warning = {**record, **warning}
            warnings.append(warning)
            for word in assembled:
                if word["end"] >= overlap_start and word["start"] <= overlap_end:
                    word.setdefault("assembly_warnings", []).append(warning["message"])
        boundaries.append(record)
        previous = chunk
    previous_start = 0.0
    for i, word in enumerate(assembled):
        word["id"] = word["index"] = i
        if word["start"] < previous_start:
            word["assembly_original_range"] = {"start": word["start"], "end": word["end"]}
            word["start"] = previous_start
            word["end"] = max(word["start"], word["end"])
            word.setdefault("timing_warnings", []).append(
                "Chunk seam produced overlapping word order. Start was clamped for editing; the original range is retained. Audition this boundary.")
        previous_start = word["start"]
    for warning in warnings:
        affected = [word for word in assembled
                    if word["end"] >= warning["overlap_start"] and word["start"] <= warning["overlap_end"]]
        warning["affected_word_ids"] = [word["id"] for word in affected]
        warning["selected_words"] = [{key: word[key] for key in ("id", "text", "start", "end", "recognition_chunk")}
                                     for word in affected]
    return assembled, {"assembly_version": ASSEMBLY_VERSION, "chunk_stitches": boundaries, "stitch_warnings": warnings}


def parse_whisper_json(data, duration, offset=0):
    if not isinstance(data, dict) or not isinstance(data.get("transcription"), list):
        raise ProjectError("The local recognizer returned an unreadable transcript")
    words = []
    previous = 0.0
    for segment in data["transcription"]:
        text = segment.get("text", "").strip()
        if not text or re.fullmatch(r"\[(?:_.*_|BLANK_AUDIO|MUSIC|APPLAUSE)\]", text, re.I):
            continue
        offsets = segment.get("offsets", {})
        try:
            raw_start = float(offsets["from"]) / 1000.0
            raw_end = float(offsets["to"]) / 1000.0
        except (KeyError, TypeError, ValueError):
            raise ProjectError("The local recognizer omitted word timing") from None
        if not math.isfinite(raw_start) or not math.isfinite(raw_end):
            raise ProjectError("The local recognizer returned invalid word timing")
        start = min(duration, max(previous, raw_start, 0.0))
        end = min(duration, max(start, raw_end))
        warnings = []
        if start != raw_start or end != raw_end:
            warnings.append("Recognizer timing was clamped to the source interval. Audition this boundary.")
        if end <= start:
            warnings.append("Recognizer returned a collapsed word time. Adjust and preview this cut boundary manually.")
        probabilities = [token.get("p") for token in segment.get("tokens", [])
                         if isinstance(token.get("p"), (int, float)) and token.get("id", 99999) < 50256]
        words.append({"id": len(words), "index": len(words), "text": text, "original": text,
                      "start": start + offset, "end": end + offset, "speaker": "s1",
                      "confidence": sum(probabilities) / len(probabilities) if probabilities else None,
                      "timing_warnings": warnings, "raw_offsets_ms": {"from": offsets["from"], "to": offsets["to"]}})
        previous = start
    return words


class RuntimePack:
    def __init__(self, path):
        self.path = Path(path).expanduser().resolve()
        self._lock = threading.Lock()
        self._fingerprint = None
        self._status = None

    def status(self):
        with self._lock:
            try:
                manifest_path = self.path / "manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if manifest.get("schema_version") != 1 or manifest.get("pack_id") != "magic-transcript-editor-en-small-q5_1-v1":
                    raise ProjectError("Unsupported model pack schema or identity")
                if manifest.get("runtime", {}).get("commit") != EXPECTED_RUNTIME_COMMIT:
                    raise ProjectError("This is not the pinned whisper.cpp runtime pack")
                if manifest.get("model", {}).get("sha256") != EXPECTED_MODEL_SHA256:
                    raise ProjectError("This is not the pinned English model pack")
                if manifest["runtime"].get("path") != "whisper-cli" or manifest["model"].get("path") != "ggml-small.en-q5_1.bin":
                    raise ProjectError("Runtime and model paths do not match the verified pack roles")
                required = {"whisper-cli": "runtime", "ggml-small.en-q5_1.bin": "model",
                            "licenses/whisper.cpp-MIT.txt": "license-notice", "licenses/openai-whisper-MIT.txt": "license-notice",
                            "licenses/GCC-runtime-copyright.txt": "license-notice", "licenses/GPL-3.0.txt": "license-notice",
                            "licenses/GCC-Runtime-Library-Exception-3.1.txt": "license-notice",
                            "model-sources.json": "pinned-provenance"}
                table = {item["path"]: item for item in manifest["files"]}
                if len(table) != len(manifest["files"]) or any(table.get(path, {}).get("role") != role for path, role in required.items()):
                    raise ProjectError("Required model, runtime or redistribution notice is missing from the checksum table")
                if table["ggml-small.en-q5_1.bin"].get("sha256") != EXPECTED_MODEL_SHA256:
                    raise ProjectError("The model checksum table does not match the pinned model")
                host = platform.machine()
                if manifest.get("platform", {}).get("architecture") != host:
                    raise ProjectError(f"The model runtime is for another architecture. This machine is {host}.")
                files = []
                for item in manifest["files"]:
                    relative = Path(item["path"])
                    target = (self.path / relative).resolve()
                    if relative.is_absolute() or self.path not in target.parents:
                        raise ProjectError("Invalid path in model pack manifest")
                    info = target.stat()
                    files.append((item, target, info.st_size, info.st_mtime_ns))
                fingerprint = (manifest_path.stat().st_mtime_ns, tuple((str(p), size, stamp) for _, p, size, stamp in files))
                if fingerprint != self._fingerprint:
                    for item, target, size, _ in files:
                        if size != item["size_bytes"] or sha256_file(target) != item["sha256"]:
                            raise ProjectError(f"Model pack checksum failed: {item['path']}. Restore the verified pack.")
                    self._fingerprint = fingerprint
                runtime = (self.path / manifest["runtime"]["path"]).resolve()
                model = (self.path / manifest["model"]["path"]).resolve()
                if self.path not in runtime.parents or self.path not in model.parents or not os.access(runtime, os.X_OK):
                    raise ProjectError("The packaged local recognizer is missing or not executable")
                self.manifest, self.executable, self.model = manifest, runtime, model
                self._status = {"ready": True, "model": "Whisper small.en Q5_1", "language": "English",
                                "platform": f"{platform.system()} {host}", "message": "Verified local model. No upload or remote fallback.",
                                "model_sha256": EXPECTED_MODEL_SHA256, "runtime_commit": EXPECTED_RUNTIME_COMMIT}
            except (OSError, ValueError, KeyError, TypeError) as error:
                self._status = {"ready": False, "model": "Whisper small.en Q5_1", "platform": f"{platform.system()} {platform.machine()}",
                                "message": str(error) if isinstance(error, ProjectError) else "Verified model pack not found. Install the offline pack documented in README."}
                self._fingerprint = None
            return dict(self._status)

    def transcribe(self, project, project_dir, update=None, cancel=None):
        status = self.status()
        if not status["ready"]:
            raise ProjectError(status["message"])
        project_dir = Path(project_dir)
        source = project_dir / project["media"]["file"]
        if not source.is_file() or sha256_file(source) != project["media"]["sha256"]:
            raise ProjectError("The source media is missing or its checksum changed")
        work = project_dir / ".work" / "transcription-v1"
        work.mkdir(parents=True, exist_ok=True)
        audio = work / "audio16k.wav"
        fingerprint = {"source_sha256": project["media"]["sha256"], "model_sha256": EXPECTED_MODEL_SHA256,
                       "runtime_commit": EXPECTED_RUNTIME_COMMIT, "chunk_seconds": 300, "overlap_seconds": 1,
                       "audio_preparation": "source-relative first_pts=0; mono16k PCM; pad/trim to source duration v2",
                       "alignment": "whisper.cpp word segmentation, standard estimated token timing"}
        journal = work / "resume.json"
        try:
            saved = json.loads(journal.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = None
        if saved != fingerprint:
            for path in work.glob("chunk-*"):
                if path.is_file():
                    path.unlink()
            audio.unlink(missing_ok=True)
            atomic_json(journal, fingerprint)
        if not audio.exists():
            if update:
                update(.01, "Preparing mono audio locally")
            temporary = audio.with_name("audio16k.partial.wav")
            extract_audio(source, temporary, cancel=cancel,
                          progress=(lambda value: update(value * .03, "Preparing mono audio locally")) if update else None,
                          duration=project["media"]["duration"])
            os.replace(temporary, audio)
        started = time.monotonic()
        recognized_chunks, receipts, resumed = [], [], 0
        with wave.open(str(audio), "rb") as source_audio:
            if source_audio.getframerate() != 16000 or source_audio.getnchannels() != 1 or source_audio.getsampwidth() != 2:
                raise ProjectError("Prepared transcription audio is invalid. Preserve the project and retry preparation.")
            duration = source_audio.getnframes() / 16000
            chunks = math.ceil(duration / 300)
            for chunk in range(chunks):
                if cancel and cancel.is_set():
                    raise Cancelled("Transcription cancelled. Completed five-minute chunks are saved for Resume.")
                start, end = chunk * 300.0, min(duration, (chunk + 1) * 300.0)
                read_start, read_end = max(0, start - 1), min(duration, end + 1)
                result_path = work / f"chunk-{chunk:04d}.json"
                receipt_path = work / f"chunk-{chunk:04d}.receipt.json"
                ready = False
                if result_path.exists() and receipt_path.exists():
                    try:
                        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                        ready = receipt.get("sha256") == sha256_file(result_path) and receipt.get("fingerprint") == fingerprint
                    except (OSError, ValueError):
                        pass
                if ready:
                    resumed += 1
                else:
                    if update:
                        update(.03 + .94 * chunk / chunks, f"Transcribing chunk {chunk + 1} of {chunks} locally. Completed chunks are recoverable.")
                    chunk_audio = work / f"chunk-{chunk:04d}.wav"
                    source_audio.setpos(round(read_start * 16000))
                    with wave.open(str(chunk_audio), "wb") as destination:
                        destination.setnchannels(1)
                        destination.setsampwidth(2)
                        destination.setframerate(16000)
                        remaining = round((read_end - read_start) * 16000)
                        while remaining:
                            frame_count = min(16000 * 10, remaining)
                            destination.writeframes(source_audio.readframes(frame_count))
                            remaining -= frame_count
                    output_prefix = work / f"chunk-{chunk:04d}.recognition"
                    command = [str(self.executable), "-m", str(self.model), "-f", str(chunk_audio), "-l", "en", "-t", "2",
                               "-ojf", "-ml", "1", "-sow", "-of", str(output_prefix)]
                    chunk_started = time.monotonic()
                    try:
                        run_command(command, work / f"chunk-{chunk:04d}.log", cancel=cancel,
                                    progress=(lambda value, part=chunk: update(.03 + .94 * (part + value) / chunks,
                                              f"Transcribing chunk {part + 1} of {chunks} locally. Completed chunks are recoverable.")) if update else None,
                                    expected_seconds=read_end - read_start)
                        raw_path = Path(str(output_prefix) + ".json")
                        raw = json.loads(raw_path.read_text(encoding="utf-8"))
                        parse_whisper_json(raw, read_end - read_start, read_start)
                        os.replace(raw_path, result_path)
                        receipt = {"chunk": chunk, "start": start, "end": end, "read_start": read_start, "read_end": read_end,
                                   "completed_at": utcnow(), "elapsed_seconds": time.monotonic() - chunk_started,
                                   "sha256": sha256_file(result_path), "fingerprint": fingerprint, "command": command}
                        atomic_json(receipt_path, receipt)
                    finally:
                        chunk_audio.unlink(missing_ok=True)
                raw = json.loads(result_path.read_text(encoding="utf-8"))
                chunk_words = parse_whisper_json(raw, read_end - read_start, read_start)
                recognized_chunks.append({"chunk": chunk, "start": start, "end": end,
                                          "read_start": read_start, "read_end": read_end, "words": chunk_words})
                receipts.append(json.loads(receipt_path.read_text(encoding="utf-8")))
                if update:
                    update(.03 + .94 * (chunk + 1) / chunks, f"Saved chunk {chunk + 1} of {chunks}")
        words, assembly = stitch_chunk_words(recognized_chunks)
        assembly_inputs = {"assembly_version": ASSEMBLY_VERSION, "chunk_sha256": [receipt["sha256"] for receipt in receipts]}
        assembly["assembly_fingerprint"] = hashlib.sha256(
            json.dumps(assembly_inputs, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        atomic_json(work / "assembly.json", {**assembly_inputs, **assembly, "word_count": len(words)})
        if not words:
            raise ProjectError("No speech was recognized. Your source is preserved; check the audio and try another recording.")
        metadata = {"model": status["model"], "model_sha256": EXPECTED_MODEL_SHA256, "runtime_commit": EXPECTED_RUNTIME_COMMIT,
                    "language": "en", "alignment": fingerprint["alignment"], "elapsed_this_run_seconds": time.monotonic() - started,
                    "recognized_seconds": duration, "resumed_chunks": resumed, "chunks": len(receipts),
                    "chunk_receipts": receipts, **assembly, "timing_warning_words": sum(bool(w["timing_warnings"]) for w in words),
                    "assembly_warning_words": sum(bool(w.get("assembly_warnings")) for w in words),
                    "speaker_method": "manual assignment; no automatic diarization", "network": "local paths only; no remote model fallback"}
        return words, metadata
