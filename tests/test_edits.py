"""Editing invariants on synthetic words. This is not a recognition benchmark."""

import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from magic_transcript_editor import domain


class SyntheticProjectCase(unittest.TestCase):
    def setUp(self):
        self.media = {
            "name": "synthetic-test-only.mp4",
            "duration": 8.0,
            "fps": 25.0,
            "width": 160,
            "height": 90,
            "has_video": True,
            "sha256": "0" * 64,
        }
        self.words = [
            {
                "id": index,
                "index": index,
                "text": text,
                "original": text,
                "start": index + 0.1,
                "end": index + 0.9,
                "speaker": "s1" if index < 4 else "s2",
            }
            for index, text in enumerate(
                ["Alpha", "beta", "γάμμα", "delta", "echo", "six", "世界", "eight"]
            )
        ]
        project = domain.new_project("synthetic-test", "Synthetic test only", self.media)
        self.project = domain.set_transcript(
            project, self.words, {"status": "complete", "model": "synthetic-test-only"}
        )

    def edit(self, project, action, **args):
        return domain.apply_edit(
            project, {"revision": project["revision"], "action": action, **args}
        )

    def view(self, project):
        return domain.view_project(project)

    def result_state(self, project):
        view = self.view(project)
        return {
            key: copy.deepcopy(view[key])
            for key in ("words", "speakers", "cuts", "ranges", "duration", "caption_cues")
        }

    def source_anchors(self, project):
        return [
            (word["id"], word["index"], word["original"], word["start"], word["end"])
            for word in self.view(project)["words"]
        ]


class CorrectionTests(SyntheticProjectCase):
    def test_correction_preserves_media_anchors_cuts_and_duration(self):
        cut = self.edit(self.project, "cut", word_ids=[2, 3])
        before = copy.deepcopy(cut)
        old_view = self.view(cut)
        corrected = self.edit(cut, "correct", word_ids=[2], text="GNU/Linux — naïve 🌍")
        new_view = self.view(corrected)

        self.assertEqual(cut, before, "apply_edit must not mutate caller-owned state")
        self.assertEqual(self.source_anchors(corrected), self.source_anchors(cut))
        for key in ("media", "cuts", "ranges", "duration"):
            self.assertEqual(new_view[key], old_view[key], key)
        self.assertEqual(new_view["words"][2]["text"], "GNU/Linux — naïve 🌍")
        self.assertTrue(new_view["words"][2]["cut"])
        self.assertGreater(corrected["revision"], cut["revision"])

    def test_multiword_correction_keeps_immutable_source_ids(self):
        result = self.edit(self.project, "correct", word_ids=[1, 2], text="β corrected")
        view = self.view(result)
        self.assertEqual(view["words"][1]["text"], "β corrected")
        self.assertEqual(view["words"][2]["text"], "")
        self.assertEqual(self.source_anchors(result), self.source_anchors(self.project))
        self.assertEqual(view["duration"], 8.0)

        # The visible phrase and its empty continuation share the whole range.
        cut = self.edit(result, "cut", word_ids=[2])
        self.assertEqual(self.view(cut)["duration"], 6.0)
        self.assertTrue(self.view(cut)["words"][1]["cut"])
        self.assertTrue(self.view(cut)["words"][2]["cut"])

    def test_named_speakers_and_assignment_do_not_change_media(self):
        renamed = self.edit(self.project, "rename_speaker", speaker="s2", name="李 / Zoë")
        assigned = self.edit(renamed, "assign_speaker", word_ids=[2, 3], speaker="s2")
        view = self.view(assigned)
        self.assertEqual(view["speakers"]["s2"], "李 / Zoë")
        self.assertEqual(view["words"][2]["speaker"], "s2")
        self.assertEqual(view["words"][3]["speaker"], "s2")
        self.assertEqual(self.source_anchors(assigned), self.source_anchors(self.project))
        self.assertEqual(view["ranges"], self.view(self.project)["ranges"])


class RangeAndHistoryTests(SyntheticProjectCase):
    def test_overlapping_cuts_remove_once_and_partial_restore_removes_all_overlap(self):
        first = self.edit(self.project, "cut", word_ids=[2, 3])
        overlap = self.edit(first, "cut", word_ids=[3, 4])
        self.assertEqual(self.view(overlap)["duration"], 5.0)
        self.assertEqual(
            [word["id"] for word in self.view(overlap)["words"] if word["cut"]],
            [2, 3, 4],
        )
        restored = self.edit(overlap, "restore", word_ids=[3])
        view = self.view(restored)
        self.assertEqual(view["duration"], 6.0)
        self.assertEqual([word["id"] for word in view["words"] if word["cut"]], [2, 4])
        self.assertEqual(
            [(item["source_start"], item["source_end"]) for item in view["ranges"]],
            [(0.0, 2.0), (3.0, 4.0), (5.0, 8.0)],
        )

    def test_first_and_last_word_partitions_include_outer_silence(self):
        first = self.edit(self.project, "cut", word_ids=[0])
        both = self.edit(first, "cut", word_ids=[7])
        view = self.view(both)
        self.assertEqual(view["duration"], 6.0)
        self.assertEqual(
            [(item["source_start"], item["source_end"]) for item in view["ranges"]],
            [(1.0, 7.0)],
        )

    def test_boundary_adjustment_is_frame_quantized(self):
        cut = self.edit(self.project, "cut", word_ids=[2])
        cut_id = self.view(cut)["cuts"][0]["id"]
        adjusted = self.edit(cut, "cut_boundary", cut_id=cut_id, start=2.013, end=2.987)
        view = self.view(adjusted)
        for interval in view["ranges"]:
            for key in ("source_start", "source_end", "edit_start", "edit_end"):
                frames = interval[key] * 25
                self.assertAlmostEqual(frames, round(frames), places=7, msg=key)
            self.assertGreater(interval["source_end"], interval["source_start"])
        self.assertAlmostEqual(
            view["duration"],
            sum(item["source_end"] - item["source_start"] for item in view["ranges"]),
        )

    def test_undo_redo_restores_edit_state_and_branch_discards_future(self):
        baseline = self.result_state(self.project)
        cut = self.edit(self.project, "cut", word_ids=[1, 2])
        cut_state = self.result_state(cut)
        corrected = self.edit(cut, "correct", word_ids=[4], text="Écho")
        undone = self.edit(corrected, "undo")
        self.assertEqual(self.result_state(undone), cut_state)
        redone = self.edit(undone, "redo")
        self.assertEqual(self.result_state(redone), self.result_state(corrected))
        undone_twice = self.edit(self.edit(redone, "undo"), "undo")
        self.assertEqual(self.result_state(undone_twice), baseline)
        self.assertTrue(self.view(undone_twice)["history"]["can_redo"])
        branch = self.edit(undone_twice, "rename_speaker", speaker="s1", name="New branch")
        self.assertFalse(self.view(branch)["history"]["can_redo"])

    def test_invalid_word_id_does_not_change_input(self):
        before = copy.deepcopy(self.project)
        with self.assertRaises(ValueError):
            self.edit(self.project, "cut", word_ids=[999])
        self.assertEqual(self.project, before)


class PersistenceTests(SyntheticProjectCase):
    def test_malformed_portable_state_fails_with_project_error(self):
        mutations = [
            (("media",), []),
            (("words",), {}),
            (("words", 1, "id"), True),
            (("words", 0, "original"), None),
            (("edits", "corrections"), {"0": None}),
            (("edits", "corrections"), {"999": "unknown anchor"}),
            (("edits", "assignments"), {"0": "s99"}),
            (("edits", "cuts"), [None]),
            (("edits", "captions"), {"w0-1": {"text": "bad", "start_offset": float("nan"), "end_offset": 0}}),
            (("history", "past"), [None]),
            (("history", "future"), [{"cuts": []}]),
            (("history", "past"), "not a stack"),
            (("revision",), -1),
            (("transcription",), None),
            (("media", "fps"), "25/0"),
            (("media", "file"), "../outside.mp4"),
            (("media", "file"), "..\\outside.mp4"),
            (("media", "file"), "/tmp/outside.mp4"),
            (("media", "file"), "https://example.com/media.mp4"),
        ]
        for path, value in mutations:
            with self.subTest(field=path, value=value):
                malformed = copy.deepcopy(self.project)
                parent = malformed
                for component in path[:-1]:
                    parent = parent[component]
                parent[path[-1]] = value
                with self.assertRaises(domain.ProjectError):
                    domain.validate_project(malformed)

    def test_unicode_edits_and_history_survive_save_reopen(self):
        cut = self.edit(self.project, "cut", word_ids=[2, 3])
        corrected = self.edit(cut, "correct", word_ids=[5], text="六 — café 🌍")
        undone = self.edit(corrected, "undo")
        with tempfile.TemporaryDirectory(prefix="mte-unit-store-") as temporary:
            domain.ProjectStore(Path(temporary)).save(undone)
            reopened = domain.ProjectStore(Path(temporary)).load(undone["id"])
            self.assertEqual(self.result_state(reopened), self.result_state(undone))
            self.assertTrue(self.view(reopened)["history"]["can_redo"])
            redone = self.edit(reopened, "redo")
            self.assertEqual(self.result_state(redone), self.result_state(corrected))

    def test_failed_atomic_replacement_leaves_previous_project_readable(self):
        with tempfile.TemporaryDirectory(prefix="mte-unit-atomic-") as temporary:
            store = domain.ProjectStore(Path(temporary))
            store.save(self.project)
            changed = self.edit(self.project, "cut", word_ids=[1, 2])
            with patch.object(domain.os, "replace", side_effect=OSError("simulated power loss")):
                with self.assertRaises(OSError):
                    store.save(changed)
            loaded = domain.ProjectStore(Path(temporary)).load(self.project["id"])
            self.assertEqual(self.result_state(loaded), self.result_state(self.project))
            self.assertEqual(loaded["revision"], self.project["revision"])

    def test_stale_revision_rejects_without_saving(self):
        with tempfile.TemporaryDirectory(prefix="mte-unit-revision-") as temporary:
            store = domain.ProjectStore(Path(temporary))
            store.save(self.project)
            changed = store.edit(
                self.project["id"],
                {"revision": self.project["revision"], "action": "cut", "word_ids": [2]},
            )
            with self.assertRaises(ValueError):
                store.edit(
                    self.project["id"],
                    {"revision": self.project["revision"], "action": "cut", "word_ids": [4]},
                )
            loaded = store.load(self.project["id"])
            self.assertEqual(self.result_state(loaded), self.result_state(changed))

    def test_project_directory_cannot_escape_store(self):
        with tempfile.TemporaryDirectory(prefix="mte-unit-path-") as temporary:
            store = domain.ProjectStore(Path(temporary))
            for project_id in ("../escape", "/tmp/escape", "a/b", ""):
                with self.subTest(project_id=project_id), self.assertRaises(ValueError):
                    store.directory(project_id)

    def test_corrupt_primary_recovers_last_valid_backup_with_notice(self):
        with tempfile.TemporaryDirectory(prefix="mte-unit-recovery-") as temporary:
            store = domain.ProjectStore(Path(temporary))
            store.save(self.project)
            changed = self.edit(self.project, "cut", word_ids=[1])
            store.save(changed)
            (store.directory(self.project["id"]) / "project.json").write_text('{"incomplete":', encoding="utf-8")
            recovered = domain.ProjectStore(Path(temporary)).load(self.project["id"])
            self.assertEqual(self.result_state(recovered), self.result_state(self.project))
            self.assertIn("recover", recovered["recovery_notice"].lower())
            self.assertEqual(store.load(self.project["id"])["revision"], self.project["revision"])


if __name__ == "__main__":
    unittest.main()
