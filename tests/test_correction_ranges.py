"""Multiword correction behavior on synthetic source anchors, without ASR."""

import copy
from pathlib import Path
import tempfile
import unittest

from magic_transcript_editor import domain

try:
    from .test_edits import SyntheticProjectCase
except ImportError:
    from test_edits import SyntheticProjectCase


class CorrectionRangeTests(SyntheticProjectCase):
    def test_visible_two_to_four_word_phrase_cuts_and_restores_whole_media(self):
        for count in (2, 3, 4):
            with self.subTest(source_word_count=count):
                ids = list(range(1, count + 1))
                corrected = self.edit(self.project, "correct", word_ids=ids, text="Replacement phrase")
                before = self.view(corrected)
                self.assertEqual(corrected["words"], self.project["words"])
                self.assertEqual(before["ranges"], self.view(self.project)["ranges"])
                self.assertEqual(corrected["edits"]["correction_ranges"], [{"start_id": 1, "end_id": count}])
                for index in ids:
                    self.assertEqual(before["words"][index]["correction_group_ids"], ids)
                    self.assertAlmostEqual(before["words"][index]["correction_range_end"], count + .9)
                cut = self.edit(corrected, "cut", word_ids=[1])
                self.assertEqual(self.view(cut)["duration"], 8 - count)
                self.assertEqual(cut["edits"]["cuts"][0]["word_ids"], ids)
                self.assertTrue(all(self.view(cut)["words"][index]["cut"] for index in ids))
                # Restoring an empty continuation has exactly the same anchors.
                restored = self.edit(cut, "restore", word_ids=[ids[-1]])
                self.assertEqual(self.result_state(restored), self.result_state(corrected))

    def test_caption_end_and_ids_cover_last_replaced_anchor(self):
        # Keeping only the phrase isolates its caption from adjacent source text.
        project = self.edit(self.project, "cut", word_ids=[0, 4, 5, 6, 7])
        corrected = self.edit(project, "correct", word_ids=[1, 2, 3], text="Corrected full phrase.")
        cue, = self.view(corrected)["caption_cues"]
        self.assertEqual(cue["text"], "Corrected full phrase.")
        self.assertEqual(cue["id"], "w1-3")
        self.assertEqual(cue["word_ids"], [1, 2, 3])
        self.assertAlmostEqual(cue["start"], .1)
        self.assertAlmostEqual(cue["end"], 2.9)
        self.assertEqual(corrected["words"], self.project["words"])

    def test_caption_group_gap_uses_full_phrase_end(self):
        corrected = self.edit(self.project, "correct", word_ids=[0, 1, 2], text="Corrected phrase")
        # The first three original words end at 2.9, close to delta at 3.1.
        # Using the first anchor's .9 end would incorrectly split this cue.
        cue = self.view(corrected)["caption_cues"][0]
        self.assertEqual(cue["word_ids"], [0, 1, 2, 3])
        self.assertAlmostEqual(cue["end"], 3.9)

    def test_assignment_expands_from_any_continuation(self):
        corrected = self.edit(self.project, "correct", word_ids=[1, 2, 3], text="Shared phrase")
        assigned = self.edit(corrected, "assign_speaker", word_ids=[2], speaker="s2")
        self.assertEqual([self.view(assigned)["words"][index]["speaker"] for index in (1, 2, 3)], ["s2"] * 3)
        self.assertEqual(assigned["words"], self.project["words"])
        self.assertEqual(self.view(assigned)["ranges"], self.view(corrected)["ranges"])

    def test_resizing_groups_replaces_intersections_atomically(self):
        first = self.edit(self.project, "correct", word_ids=[1, 2], text="First replacement")
        second = self.edit(first, "correct", word_ids=[4, 5], text="Second replacement")
        merged = self.edit(second, "correct", word_ids=[2, 3, 4], text="Merged replacement")
        self.assertEqual(merged["edits"]["correction_ranges"], [{"start_id": 1, "end_id": 5}])
        self.assertEqual(self.view(merged)["words"][1]["text"], "Merged replacement")
        self.assertTrue(all(self.view(merged)["words"][index]["text"] == "" for index in range(2, 6)))
        self.assertEqual(merged["words"], self.project["words"])
        undone = self.edit(merged, "undo")
        self.assertEqual(undone["edits"], second["edits"])
        self.assertEqual(self.edit(undone, "redo")["edits"], merged["edits"])

    def test_recorrecting_one_anchor_keeps_existing_group(self):
        corrected = self.edit(self.project, "correct", word_ids=[1, 2, 3], text="First phrase")
        changed = self.edit(corrected, "correct", word_ids=[2], text="Changed phrase")
        self.assertEqual(changed["edits"]["correction_ranges"], corrected["edits"]["correction_ranges"])
        self.assertEqual(self.view(changed)["words"][1]["text"], "Changed phrase")
        self.assertEqual(self.view(changed)["words"][2]["text"], "")
        self.assertEqual(self.view(changed)["words"][3]["text"], "")

    def test_single_word_correction_has_no_group(self):
        corrected = self.edit(self.project, "correct", word_ids=[2], text="Single replacement")
        self.assertEqual(corrected["edits"]["correction_ranges"], [])
        word = self.view(corrected)["words"][2]
        self.assertEqual(word["correction_group_ids"], [2])
        self.assertEqual(word["correction_range_end"], word["end"])
        self.assertEqual(self.view(self.edit(corrected, "cut", word_ids=[2]))["duration"], 7)

    def test_group_history_survives_save_reopen(self):
        corrected = self.edit(self.project, "correct", word_ids=[1, 2, 3], text="Saved phrase")
        cut = self.edit(corrected, "cut", word_ids=[1])
        undone = self.edit(cut, "undo")
        with tempfile.TemporaryDirectory(prefix="mte-correction-ranges-") as temporary:
            store = domain.ProjectStore(Path(temporary))
            store.save(undone)
            reopened = domain.ProjectStore(Path(temporary)).load(undone["id"])
        self.assertEqual(reopened["edits"], corrected["edits"])
        self.assertEqual(self.result_state(reopened), self.result_state(corrected))
        redone = self.edit(reopened, "redo")
        self.assertEqual(self.result_state(redone), self.result_state(cut))

    def test_legacy_schema_one_project_missing_groups_remains_loadable(self):
        corrected = self.edit(self.project, "correct", word_ids=[2], text="Legacy correction")
        corrected["edits"].pop("correction_ranges")
        for snapshot in corrected["history"]["past"]:
            snapshot.pop("correction_ranges", None)
        domain.validate_project(corrected)
        self.assertEqual(self.view(corrected)["words"][2]["text"], "Legacy correction")
        self.assertEqual(self.view(corrected)["words"][2]["correction_group_ids"], [2])
        changed = self.edit(corrected, "correct", word_ids=[3, 4], text="New grouped phrase")
        self.assertEqual(changed["edits"]["correction_ranges"], [{"start_id": 3, "end_id": 4}])

    def test_malformed_or_overlapping_saved_and_history_groups_are_rejected(self):
        corrected = self.edit(self.project, "correct", word_ids=[1, 2, 3], text="Valid group")
        mutations = [None, {}, [None], [{"start_id": True, "end_id": 3}],
                     [{"start_id": 1, "end_id": 1}], [{"start_id": -1, "end_id": 3}],
                     [{"start_id": 1, "end_id": 99}], [{"start_id": 1}],
                     [{"start_id": 1, "end_id": 3, "extra": 0}],
                     [{"start_id": 1, "end_id": 3}, {"start_id": 2, "end_id": 3}],
                     [{"start_id": 1, "end_id": 3}, {"start_id": 1, "end_id": 3}],
                     [{"start_id": 4, "end_id": 5}]]
        for groups in mutations:
            for stack in (None, "past", "future"):
                with self.subTest(groups=groups, history=stack):
                    project = copy.deepcopy(corrected)
                    if stack is None:
                        project["edits"]["correction_ranges"] = groups
                    else:
                        snapshot = copy.deepcopy(project["edits"])
                        snapshot["correction_ranges"] = groups
                        project["history"][stack] = [snapshot]
                    with self.assertRaises(domain.ProjectError):
                        domain.validate_project(project)

    def test_group_continuation_cannot_carry_independent_text(self):
        project = self.edit(self.project, "correct", word_ids=[1, 2, 3], text="Grouped phrase")
        project["edits"]["corrections"]["2"] = "Hidden independent text"
        with self.assertRaisesRegex(domain.ProjectError, "first source anchor"):
            domain.validate_project(project)


class WarningMetadataValidationTests(SyntheticProjectCase):
    def test_optional_word_warning_lists_are_bounded_strings(self):
        valid = copy.deepcopy(self.project)
        valid["words"][0].update(timing_warnings=["Audition this estimate."],
                                 assembly_warnings=["Review this recognition join."])
        domain.validate_project(valid)
        invalid_values = [None, "warning", {}, [None], [1], ["x" * 2001], ["warning"] * 33]
        for field in ("timing_warnings", "assembly_warnings"):
            for value in invalid_values:
                with self.subTest(field=field, value=value):
                    project = copy.deepcopy(self.project)
                    project["words"][0][field] = value
                    with self.assertRaises(domain.ProjectError):
                        domain.validate_project(project)

    def test_stitch_warning_ui_fields_validate_source_interval_and_anchors(self):
        warning = {"boundary_seconds": 4, "overlap_start": 3, "overlap_end": 5,
                   "affected_word_ids": [3, 4], "code": "unmatched_overlap",
                   "message": "Review this join."}
        valid = copy.deepcopy(self.project)
        valid["transcription"]["stitch_warnings"] = [warning]
        domain.validate_project(valid)
        mutations = [("boundary_seconds", None), ("boundary_seconds", float("nan")),
                     ("boundary_seconds", True), ("boundary_seconds", "4"),
                     ("boundary_seconds", 6), ("overlap_start", -1),
                     ("overlap_start", float("inf")), ("overlap_end", 9),
                     ("overlap_end", float("nan")), ("affected_word_ids", None),
                     ("affected_word_ids", "3"), ("affected_word_ids", [True]),
                     ("affected_word_ids", [8]), ("affected_word_ids", [-1]),
                     ("affected_word_ids", [0] * 9), ("message", []),
                     ("message", "x" * 2001), ("code", "x" * 101)]
        for field, value in mutations:
            with self.subTest(field=field, value=value):
                project = copy.deepcopy(valid)
                project["transcription"]["stitch_warnings"][0][field] = value
                with self.assertRaises(domain.ProjectError):
                    domain.validate_project(project)
        for value in (None, {}, "warning", [None], [warning] * 1025):
            with self.subTest(stitch_warnings=value):
                project = copy.deepcopy(self.project)
                project["transcription"]["stitch_warnings"] = value
                with self.assertRaises(domain.ProjectError):
                    domain.validate_project(project)


if __name__ == "__main__":
    unittest.main()
