#!/usr/bin/env python3
"""Exercise real local recognition on two original synthetic voice fixtures.

This compares recognizer text with generator input, not human pronunciation or
an audited speech transcript. It writes only the explicitly new evidence root.
It does not import into or edit an application project, start a server, install
software, download a model, or bundle the speech generator or its voice assets.
"""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import unicodedata


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from magic_transcript_editor import domain  # noqa: E402
from magic_transcript_editor.media import probe_media, sha256_file  # noqa: E402
from magic_transcript_editor.transcription import RuntimePack  # noqa: E402


# Original test prose. Its text is provided under the repository's MIT license.
TEXT = (
    "Magic Hour is testing a local transcript editor. This is a synthetic voice fixture, "
    "with no recording of a person. Audapolis and StoryToolkitAI are software names in this test. "
    "Nikola Danaylov interviews Richard Stallman about free software. The GNU system appears in the example. "
    "A developer reads SQL while another developer runs FFmpeg. Please keep the words Magic Hour together "
    "when the editor seeks. Correcting Audapolis in the transcript must not alter the sound. "
    "Restoring StoryToolkitAI after a cut must bring back the same source interval. "
    "Select Nikola Danaylov, then undo the cut. Leave Richard Stallman in the original recording. "
    "Export the GNU sentence with its caption. Check SQL and FFmpeg again at the end. "
    "Text changes are separate from media removal.\n"
)
TERMS = ("Magic Hour", "Audapolis", "StoryToolkitAI", "Nikola Danaylov", "Richard Stallman", "GNU", "SQL", "FFmpeg")
TOKEN = re.compile(r"[^\W_]+(?:['’][^\W_]+)*", re.UNICODE)


def now():
    return datetime.now(timezone.utc).isoformat()


def tokens(text):
    return [unicodedata.normalize("NFKC", item.group()).casefold().replace("’", "'") for item in TOKEN.finditer(text)]


def align(reference, actual):
    """Minimum token edit distance; ties prefer substitution, deletion, insertion."""
    table = [[0] * (len(actual) + 1) for _ in range(len(reference) + 1)]
    for i in range(len(reference) + 1):
        table[i][0] = i
    for j in range(len(actual) + 1):
        table[0][j] = j
    for i in range(1, len(reference) + 1):
        for j in range(1, len(actual) + 1):
            table[i][j] = min(table[i - 1][j - 1] + (reference[i - 1] != actual[j - 1]),
                              table[i - 1][j] + 1, table[i][j - 1] + 1)
    result = []
    i, j = len(reference), len(actual)
    while i or j:
        if i and j and table[i][j] == table[i - 1][j - 1] + (reference[i - 1] != actual[j - 1]):
            result.append({"operation": "match" if reference[i - 1] == actual[j - 1] else "substitute",
                           "reference_index": i - 1, "actual_index": j - 1, "reference": reference[i - 1], "actual": actual[j - 1]})
            i -= 1
            j -= 1
        elif i and table[i][j] == table[i - 1][j] + 1:
            result.append({"operation": "delete", "reference_index": i - 1, "actual_index": None,
                           "reference": reference[i - 1], "actual": None})
            i -= 1
        else:
            result.append({"operation": "insert", "reference_index": None, "actual_index": j - 1,
                           "reference_cursor": i, "reference": None, "actual": actual[j - 1]})
            j -= 1
    return list(reversed(result)), table[-1][-1]


def write(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False)
        stream.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "evidence/pronunciation")
    parser.add_argument("--pack-dir", type=Path, default=ROOT / "model-pack")
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists():
        raise SystemExit("The evidence root must be new. Choose a different --output; no existing results are overwritten.")
    generator = shutil.which("espeak-ng")
    if not generator:
        raise SystemExit("Existing espeak-ng prerequisite is unavailable. This verifier never installs or downloads it.")
    pack = RuntimePack(args.pack_dir)
    status = pack.status()
    if not status["ready"]:
        raise SystemExit(status["message"])
    output.mkdir(parents=True)
    (output / "reference.txt").write_text(TEXT, encoding="utf-8")
    version = subprocess.run([generator, "--version"], check=True, capture_output=True, text=True).stdout.strip()
    cancel = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: cancel.set())
    reference = tokens(TEXT)
    run = {"started_at_utc": now(), "status": "running", "script_sha256": sha256_file(Path(__file__)),
           "scope": "Actual local model output versus original generator text on synthetic speech; no human speech, pronunciation score or proprietary comparison.",
           "source_text": {"path": "reference.txt", "sha256": sha256_file(output / "reference.txt"), "license": "MIT", "normalized_tokens": reference},
           "generator": {"name": "eSpeak NG", "version": version, "executable": generator, "sha256": sha256_file(Path(generator)),
                         "upstream": "https://github.com/espeak-ng/espeak-ng", "code_license": "GPL-3.0-or-later with separately noticed files in the installed package",
                         "notice_file": "/usr/share/doc/espeak-ng/copyright", "bundled_in_app_or_model_pack": False,
                         "generated_audio_redistribution_rights": "Not independently concluded. Local test provenance is recorded; do not infer a universal output license from the code license."},
           "model_pack": status, "cases": []}
    try:
        for voice, rate in (("en-us", 150), ("en-gb", 195)):
            if cancel.is_set():
                raise RuntimeError("Verification cancelled before the next owned recognition run")
            case_dir = output / f"{voice}-{rate}"
            case_dir.mkdir()
            source = case_dir / "fixture.wav"
            command = [generator, "-v", voice, "-s", str(rate), "-b", "1", "-w", str(source), "-f", str(output / "reference.txt")]
            generated_at = now()
            generated = subprocess.run(command, check=True, capture_output=True, text=True, timeout=20)
            (case_dir / "generator.log").write_text(generated.stdout + generated.stderr, encoding="utf-8")
            media = probe_media(source)
            if not 30 <= media["duration"] <= 120:
                raise RuntimeError(f"Synthetic source duration outside the bounded 30–120 second plan: {media['duration']}")
            media["file"] = source.name
            project = domain.new_project(f"pronunciation-{voice}-{rate}", f"Synthetic pronunciation fixture {voice} {rate}", media)
            write(case_dir / "input-project.json", project)
            started = time.monotonic()
            updates = []
            def update(progress, message):
                updates.append({"at_utc": now(), "progress": progress, "message": message})
                if not updates[:-1] or message != updates[-2]["message"]:
                    print(json.dumps({"case": case_dir.name, **updates[-1]}), flush=True)
            timer = threading.Timer(360, cancel.set)
            timer.daemon = True
            timer.start()
            try:
                words, metadata = pack.transcribe(project, case_dir, update=update, cancel=cancel)
            finally:
                timer.cancel()
            elapsed = time.monotonic() - started
            recognized = domain.set_transcript(project, words, metadata)
            write(case_dir / "recognized-project.json", recognized)
            write(case_dir / "progress.json", updates)
            actual = []
            for word in words:
                for token in tokens(word["text"]):
                    actual.append({"token": token, "word_id": word["id"], "text": word["text"], "start": word["start"], "end": word["end"]})
            alignment, distance = align(reference, [item["token"] for item in actual])
            for operation in alignment:
                if operation["actual_index"] is not None:
                    operation["actual_word"] = actual[operation["actual_index"]]
            counts = Counter(item["operation"] for item in alignment)
            terms = []
            reference_spans = list(TOKEN.finditer(TEXT))
            for term in TERMS:
                for match in re.finditer(re.escape(term), TEXT):
                    indexes = [i for i, span in enumerate(reference_spans) if span.start() >= match.start() and span.end() <= match.end()]
                    related = [item for item in alignment if item["reference_index"] in indexes or
                               (item["operation"] == "insert" and min(indexes) < item["reference_cursor"] <= max(indexes) + 1)]
                    terms.append({"term": term, "character_span": [match.start(), match.end()], "reference_indexes": indexes,
                                  "operations": related, "exact_generator_token_match": all(item["operation"] == "match" for item in related)})
            case = {"case": case_dir.name, "voice": voice, "approximate_rate_wpm": rate, "generated_at_utc": generated_at,
                    "generator_command": command, "source": media, "recognition_elapsed_seconds": elapsed,
                    "recognizer": metadata, "source_sha256_after_recognition": sha256_file(source),
                    "normalized_reference_token_count": len(reference), "normalized_actual_token_count": len(actual),
                    "generator_text_edit_distance": distance, "generator_text_edit_ratio": distance / len(reference),
                    "counts": dict(counts), "normalization": "Unicode NFKC, case fold, normalize apostrophe; strip punctuation without acronym expansion or CamelCase splitting.",
                    "interpretation": "A descriptive generator-text mismatch, not human-audited WER. TTS realization, pronunciation and orthographic conventions can contribute; neither voice nor rate effect is isolated.",
                    "actual_tokens_with_source_words": actual, "word_alignment": alignment, "term_occurrences": terms,
                    "raw_json": ".work/transcription-v1/chunk-0000.json"}
            if case["source_sha256_after_recognition"] != media["sha256"]:
                raise RuntimeError("The owned synthetic source changed during recognition")
            write(case_dir / "result.json", case)
            (case_dir / "recognized.txt").write_text(" ".join(word["text"] for word in words) + "\n", encoding="utf-8")
            run["cases"].append({key: case[key] for key in ("case", "voice", "approximate_rate_wpm", "recognition_elapsed_seconds", "normalized_reference_token_count", "normalized_actual_token_count", "generator_text_edit_distance", "generator_text_edit_ratio", "counts")})
            print(json.dumps(run["cases"][-1]), flush=True)
        run["status"] = "complete"
    except BaseException as error:
        run["status"] = "cancelled" if cancel.is_set() else "failed"
        run["error"] = str(error)
        raise
    finally:
        run["finished_at_utc"] = now()
        write(output / "receipt.json", run)
    files = [{"path": str(path.relative_to(output)), "bytes": path.stat().st_size, "sha256": sha256_file(path)}
             for path in sorted(output.rglob("*")) if path.is_file()]
    write(output / "SHA256-manifest.json", {"files": files, "scope": "Manifest excludes its own self-hash."})
    print(json.dumps({"output": str(output), "status": run["status"], "files": len(files)}), flush=True)


if __name__ == "__main__":
    main()
