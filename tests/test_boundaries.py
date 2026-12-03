"""Adjusted cut restoration at a synthetic two-speaker boundary.

These fixtures verify edit semantics, not recognition or audible cut quality.
"""

import copy
from pathlib import Path
import tempfile
import unittest

from magic_transcript_editor import domain


class AdjustedBoundaryRestoreTests(unittest.TestCase):
    def setUp(self):
        media = {"name": "synthetic-boundary.mp4", "file": "source.mp4", "duration": 8.0,
                 "fps": 25.0, "fps_fraction": "25/1", "width": 160, "height": 90,
                 "has_video": True, "sha256": "0" * 64}
        words = [{"id": index, "index": index, "text": text, "original": text,
                  "start": index + .1, "end": index + .9,
                  "speaker": "s1" if index < 4 else "s2"}
                 for index, text in enumerate(("First", "speaker", "finishes", "here.",
                                               "Second", "speaker", "starts", "now."))]
        self.project = domain.set_transcript(
            domain.new_project("boundary-test", "Synthetic speaker boundary", media), words,
            {"status": "complete", "model": "synthetic-test-only"})

    def edit(self, project, action, **args):
        return domain.apply_edit(project, {"revision": project["revision"], "action": action, **args})

    def state(self, project):
        view = domain.view_project(project)
        return {key: copy.deepcopy(view[key])
                for key in ("words", "speakers", "cuts", "ranges", "duration", "caption_cues")}

    def adjusted_cut(self, project=None):
        cut = self.edit(project or self.project, "cut", word_ids=[3, 4])
        cut_id = cut["edits"]["cuts"][-1]["id"]
        return self.edit(cut, "cut_boundary", cut_id=cut_id, start=2.72, end=5.24), cut_id

    def test_restore_cut_restores_entire_adjusted_span_and_undo_redo(self):
        adjusted, cut_id = self.adjusted_cut()
        self.assertAlmostEqual(domain.view_project(adjusted)["duration"], 5.48)
        restored = self.edit(adjusted, "restore_cut", cut_id=cut_id)
        self.assertEqual(self.state(restored), self.state(self.project))
        self.assertEqual(restored["edits"]["cuts"], [])
        undone = self.edit(restored, "undo")
        self.assertEqual(self.state(undone), self.state(adjusted))
        redone = self.edit(undone, "redo")
        self.assertEqual(self.state(redone), self.state(restored))

    def test_restore_one_adjusted_cut_preserves_an_overlapping_other_cut(self):
        adjusted, cut_id = self.adjusted_cut()
        overlap = self.edit(adjusted, "cut", word_ids=[4, 5])
        retained_cut = copy.deepcopy(overlap["edits"]["cuts"][-1])
        restored = self.edit(overlap, "restore_cut", cut_id=cut_id)
        self.assertEqual(restored["edits"]["cuts"], [retained_cut])
        self.assertEqual([(item["source_start"], item["source_end"])
                          for item in domain.view_project(restored)["ranges"]], [(0.0, 4.0), (6.0, 8.0)])
        self.assertEqual(domain.view_project(restored)["duration"], 6.0)
        self.assertEqual(self.state(self.edit(restored, "undo")), self.state(overlap))

    def test_boundary_restoration_preserves_text_correction_and_speaker_names(self):
        corrected = self.edit(self.project, "correct", word_ids=[3], text="corrected pronunciation")
        named = self.edit(corrected, "rename_speaker", speaker="s2", name="Guest")
        adjusted, cut_id = self.adjusted_cut(named)
        restored = self.edit(adjusted, "restore_cut", cut_id=cut_id)
        self.assertEqual(self.state(restored), self.state(named))
        self.assertEqual(restored["words"], self.project["words"], "Source transcript anchors must remain unchanged")

    def test_restored_state_and_adjusted_boundary_undo_survive_save_reopen(self):
        adjusted, cut_id = self.adjusted_cut()
        restored = self.edit(adjusted, "restore_cut", cut_id=cut_id)
        with tempfile.TemporaryDirectory(prefix="mte-boundary-store-") as temporary:
            store = domain.ProjectStore(Path(temporary))
            store.save(restored)
            reopened = domain.ProjectStore(Path(temporary)).load(restored["id"])
            self.assertEqual(self.state(reopened), self.state(restored))
            self.assertEqual(self.state(self.edit(reopened, "undo")), self.state(adjusted))

    def test_stale_restore_cut_id_rejects_without_mutating_input(self):
        adjusted, cut_id = self.adjusted_cut()
        restored = self.edit(adjusted, "restore_cut", cut_id=cut_id)
        before = copy.deepcopy(restored)
        with self.assertRaises(domain.ProjectError):
            self.edit(restored, "restore_cut", cut_id=cut_id)
        self.assertEqual(restored, before)


if __name__ == "__main__":
    unittest.main()
