"""Offline workflow protocol checks; synthetic anchors are not ASR evidence."""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from magic_transcript_editor import domain

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("offline_workflow_target", ROOT / "scripts/verify_offline_install.py")
verifier = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verifier)


class DomainAPI:
    def __init__(self):
        media = {"name": "synthetic.mp4", "file": "source.mp4", "duration": 12.0,
                 "fps": 25.0, "fps_fraction": "25/1", "has_video": True, "has_audio": True,
                 "width": 160, "height": 90, "sha256": "0" * 64}
        words = [{"id": i, "index": i, "text": f"word{i}", "original": f"word{i}",
                  "start": i + .1, "end": i + .9, "speaker": "s1"} for i in range(12)]
        self.raw = domain.set_transcript(domain.new_project("synthetic", "Synthetic protocol", media),
                                         words, {"status": "complete", "model": "synthetic-test-only"})
        self.calls = []
        self.edit(self.project("synthetic"), "cut", word_ids=[3, 4])
        self.calls.clear()

    def project(self, project_id):
        return domain.view_project(self.raw)

    def request(self, method, path, body, expected):
        self.calls.append(("preview", copy.deepcopy(body)))
        return {"job_id": "synthetic-job"}

    def edit(self, project, action, **body):
        self.calls.append((action, copy.deepcopy(body)))
        self.raw = domain.apply_edit(self.raw, {"revision": project["revision"], "action": action, **body})
        return self.project(project["id"])


class OfflineBoundaryProtocolTests(unittest.TestCase):
    def setUp(self):
        self.api = DomainAPI()
        self.view = self.api.project("synthetic")
        self.original = copy.deepcopy(self.api.raw)
        self.temp = tempfile.TemporaryDirectory(prefix="mte-offline-boundary-test-")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.proposal = {"contains_source_seconds": 4, "start": 3.12, "end": 4.88,
                         "expected_preview_ranges": [[1.12, 3.12], [4.88, 6.88]]}
        revision = self.view["revision"]
        self.job = {"status": "complete", "revision": revision, "result": {"revision": revision}}
        self.receipt = {}

    def refine(self, proposals=None):
        return verifier.refine_cut_boundaries(self.api, self.view,
                    [self.proposal] if proposals is None else proposals, self.receipt, self.directory)

    def test_render_finishes_before_actual_boundary_edit_and_preserves_anchors(self):
        def completed(*args):
            self.assertEqual(self.api.raw, self.original)
            self.assertEqual([call[0] for call in self.api.calls], ["preview"])
            return self.job
        with patch.object(verifier, "wait_job", side_effect=completed), \
             patch.object(verifier, "verify_boundary_preview", return_value={"scope": "stubbed protocol only"}):
            result = self.refine()
        self.assertEqual([call[0] for call in self.api.calls], ["preview", "cut_boundary"])
        self.assertEqual((result["cuts"][0]["start"], result["cuts"][0]["end"]), (3.12, 4.88))
        self.assertEqual(self.api.raw["words"], self.original["words"])
        self.assertTrue(self.receipt["boundary_refinements"][0]["applied"])
        self.assertIn("no native playback or listening claim", self.receipt["boundary_refinements"][0]["method"])

    def test_missing_ambiguous_or_duplicate_selectors_reject_before_preview(self):
        cases = [[{**self.proposal, "contains_source_seconds": 1}],
                 [self.proposal, self.proposal]]
        overlapping = copy.deepcopy(self.view)
        overlapping["cuts"].append({**overlapping["cuts"][0], "id": "other-cut"})
        for proposals in cases:
            with self.subTest(proposals=proposals), self.assertRaises(ValueError):
                self.refine(proposals)
        with self.assertRaisesRegex(ValueError, "exactly one"):
            verifier.refine_cut_boundaries(self.api, overlapping, [self.proposal], {}, self.directory)
        self.assertEqual(self.api.calls, [])
        self.assertEqual(self.api.raw, self.original)

    def test_later_invalid_proposal_prevents_partial_application(self):
        with self.assertRaises(ValueError):
            self.refine([self.proposal, {**self.proposal, "end": 13}])
        self.assertEqual(self.api.calls, [])
        self.assertEqual(self.api.raw, self.original)

    def test_nonfinite_boolean_reversed_and_outside_times_reject(self):
        for change in ({"start": float("nan")}, {"end": float("inf")}, {"start": True},
                       {"contains_source_seconds": False}, {"start": -1}, {"end": 13}, {"end": 3}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.refine([{**self.proposal, **change}])
        self.assertEqual(self.api.calls, [])

    def test_failed_preview_cannot_apply_boundary(self):
        with patch.object(verifier, "wait_job", side_effect=RuntimeError("Synthetic failed renderer")):
            with self.assertRaisesRegex(RuntimeError, "failed renderer"):
                self.refine()
        self.assertEqual([call[0] for call in self.api.calls], ["preview"])
        self.assertEqual(self.api.raw, self.original)
        self.assertFalse(self.receipt["boundary_refinements"][0]["applied"])

    def test_stale_preview_revision_cannot_apply_boundary(self):
        for job in ({**self.job, "revision": -1}, {**self.job, "result": {"revision": -1}}):
            self.api.calls.clear()
            with patch.object(verifier, "wait_job", return_value=job), self.assertRaisesRegex(ValueError, "revision"):
                self.refine()
            self.assertEqual([call[0] for call in self.api.calls], ["preview"])
            self.assertEqual(self.api.raw, self.original)

    def test_preview_that_mutates_project_is_rejected(self):
        def mutated(*args):
            self.api.edit(self.view, "rename_speaker", speaker="s2", name="Synthetic change")
            return self.job
        with patch.object(verifier, "wait_job", side_effect=mutated), self.assertRaisesRegex(ValueError, "changed the edit"):
            self.refine()
        self.assertNotIn("cut_boundary", [call[0] for call in self.api.calls])

    def test_equal_duration_with_shifted_retained_media_fails_exact_check(self):
        workflow = {"target_seconds": 10, "target_tolerance_seconds": 0,
                    "require_exact_retained_ranges": True}
        with self.assertRaisesRegex(ValueError, "retained source ranges"):
            verifier.validate_target_cut(self.view, workflow, [[0, 2], [4, 12]], {})
        receipt = {}
        verifier.validate_target_cut(self.view, workflow, [[0, 3], [5, 12]], receipt)
        self.assertTrue(receipt["target_cut"]["exact_retained_ranges_required"])

    def test_invalid_target_tolerance_does_not_disable_duration_check(self):
        for tolerance in (float("nan"), float("inf"), True, -1):
            with self.subTest(tolerance=tolerance), self.assertRaises(ValueError):
                verifier.validate_target_cut(self.view, {"target_seconds": 10, "target_tolerance_seconds": tolerance}, [], {})

    def test_preview_without_media_identity_or_with_wrong_source_ranges_rejects_before_download(self):
        for result in ({"revision": self.view["revision"]},
                       {"ranges": [{"source_start": 0, "source_end": 2}, {"source_start": 5, "source_end": 7}]}):
            with self.subTest(result=result), self.assertRaises(ValueError):
                verifier.verify_boundary_preview(self.api, {"result": result}, self.view, self.proposal, self.directory)
        self.assertEqual(self.api.calls, [])


class FrozenWorkflowBytesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mte-frozen-workflow-test-")
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / "source.json"
        self.target = Path(self.temp.name) / "snapshot.json"
        self.original = {"fixture_sha256": verifier.FROZEN_SHA256, "target_seconds": 300.6}
        self.source.write_text(json.dumps(self.original) + "\n")
        self.sha = verifier.digest(self.source)

    def test_later_original_change_cannot_replace_the_exact_snapshot(self):
        verifier.snapshot_workflow(self.source, self.target, self.sha)
        self.source.write_text(json.dumps({**self.original, "target_seconds": 42}))
        plan, identity, _ = verifier.load_workflow(self.target, self.sha)
        self.assertEqual(plan, self.original)
        self.assertEqual(identity["sha256"], self.sha)

    def test_change_between_preflight_and_copy_rejects_without_snapshot(self):
        self.source.write_text(json.dumps({**self.original, "target_seconds": 42}))
        with self.assertRaisesRegex(ValueError, "changed after preflight"):
            verifier.snapshot_workflow(self.source, self.target, self.sha)
        self.assertFalse(self.target.exists())

    def test_changed_snapshot_rejects_before_workflow_application(self):
        verifier.snapshot_workflow(self.source, self.target, self.sha)
        self.target.write_text(json.dumps({**self.original, "target_seconds": 42}))
        with self.assertRaisesRegex(ValueError, "changed after preflight"):
            verifier.load_workflow(self.target, self.sha)

    def test_existing_snapshot_is_never_overwritten(self):
        verifier.snapshot_workflow(self.source, self.target, self.sha)
        with self.assertRaises(FileExistsError):
            verifier.snapshot_workflow(self.source, self.target, self.sha)
        self.assertEqual(verifier.digest(self.target), self.sha)

    def test_nonfinite_workflow_json_rejects(self):
        self.source.write_text(json.dumps({**self.original, "target_seconds": float("nan")}))
        with self.assertRaisesRegex(ValueError, "nonfinite"):
            verifier.load_workflow(self.source)

    def test_oversized_file_rejects_without_unbounded_read(self):
        with self.source.open("wb") as stream:
            stream.truncate(1024 * 1024 + 1)
        with self.assertRaisesRegex(ValueError, "at most 1 MiB"):
            verifier.load_workflow(self.source)

    def test_symlink_is_never_followed_for_workflow_bytes(self):
        self.target.symlink_to(self.source)
        with self.assertRaises(OSError):
            verifier.load_workflow(self.target)


if __name__ == "__main__":
    unittest.main()
