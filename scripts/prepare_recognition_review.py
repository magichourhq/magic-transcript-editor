#!/usr/bin/env python3
"""Derive a bounded review queue from pinned actual recognition output.

Read-only with respect to app projects/media. No recognition, network call,
speech synthesis, listening claim, or word-error-rate calculation is performed.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from magic_transcript_editor.domain import view_project  # noqa: E402


SOURCE_SHA = "e0f2f50065a8cbd9dfd3560bfb9f28443a030f1b249e2a3897c8edaf24f4565f"
BASELINE_SHA = "0e067be4eece38a5bfad46d77ba7f09e1afe8084cf651c3d6ae014bc8a8d177e"
CUT_SHA = "31018fbeb16654056e9dc0d8e654253ecc503c20ab8b8b7822c4e2662cb56731"


def digest(path):
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def record(word):
    return {key: word[key] for key in ("id", "text", "start", "end", "confidence", "timing_warnings") if key in word}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "evidence/recognition-review.json")
    parser.add_argument("--comparison-project", type=Path,
                        default=ROOT / "data/projects/d6a0404767ac4ad7/project.json")
    args = parser.parse_args()
    if args.output.exists():
        raise SystemExit("Refusing to overwrite an existing review receipt. Choose a new --output path.")
    paths = {"fixture": ROOT / "benchmark/fixture-30m.mp4",
             "baseline": ROOT / "evidence/interview-transcript-baseline.json",
             "r11": ROOT / "evidence/frozen-cut-project-r11.json"}
    expected = {"fixture": SOURCE_SHA, "baseline": BASELINE_SHA, "r11": CUT_SHA}
    observed = {name: digest(path) for name, path in paths.items()}
    if observed != expected:
        raise SystemExit(f"Pinned input checksum mismatch: {observed}")
    baseline = json.loads(paths["baseline"].read_text())
    cut = json.loads(paths["r11"].read_text())
    words = baseline["words"]
    view = view_project(cut)
    candidate = next(word for word in words if word["id"] == 3101)
    if (candidate["text"], candidate["start"], candidate["end"]) != ("their", 1289.26, 1289.56):
        raise SystemExit("Pinned correction candidate no longer matches the actual baseline")
    current_word = next(word for word in view["words"] if word["id"] == candidate["id"])
    retained = [word for word in view["words"] if not word["cut"]]
    proposals = [
        {"name": "question-and-sentence-complete", "ranges": [[3.04, 11.44], [11.56, 121.68], [600, 689.2], [1199.4, 1294.0]],
         "reason": "Preserve the question and start of the definition, remove only the estimated turn separator, and finish the later clip sentences. Preferred transcript-based proposal; not an auditioned boundary."},
        {"name": "question-complete-with-recovered-we", "ranges": [[3.04, 11.44], [11.56, 121.68], [600, 689.2], [1199.0, 1294.0]],
         "reason": "Also include the start of the We token recovered by the current assembler. Its time overlaps the preceding is token; this optional join needs listening."},
        {"name": "minimal-compensation", "ranges": [[3.04, 9.84], [12.72, 121.68], [600, 690.08], [1199.4, 1294.0]],
         "reason": "Earlier endpoint-only alternative. It retains the clipped first question/answer and incomplete third endpoint, so it is less coherent than the question-complete proposal."},
        {"name": "sentence-end-compensation", "ranges": [[3.04, 9.84], [12.72, 121.68], [600, 689.2], [1199.4, 1294.0]],
         "reason": "Earlier endpoint-only alternative near 300 seconds. It improves later endings but still retains the clipped first question/answer."},
    ]
    for proposal in proposals:
        proposal["expected_seconds"] = round(sum(end - start for start, end in proposal["ranges"]), 3)
        proposal["difference_from_300_seconds"] = round(proposal["expected_seconds"] - 300, 3)
        proposal["status"] = "proposed editorial amendment; not applied or human auditioned"
        proposal["all_endpoints_on_25fps_grid"] = all(abs(value * 25 - round(value * 25)) < 1e-8 for pair in proposal["ranges"] for value in pair)
    comparison = None
    if args.comparison_project.exists():
        other = json.loads(args.comparison_project.read_text())
        matches = [word for word in other["words"] if word["text"] == "their" and word["start"] == 1289.26 and word["end"] == 1289.56]
        if len(matches) != 1 or other["media"]["sha256"] != SOURCE_SHA:
            raise SystemExit("Comparison project does not contain exactly the same source-time candidate")
        comparison = {"project_id": other["id"], "project_sha256_at_read": digest(args.comparison_project),
                      "word_count": len(other["words"]), "candidate": record(matches[0]),
                      "overlap_words_near_final_clip_start": [record(word) | {"assembly_warnings": word.get("assembly_warnings", [])}
                                                              for word in other["words"] if 1198.9 <= word["start"] < 1202],
                      "warning": "IDs are project-specific. Match source hash and original times before editing another run."}
    frame_observations = [
        (1.0, "Stallman close-up; mouth open."),
        (3.2, "Two-shot; both participants visible."),
        (5.5, "Two-shot; Danaylov gestures with an open hand while facing Stallman."),
        (8.8, "Two-shot; Danaylov gestures with an open hand; Stallman watches."),
        (10.8, "Two-shot; Stallman is gesturing with mouth open before the model's question-end timestamp."),
        (11.0, "Stallman close-up after the camera change."),
        (11.52, "Stallman close-up; gestures visible."),
        (12.8, "Stallman close-up; gestures visible."),
    ]
    frames = []
    for seconds, observation in frame_observations:
        command = ["ffmpeg", "-v", "error", "-threads", "2", "-ss", str(seconds), "-i", str(paths["fixture"]),
                   "-frames:v", "1", "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1"]
        result = subprocess.run(command, check=True, capture_output=True, timeout=20)
        frames.append({"fixture_seconds": seconds, "jpeg_sha256": hashlib.sha256(result.stdout).hexdigest(),
                       "visual_observation": observation, "audio_claim": None})
    payload = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "scope": "Bounded manual review preparation from actual local output. No app/project/media mutation; no human audio audition.",
        "inputs": {name: {"path": str(path.relative_to(ROOT)), "sha256": observed[name]} for name, path in paths.items()},
        "baseline": {"project_id": baseline["id"], "word_count": len(words), "recognition": baseline["transcription"],
                     "timing_warning_words": sum(bool(word.get("timing_warnings")) for word in words)},
        "r11": {"revision": cut["revision"], "ranges": view["ranges"], "duration_seconds": view["duration"],
                "retained_words": len(retained), "retained_timing_warning_words": sum(bool(word.get("timing_warnings")) for word in retained)},
        "correction_candidate": {
            "status": "secondary-reference-supported; exact spoken token and pronunciation not human-confirmed",
            "baseline_word": record(candidate), "retained_in_r11": not current_word["cut"],
            "r11_edit_start_seconds": round(209.72 + candidate["start"] - 1199.4, 3),
            "r11_edit_end_seconds": round(209.72 + candidate["end"] - 1199.4, 3),
            "suggested_text": "the", "suggestion_is_not_applied": True,
            "reference": {"url": "https://trisquel.info/en/forum/stallman-talk", "post_number": 5,
                          "author": "loldier", "posted_display_time": "2016-05-01 05:47", "verified_utc_date": "2026-12-02",
                          "short_quote": "The free software movement", "kind": "community member's secondary quotation",
                          "same_interview_link": "https://www.singularityweblog.com/richard-stallman-singularity-free-software/",
                          "limits": "The quotation is edited and omits surrounding words. It supports a candidate correction but is not an independently audited verbatim transcript."},
            "context_words": [record(word) for word in words if 3093 <= word["id"] <= 3112],
            "existing_audio_evidence": "evidence/correction-candidate-1287-1294.wav",
            "original_interview_seconds": [1409.26, 1409.56],
            "review_prompt": "Listen to fixture1287-1294. Record whether the article is the or their, or mark unclear. Do not treat model confidence as calibrated correctness.",
        },
        "same_source_comparison": comparison,
        "final_sentence_endpoint": {"word": record(words[3112]), "source_seconds": 1294.0, "original_interview_seconds": 1414.0,
                                    "added_seconds_vs_r11": 4.16, "newly_retained_baseline_word_ids": list(range(3103, 3113)),
                                    "warning": "Sentence ending is inferred from model punctuation; actual audio/timing and the other joins still require audition."},
        "proposed_amendments": proposals,
        "boundary_review": {
            "frozen_camera_candidate_seconds": 10.975, "model_question_end_seconds": 11.46, "model_answer_start_seconds": 11.55,
            "baseline_word_window": [record(word) for word in words if 23 <= word["id"] <= 33],
            "r11_removed_source_range": [9.84, 12.72], "r11_removed_baseline_word_ids": [25, 26, 27, 28, 29, 30],
            "r11_editorial_limit": "The question ends at misconceptions and, and the answer resumes at definition. Successful media export does not make that first join sentence-complete.",
            "preferred_proposed_boundary_cut": {"source_seconds": [11.44, 11.56], "removed_seconds": .12,
                                                "model_word_edge_overlap_ms": {"question_it_end_trimmed": 20, "answer_The_start_trimmed": 10},
                                                "status": "proposed; model estimates and frame rounding, not confirmed silence"},
            "bounded_inferred_speaker_windows": [
                {"baseline_word_ids": [0, 7], "source_seconds": [0, 2.98], "inferred_name": "Richard Stallman"},
                {"baseline_word_ids": [9, 27], "source_seconds": [3.04, 11.46], "inferred_name": "Nikola Danaylov"},
                {"baseline_word_ids": [29, 43], "source_seconds": [11.55, 19.34], "inferred_name": "Richard Stallman"},
            ],
            "unassigned_punctuation_ids": [8, 28], "frame_observations": frames,
            "limits": "Roles, question/answer text and sampled pictures support bounded inferred labels. No exact voice transition, overlap, audio quality or remaining interview speaker assignment is confirmed.",
        },
        "unknown_metrics": {"human_corrected_word_count": None, "word_error_rate": None, "phonetic_pronunciation_score": None,
                            "human_boundary_offset_ms": None, "human_cleanup_minutes": None, "descript_output_or_time": None},
    }
    if (ROOT / payload["correction_candidate"]["existing_audio_evidence"]).exists():
        payload["correction_candidate"]["existing_audio_sha256"] = digest(ROOT / payload["correction_candidate"]["existing_audio_evidence"])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    print(json.dumps({"output": str(args.output), "sha256": digest(args.output),
                      "candidate_baseline_id": candidate["id"], "proposed_seconds": [proposal["expected_seconds"] for proposal in proposals]}))


if __name__ == "__main__":
    main()
