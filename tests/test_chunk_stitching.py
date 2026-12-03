"""Retained real recognition overlaps and explicitly synthetic assembly cases.

No model is run. The licensed interview snippets preserve raw model output and
full original chunk checksums. Recognition text is not human ground truth.
"""

import copy
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock
import wave

from magic_transcript_editor import transcription
from magic_transcript_editor.media import sha256_file
from magic_transcript_editor.transcription import ASSEMBLY_VERSION, parse_whisper_json, stitch_chunk_words


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "evidence" / "chunk-overlap-windows.json"


def synthetic_word(text, start, end):
    return {"id": 0, "index": 0, "text": text, "original": text,
            "start": start, "end": end, "speaker": "s1", "timing_warnings": []}


def chunk(index, words):
    return {"chunk": index, "start": index * 300, "end": (index + 1) * 300,
            "read_start": max(0, index * 300 - 1), "read_end": (index + 1) * 300 + 1, "words": words}


class RetainedActualOverlapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def assemble(self, boundary):
        case = next(case for case in self.fixture["boundaries"] if case["boundary_seconds"] == boundary)
        chunks = [{**item, "words": parse_whisper_json(item["raw"], item["read_end"] - item["read_start"], item["read_start"])}
                  for item in case["chunks"]]
        before = copy.deepcopy(chunks)
        words, metadata = stitch_chunk_words(chunks)
        self.assertEqual(chunks, before, "Stitching must not mutate retained recognition evidence")
        return words, metadata

    def test_real_300_second_overlap_has_one_my_and_one_freedom(self):
        words, metadata = self.assemble(300)
        text = [word["text"].lower().rstrip(".,") for word in words]
        self.assertEqual(text.count("my"), 1)
        self.assertEqual(text.count("freedom"), 1)
        self.assertIn("respects my freedom", " ".join(text))
        self.assertEqual(metadata["stitch_warnings"], [])
        self.assertEqual(metadata["chunk_stitches"][0]["matched_tokens"], ["respects", "my", "freedom"])

    def test_real_600_second_overlap_has_one_and_and_his(self):
        words, metadata = self.assemble(600)
        text = [word["text"].lower().rstrip(".,") for word in words]
        self.assertEqual(text.count("and"), 1)
        self.assertEqual(text.count("his"), 1)
        self.assertIn("him and his criticism was", " ".join(text))
        self.assertEqual(metadata["stitch_warnings"], [])

    def test_real_900_second_overlap_preserves_one_common_sentence(self):
        words, metadata = self.assemble(900)
        text = " ".join(word["text"] for word in words)
        self.assertEqual(text.count("Unix"), 1)
        self.assertEqual(text.count("non-free"), 1)
        self.assertEqual(text.count("system."), 1)
        self.assertEqual(metadata["stitch_warnings"], [])

    def test_real_1200_second_uncovered_we_survives_with_warning_and_exact_timing(self):
        words, metadata = self.assemble(1200)
        self.assertIn("the point is, We certainly can", " ".join(word["text"] for word in words))
        we = next(word for word in words if word["text"] == "We")
        self.assertAlmostEqual(we["start"], 1199.01)
        self.assertAlmostEqual(we["end"], 1199.55)
        self.assertNotIn("assembly_original_range", we)
        self.assertEqual(we["raw_offsets_ms"], {"from": 10, "to": 550})
        self.assertEqual(metadata["stitch_warnings"][0]["code"], "unmatched_overlap")
        self.assertTrue(we["assembly_warnings"])
        self.assertEqual(we["timing_warnings"], [], "Recognition/assembly ambiguity is separate from timing warnings")
        self.assertIn(we["id"], metadata["stitch_warnings"][0]["affected_word_ids"])

    def test_real_1500_second_disagreement_preserves_both_alternatives(self):
        words, metadata = self.assemble(1500)
        self.assertIn("that's not very far", " ".join(word["text"] for word in words))
        warning = metadata["stitch_warnings"][0]
        self.assertEqual(warning["code"], "overlap_disagreement")
        alternatives = warning["alternatives"][0]
        self.assertEqual([word["text"] for word in alternatives["left"]], ["another", "one."])
        self.assertIn("not", [word["text"] for word in alternatives["right"]])
        self.assertTrue(any(word.get("assembly_warnings") for word in words if 1499 <= word["start"] <= 1501))
        self.assertEqual(metadata["assembly_version"], ASSEMBLY_VERSION)


class SyntheticOverlapPolicyTests(unittest.TestCase):
    """These invented words test conservative policy, not model quality."""

    def test_agreement_does_not_change_estimated_ranges_or_input(self):
        left = [synthetic_word("Keep", 298, 299), synthetic_word("my", 299, 299.5),
                synthetic_word("WORDS.", 299.5, 300.3)]
        right = [synthetic_word("My", 299.2, 299.7), synthetic_word("words,", 299.7, 300.4),
                 synthetic_word("please", 300.4, 301)]
        chunks = [chunk(0, left), chunk(1, right)]
        before = copy.deepcopy(chunks)
        words, metadata = stitch_chunk_words(chunks)
        self.assertEqual([word["text"] for word in words], ["Keep", "my", "WORDS.", "please"])
        self.assertEqual([(word["start"], word["end"]) for word in words], [(298, 299), (299, 299.5), (299.5, 300.3), (300.4, 301)])
        self.assertEqual([word["id"] for word in words], list(range(4)))
        self.assertEqual(chunks, before)
        self.assertEqual(metadata["stitch_warnings"], [])

    def test_assembly_version_change_reuses_raw_recognition_and_changes_assembly_fingerprint(self):
        """An invented CLI result checks cache identity, not recognition."""
        with tempfile.TemporaryDirectory(prefix="mte-stitch-cache-unit-") as temporary:
            directory = Path(temporary)
            source = directory / "unit-silence.wav"
            with wave.open(str(source), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(16000)
                audio.writeframes(b"\0\0" * 32000)
            project = {"media": {"file": source.name, "duration": 2, "sha256": sha256_file(source)}}
            runtime = transcription.RuntimePack(directory / "no-real-pack")
            runtime.executable, runtime.model = directory / "fake-cli", directory / "fake-model"
            status = {"ready": True, "model": "UNIT STUB, NO RECOGNITION"}

            def write_fake_result(command, *args, **kwargs):
                output_prefix = Path(command[command.index("-of") + 1])
                Path(str(output_prefix) + ".json").write_text(json.dumps({"transcription": [
                    {"text": "UNIT_ONLY", "offsets": {"from": 100, "to": 300}, "tokens": []}]}))

            def copy_audio(input_path, output_path, **kwargs):
                shutil.copyfile(input_path, output_path)

            with mock.patch.object(runtime, "status", return_value=status), \
                    mock.patch.object(transcription, "extract_audio", side_effect=copy_audio), \
                    mock.patch.object(transcription, "run_command", side_effect=write_fake_result) as recognition:
                first_words, first = runtime.transcribe(project, directory)
                work = directory / ".work" / "transcription-v1"
                raw_hash = sha256_file(work / "chunk-0000.json")
                journal = (work / "resume.json").read_bytes()
                with mock.patch.object(transcription, "ASSEMBLY_VERSION", ASSEMBLY_VERSION + "-unit-change"):
                    second_words, second = runtime.transcribe(project, directory)
                self.assertEqual(recognition.call_count, 1, "Assembly-only changes must not repeat recognition")
                self.assertEqual(second["resumed_chunks"], 1)
                self.assertEqual(first_words, second_words)
                self.assertNotEqual(first["assembly_fingerprint"], second["assembly_fingerprint"])
                self.assertEqual(sha256_file(work / "chunk-0000.json"), raw_hash)
                self.assertEqual((work / "resume.json").read_bytes(), journal)
                saved = json.loads((work / "assembly.json").read_text())
                self.assertEqual(saved["assembly_fingerprint"], second["assembly_fingerprint"])
                self.assertEqual(saved["chunk_sha256"], [raw_hash])

    def test_a_single_repeated_word_is_not_a_confident_anchor(self):
        chunks = [chunk(0, [synthetic_word("yes", 299.5, 300)]),
                  chunk(1, [synthetic_word("yes", 299.7, 300.1), synthetic_word("yes", 300.2, 300.4)])]
        words, metadata = stitch_chunk_words(chunks)
        self.assertEqual(len(words), 3, "An ambiguous single token must not silently erase a possible repetition")
        self.assertEqual(metadata["stitch_warnings"][0]["code"], "unmatched_overlap")

    def test_a_shared_run_does_not_hide_a_one_sided_omission(self):
        words, metadata = stitch_chunk_words([
            chunk(0, [synthetic_word("common", 299.4, 299.7), synthetic_word("words", 299.7, 300)]),
            chunk(1, [synthetic_word("extra", 299, 299.3), synthetic_word("common", 299.4, 299.7),
                      synthetic_word("words", 299.7, 300), synthetic_word("next", 300, 300.3)])])
        self.assertEqual([word["text"] for word in words], ["common", "words", "next"])
        warning = metadata["stitch_warnings"][0]
        self.assertEqual(warning["code"], "overlap_disagreement")
        self.assertEqual([word["text"] for word in warning["unmatched_removed_words"]], ["extra"])
        self.assertIn("extra", [word["text"] for word in warning["alternatives"][0]["right"]])

    def test_new_speech_before_nominal_boundary_is_kept_after_silent_left_chunk(self):
        words, metadata = stitch_chunk_words([chunk(0, []), chunk(1, [synthetic_word("hello", 299.1, 299.8)])])
        self.assertEqual([word["text"] for word in words], ["hello"])
        self.assertEqual(words[0]["start"], 299.1)
        self.assertEqual(metadata["stitch_warnings"][0]["code"], "unmatched_overlap")

    def test_timing_conflict_is_retained_and_marked_instead_of_hidden(self):
        words, metadata = stitch_chunk_words([
            chunk(0, [synthetic_word("left", 300, 300.1)]),
            chunk(1, [synthetic_word("uncovered", 299.8, 300.4)])])
        self.assertEqual([word["text"] for word in words], ["left", "uncovered"])
        self.assertEqual(words[-1]["assembly_original_range"], {"start": 299.8, "end": 300.4})
        self.assertEqual(words[-1]["start"], 300)
        self.assertTrue(any("clamped" in warning for warning in words[-1]["timing_warnings"]))
        self.assertTrue(metadata["stitch_warnings"])

    def test_repeated_text_outside_overlap_is_never_deduplicated(self):
        words, metadata = stitch_chunk_words([
            chunk(0, [synthetic_word("say", 10, 11), synthetic_word("hello", 11, 12)]),
            chunk(1, [synthetic_word("say", 302, 303), synthetic_word("hello", 303, 304)])])
        self.assertEqual([word["text"] for word in words], ["say", "hello", "say", "hello"])
        self.assertEqual(metadata["chunk_stitches"][0]["method"], "separate_speech")
        self.assertEqual(metadata["stitch_warnings"], [])


if __name__ == "__main__":
    unittest.main()
