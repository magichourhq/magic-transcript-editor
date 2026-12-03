"""Comparison invariants on tiny synthetic JSON and non-media source markers."""
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("recognition_comparison", ROOT / "scripts/compare_recognition_runs.py")
comparison = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(comparison)


def save(path, value):
    Path(path).write_text(json.dumps(value))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class RecognitionRunComparisonTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mte-recognition-comparison-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.left = self.make_run("left")
        self.right = self.make_run("right")

    def make_run(self, name, words=None):
        root = self.directory / name
        (root / "media").mkdir(parents=True)
        (root / "media/source.bin").write_bytes(b"Explicit synthetic non-media source bytes")
        words = words or [{"id": 0, "original": "yes", "text": "yes", "start": 0, "end": 1},
                          {"id": 1, "original": "now", "text": "now", "start": 1, "end": 2}]
        project = {"id": name, "revision": 0, "media": {"file": "media/source.bin", "duration": 10,
                   "sha256": sha(root / "media/source.bin")}, "words": words, "edits": {},
                   "transcription": {"model": "synthetic metadata", "model_sha256": "a" * 64,
                   "runtime_commit": "b" * 40, "alignment": "synthetic anchors", "chunks": 1,
                   "recognized_seconds": 10, "timing_warning_words": 0}}
        save(root / "project.json", project)
        self.raw(root)
        return root

    def raw(self, root, *, payload=None, model_path="/same/local/model", fingerprint_change=None):
        project = json.loads((root / "project.json").read_text())
        work = root / ".work/transcription-v1"
        work.mkdir(parents=True, exist_ok=True)
        raw = {"params": {"model": model_path}, "transcription": payload or [{"text": "synthetic raw output"}]}
        save(work / "chunk-0000.json", raw)
        fingerprint = {"source_sha256": project["media"]["sha256"], "model_sha256": "a" * 64,
                       "runtime_commit": "b" * 40, "alignment": "synthetic anchors"}
        fingerprint.update(fingerprint_change or {})
        receipt = {"chunk": 0, "start": 0, "end": 10, "read_start": 0, "read_end": 10,
                   "fingerprint": fingerprint, "sha256": sha(work / "chunk-0000.json"),
                   "command": [str(root / "whisper-cli"), "unexecuted synthetic metadata"]}
        save(work / "chunk-0000.receipt.json", receipt)
        project["transcription"]["chunk_receipts"] = [receipt]
        save(root / "project.json", project)

    def change(self, root, mutate):
        project = json.loads((root / "project.json").read_text())
        mutate(project)
        save(root / "project.json", project)

    def compare(self, **kwargs):
        return comparison.compare(self.left, self.right, require_raw=True, **kwargs)

    def test_identical_bytes_in_distinct_source_files_are_comparable(self):
        result = self.compare()
        self.assertTrue(result["assembled_original_anchors_equal"])
        self.assertTrue(result["raw_chunk_comparison"]["all_raw_bytes_equal"])
        self.assertEqual(result["matched_original_tokens"], 2)

    def test_different_actual_sources_are_rejected_even_with_updated_metadata(self):
        (self.right / "media/source.bin").write_bytes(b"Different synthetic source")
        self.change(self.right, lambda p: p["media"].update(sha256=sha(self.right / "media/source.bin")))
        self.raw(self.right)
        with self.assertRaisesRegex(ValueError, "same actual source"):
            self.compare()

    def test_source_bytes_must_match_declared_checksum(self):
        (self.right / "media/source.bin").write_bytes(b"Changed without receipt")
        with self.assertRaisesRegex(ValueError, "Actual source bytes"):
            self.compare()

    def test_equal_text_with_changed_boundaries_is_reported_exactly(self):
        self.change(self.right, lambda p: p["words"][0].update(start=.125, end=1.25))
        result = self.compare()
        self.assertTrue(result["assembled_text_equal"])
        self.assertFalse(result["assembled_original_anchors_equal"])
        self.assertEqual(result["matched_anchor_differences"][0]["start_delta_seconds"], .125)
        self.assertEqual(result["matched_anchor_differences"][0]["end_delta_seconds"], .25)

    def test_insertions_and_repeated_words_use_monotonic_text_not_global_ids(self):
        left = [{"id": i, "original": t, "text": t, "start": i, "end": i + .5}
                for i, t in enumerate(["yes", "yes", "now"])]
        right = [{"id": 100 + i, "original": t, "text": t, "start": i, "end": i + .5}
                 for i, t in enumerate(["yes", "extra", "yes", "now"])]
        self.change(self.left, lambda p: p.update(words=left))
        self.change(self.right, lambda p: p.update(words=right))
        result = self.compare()
        self.assertEqual(result["matched_original_tokens"], 3)
        self.assertEqual(result["text_differences"][0]["operation"], "insert")
        self.assertEqual([x["original"] for x in result["text_differences"][0]["right_words"]], ["extra"])
        self.assertEqual(self.compare()["text_differences"], result["text_differences"])

    def test_corrections_and_mutable_display_text_are_excluded(self):
        def edit(p):
            p["edits"] = {"corrections": {"0": "invented correction"}, "cuts": [{"start": 0, "end": 1}]}
            p["words"][0]["text"] = "different display"
        self.change(self.right, edit)
        result = self.compare()
        self.assertTrue(result["assembled_original_anchors_equal"])
        self.assertEqual(result["right"]["counts"]["stored_text_differs_from_original_words"], 1)

    def test_nonfinite_negative_reversed_or_outside_timestamps_are_rejected(self):
        original = (self.right / "project.json").read_bytes()
        for change in ({"start": float("nan")}, {"end": float("inf")}, {"start": -1},
                       {"start": 2, "end": 1}, {"end": 11}, {"start": True}):
            with self.subTest(change=change):
                (self.right / "project.json").write_bytes(original)
                self.change(self.right, lambda p: p["words"][0].update(change))
                with self.assertRaises(ValueError):
                    self.compare()

    def test_corrupt_raw_chunk_is_rejected(self):
        save(self.right / ".work/transcription-v1/chunk-0000.json", {"transcription": [{"text": "changed"}]})
        with self.assertRaisesRegex(ValueError, "Raw chunk checksum"):
            self.compare()

    def test_local_receipt_must_match_project_and_actual_source_fingerprint(self):
        path = self.right / ".work/transcription-v1/chunk-0000.receipt.json"
        receipt = json.loads(path.read_text())
        receipt["fingerprint"]["source_sha256"] = "f" * 64
        save(path, receipt)
        with self.assertRaisesRegex(ValueError, "receipt differs"):
            self.compare()
        self.raw(self.right, fingerprint_change={"source_sha256": "f" * 64})
        with self.assertRaisesRegex(ValueError, "fingerprint disagrees"):
            self.compare()

    def test_same_raw_different_assembly_remains_an_output_difference(self):
        self.change(self.right, lambda p: p["words"].append({"id": 2, "original": "extra", "text": "extra", "start": 2, "end": 3}))
        self.change(self.right, lambda p: p["transcription"].update(assembly_version="new assembler", assembly_fingerprint="c" * 64))
        self.raw(self.right, fingerprint_change={"audio_preparation": "different recorded recipe"})
        result = self.compare()
        self.assertTrue(result["raw_chunk_comparison"]["all_raw_bytes_equal"])
        self.assertTrue(result["raw_chunk_comparison"]["all_recognition_payloads_equal"])
        self.assertFalse(result["assembled_text_equal"])
        self.assertIn("assembly_version", result["provenance_differences"])
        self.assertFalse(result["raw_chunk_comparison"]["chunks"][0]["fingerprint_equal"])
        self.assertEqual(result["raw_chunk_comparison"]["chunks"][0]["fingerprint_differences"]["audio_preparation"],
                         {"left": None, "right": "different recorded recipe", "left_recorded": False, "right_recorded": True})

    def test_local_json_path_changes_are_not_recognition_payload_changes(self):
        self.raw(self.right, model_path="/different/install/model")
        result = self.compare()["raw_chunk_comparison"]
        self.assertFalse(result["all_raw_bytes_equal"])
        self.assertTrue(result["all_recognition_payloads_equal"])
        self.assertFalse(result["chunks"][0]["raw_metadata_equal"])

    def test_distant_repeated_token_matches_are_excluded_from_timing_summary(self):
        self.change(self.right, lambda p: p["words"][1].update(start=8, end=9))
        result = self.compare(timing_bound=1)
        self.assertEqual(result["timing_summary"]["excluded_distant_matches"], 1)
        self.assertEqual(result["timing_summary"]["start_delta"]["count"], 1)
        self.assertFalse(result["matched_anchor_differences"][0]["within_timing_summary_bound"])

    def test_missing_raw_evidence_cannot_become_raw_equality(self):
        shutil.rmtree(self.right / ".work")
        with self.assertRaisesRegex(ValueError, "raw chunk evidence required"):
            self.compare()
        result = comparison.compare(self.left, self.right)
        self.assertIsNone(result["raw_chunk_comparison"]["all_recognition_payloads_equal"])

    def test_explicit_original_work_dir_supports_a_reopened_project(self):
        original_work = self.directory / "retained-original-work"
        (self.right / ".work/transcription-v1").rename(original_work)
        result = self.compare(right_work=original_work)
        self.assertTrue(result["raw_chunk_comparison"]["all_recognition_payloads_equal"])

    def test_missing_original_field_uses_and_discloses_immutable_text_fallback(self):
        self.change(self.right, lambda p: p["words"][0].pop("original"))
        result = self.compare()
        self.assertTrue(result["assembled_original_anchors_equal"])
        self.assertEqual(result["right"]["counts"]["fallback_to_immutable_text_words"], 1)

    def test_existing_output_is_never_overwritten(self):
        output = self.directory / "keep.json"
        output.write_bytes(b"preserve existing output")
        with self.assertRaises(FileExistsError):
            comparison.write_report(output, {"synthetic": True})
        self.assertEqual(output.read_bytes(), b"preserve existing output")


if __name__ == "__main__":
    unittest.main()
