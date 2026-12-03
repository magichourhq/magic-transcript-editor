"""Source-timed, non-destructive editing. No playback or network dependencies.

The recognized words never change. Text corrections, media cuts, captions and
speaker assignments are separate edit fields. All edit operations are pure;
ProjectStore owns locking and durable writes.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import re
import threading
import uuid


class ProjectError(ValueError):
    pass


class RevisionConflict(ProjectError):
    pass


def utcnow():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def number(value, label="time"):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ProjectError(f"{label} must be a finite number")
    return float(value)


def frame_rate(project):
    rate = project["media"].get("fps", 25)
    if isinstance(rate, str) and "/" in rate:
        a, b = rate.split("/", 1)
        rate = float(a) / float(b)
    rate = float(rate)
    return rate if 1 <= rate <= 240 else 25.0


def quantize(project, seconds):
    fps = frame_rate(project)
    duration = project["media"]["duration"]
    return min(duration, max(0.0, round(float(seconds) * fps) / fps))


def new_project(project_id, title, media):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", project_id):
        raise ProjectError("Invalid project ID")
    duration = number(media.get("duration"), "Media duration")
    if duration <= 0:
        raise ProjectError("Media has no positive duration")
    stamp = utcnow()
    return {
        "schema_version": 1,
        "id": project_id,
        "title": str(title).strip()[:200] or "Untitled interview",
        "created_at": stamp,
        "updated_at": stamp,
        "revision": 0,
        "media": copy.deepcopy(media),
        "words": [],
        "edits": {
            "cuts": [], "corrections": {}, "correction_ranges": [], "assignments": {},
            # Recognition supplies no diarization. Its default s1 anchor must
            # not imply that every recognized word belongs to one real person.
            "speakers": {"s1": "Unassigned", "s2": "Speaker 1", "s3": "Speaker 2"},
            "captions": {},
        },
        "history": {"past": [], "future": []},
        "transcription": {"status": "not_started"},
    }


def _validate_edit_state(edits, word_count, duration):
    """Check saved and historical state before deriving or restoring any edit."""
    if not isinstance(edits, dict):
        raise ProjectError("Missing edit state")
    for key in ("corrections", "assignments", "speakers", "captions"):
        if not isinstance(edits.get(key), dict):
            raise ProjectError(f"Invalid {key}")
    speakers = edits["speakers"]
    if not speakers:
        raise ProjectError("At least one named speaker is required")
    for speaker, name in speakers.items():
        if (not isinstance(speaker, str) or not re.fullmatch(r"s[1-9][0-9]?", speaker)
                or not isinstance(name, str) or not name.strip() or len(name) > 100):
            raise ProjectError("Invalid speaker label")

    def word_key(key):
        if not isinstance(key, str) or not re.fullmatch(r"0|[1-9][0-9]*", key) or int(key) >= word_count:
            raise ProjectError("Edit references an unknown word")

    for key, text in edits["corrections"].items():
        word_key(key)
        if not isinstance(text, str) or len(text) > 2000:
            raise ProjectError("Invalid correction text")
    correction_ranges = edits.get("correction_ranges", [])
    if not isinstance(correction_ranges, list):
        raise ProjectError("Invalid correction range list")
    grouped_ids = set()
    for group in correction_ranges:
        if not isinstance(group, dict) or set(group) != {"start_id", "end_id"}:
            raise ProjectError("Invalid correction range")
        first, last = group["start_id"], group["end_id"]
        if type(first) is not int or type(last) is not int or not 0 <= first < last < word_count:
            raise ProjectError("Invalid correction range anchors")
        ids = set(range(first, last + 1))
        if grouped_ids.intersection(ids):
            raise ProjectError("Correction ranges cannot overlap")
        if str(first) not in edits["corrections"] or any(
                edits["corrections"].get(str(index)) != "" for index in range(first + 1, last + 1)):
            raise ProjectError("Correction range text must use its first source anchor")
        grouped_ids.update(ids)
    for key, speaker in edits["assignments"].items():
        word_key(key)
        if not isinstance(speaker, str) or speaker not in speakers:
            raise ProjectError("Invalid speaker assignment")
    if not isinstance(edits.get("cuts"), list):
        raise ProjectError("Invalid cut list")
    cut_ids = set()
    for cut in edits["cuts"]:
        if not isinstance(cut, dict):
            raise ProjectError("Invalid cut")
        cut_id = cut.get("id")
        if (not isinstance(cut_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", cut_id)
                or cut_id in cut_ids):
            raise ProjectError("Invalid or duplicate cut ID")
        cut_ids.add(cut_id)
        start, end = number(cut.get("start")), number(cut.get("end"))
        if not 0 <= start < end <= duration + .001:
            raise ProjectError("Invalid cut boundary")
        ids = cut.get("word_ids")
        if not isinstance(ids, list) or any(type(index) is not int or not 0 <= index < word_count for index in ids):
            raise ProjectError("Invalid cut word anchors")
    for cue_id, cue in edits["captions"].items():
        match = re.fullmatch(r"w(0|[1-9][0-9]*)-(0|[1-9][0-9]*)", cue_id) if isinstance(cue_id, str) else None
        if not match or not 0 <= int(match[1]) <= int(match[2]) < word_count:
            raise ProjectError("Invalid caption anchors")
        if not isinstance(cue, dict) or not isinstance(cue.get("text"), str) or len(cue["text"]) > 1000:
            raise ProjectError("Invalid caption text")
        for field in ("start_offset", "end_offset"):
            offset = number(cue.get(field), "Caption offset")
            if abs(offset) > duration + .001:
                raise ProjectError("Invalid caption offset")


def validate_project(project):
    if not isinstance(project, dict) or type(project.get("schema_version")) is not int or project["schema_version"] != 1:
        raise ProjectError("Unsupported project schema")
    if not isinstance(project.get("id"), str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", project["id"]):
        raise ProjectError("Invalid project ID")
    if not isinstance(project.get("title"), str) or not project["title"].strip() or len(project["title"]) > 200:
        raise ProjectError("Invalid project title")
    for field in ("created_at", "updated_at"):
        if not isinstance(project.get(field), str) or not project[field]:
            raise ProjectError(f"Invalid {field}")
    if type(project.get("revision")) is not int or project["revision"] < 0:
        raise ProjectError("Invalid project revision")
    media = project.get("media")
    if not isinstance(media, dict):
        raise ProjectError("Missing media metadata")
    duration = number(media.get("duration"), "Media duration")
    if duration <= 0:
        raise ProjectError("Invalid media duration")
    rate = media.get("fps", 25)
    if isinstance(rate, str):
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:/[0-9]+(?:\.[0-9]+)?)?", rate):
            raise ProjectError("Invalid media frame rate")
        numerator, separator, denominator = rate.partition("/")
        if separator and float(denominator) == 0:
            raise ProjectError("Invalid media frame rate")
        rate = float(numerator) / float(denominator) if separator else float(numerator)
    rate = number(rate, "Media frame rate")
    if not 1 <= rate <= 240:
        raise ProjectError("Invalid media frame rate")
    if "file" in media:
        filename = media["file"]
        basename = filename[6:] if isinstance(filename, str) and filename.startswith("media/") else filename
        if (not isinstance(filename, str) or not filename or len(filename) > 255
                or basename in (".", "..") or any(character in basename for character in "/\\:\x00")
                or Path(basename).name != basename):
            raise ProjectError("Source media must be a local project filename")
    if "sha256" in media and (not isinstance(media["sha256"], str) or not re.fullmatch(r"[0-9a-fA-F]{64}", media["sha256"])):
        raise ProjectError("Invalid source media checksum")
    if "has_video" in media and type(media["has_video"]) is not bool:
        raise ProjectError("Invalid video flag")
    for dimension in ("width", "height"):
        if dimension in media and (type(media[dimension]) is not int or media[dimension] < 0):
            raise ProjectError(f"Invalid media {dimension}")
    words = project.get("words")
    if not isinstance(words, list):
        raise ProjectError("Invalid word list")
    previous = 0.0
    source_speakers = set()
    for i, word in enumerate(words):
        if not isinstance(word, dict):
            raise ProjectError("Invalid word")
        if type(word.get("id")) is not int or word["id"] != i or type(word.get("index")) is not int or word["index"] != i:
            raise ProjectError("Word IDs must be stable source-order indices")
        start, end = number(word.get("start")), number(word.get("end"))
        if start < previous or end < start or end > duration + .001:
            raise ProjectError("Invalid word timing")
        if not isinstance(word.get("text"), str) or not isinstance(word.get("original"), str):
            raise ProjectError("Invalid word text")
        if not isinstance(word.get("speaker"), str) or not re.fullmatch(r"s[1-9][0-9]?", word["speaker"]):
            raise ProjectError("Invalid source speaker")
        source_speakers.add(word["speaker"])
        for field in ("timing_warnings", "assembly_warnings"):
            if field in word:
                warnings = word[field]
                if (not isinstance(warnings, list) or len(warnings) > 32
                        or any(not isinstance(warning, str) or len(warning) > 2000 for warning in warnings)):
                    raise ProjectError(f"Invalid word {field}")
        previous = start
    _validate_edit_state(project.get("edits"), len(words), duration)
    if not source_speakers.issubset(project["edits"]["speakers"]):
        raise ProjectError("Source references an unknown speaker")
    history = project.get("history")
    if not isinstance(history, dict):
        raise ProjectError("Missing edit history")
    for stack in ("past", "future"):
        if not isinstance(history.get(stack), list) or len(history[stack]) > 200:
            raise ProjectError("Invalid edit history")
        for snapshot in history[stack]:
            _validate_edit_state(snapshot, len(words), duration)
            if not source_speakers.issubset(snapshot["speakers"]):
                raise ProjectError("History references an unknown source speaker")
    transcription = project.get("transcription")
    if not isinstance(transcription, dict) or not isinstance(transcription.get("status"), str):
        raise ProjectError("Invalid transcription state")
    if "stitch_warnings" in transcription:
        warnings = transcription["stitch_warnings"]
        if not isinstance(warnings, list) or len(warnings) > 1024:
            raise ProjectError("Invalid transcript stitch warning list")
        for warning in warnings:
            if not isinstance(warning, dict):
                raise ProjectError("Invalid transcript stitch warning")
            boundary = number(warning.get("boundary_seconds"), "Stitch boundary")
            overlap_start = number(warning.get("overlap_start"), "Stitch overlap start")
            overlap_end = number(warning.get("overlap_end"), "Stitch overlap end")
            if not 0 <= overlap_start <= boundary <= overlap_end <= duration + .001:
                raise ProjectError("Invalid transcript stitch warning interval")
            affected_ids = warning.get("affected_word_ids")
            if (not isinstance(affected_ids, list) or len(affected_ids) > len(words)
                    or any(type(index) is not int or not 0 <= index < len(words) for index in affected_ids)):
                raise ProjectError("Invalid transcript stitch warning anchors")
            for field, limit in (("code", 100), ("message", 2000)):
                if field in warning and (not isinstance(warning[field], str) or len(warning[field]) > limit):
                    raise ProjectError(f"Invalid transcript stitch warning {field}")
    try:
        json.dumps(project, allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise ProjectError("Project contains invalid saved data") from None
    return project


def set_transcript(project, words, metadata):
    if project["words"]:
        raise ProjectError("This project already has a transcript. Import a new project to retranscribe.")
    result = copy.deepcopy(project)
    result["words"] = [
        {**w, "id": i, "index": i, "original": w.get("original", w["text"]), "speaker": w.get("speaker", "s1")}
        for i, w in enumerate(words)
    ]
    result["transcription"] = {**metadata, "status": "complete", "completed_at": utcnow()}
    result["revision"] += 1
    result["updated_at"] = utcnow()
    return validate_project(result)


def selected_ids(project, value):
    if not isinstance(value, list) or not value:
        raise ProjectError("Select one or more words first")
    if any(type(i) is not int or i < 0 or i >= len(project["words"]) for i in value):
        raise ProjectError("Selection contains an unknown word")
    ids = set(value)
    # A replacement phrase represents all of its original source anchors.
    # A click on either the visible phrase or one of its empty continuations
    # must act on the same media, without changing any recognizer timing.
    for group in project["edits"].get("correction_ranges", []):
        members = range(group["start_id"], group["end_id"] + 1)
        if ids.intersection(members):
            ids.update(members)
    return sorted(ids)


def word_bounds(project):
    """Partition the source including silence; every cut is reversible by word."""
    words = project["words"]
    if not words:
        return [0.0]
    bounds = [0.0]
    for previous, current in zip(words, words[1:]):
        boundary = (previous["end"] + current["start"]) / 2
        boundary = min(current["start"], boundary) if previous["end"] > current["start"] else boundary
        bounds.append(max(bounds[-1], quantize(project, boundary)))
    bounds.append(project["media"]["duration"])
    return bounds


def selection_intervals(project, ids):
    bounds = word_bounds(project)
    groups = []
    start = previous = ids[0]
    for index in ids[1:]:
        if index != previous + 1:
            groups.append((bounds[start], bounds[previous + 1], list(range(start, previous + 1))))
            start = index
        previous = index
    groups.append((bounds[start], bounds[previous + 1], list(range(start, previous + 1))))
    return groups


def merged_cuts(project):
    cuts = sorted((c["start"], c["end"]) for c in project["edits"]["cuts"])
    result = []
    for start, end in cuts:
        if result and start <= result[-1][1] + 1e-8:
            result[-1] = (result[-1][0], max(end, result[-1][1]))
        else:
            result.append((start, end))
    return result


def keep_ranges(project):
    duration = project["media"]["duration"]
    cursor = 0.0
    edit = 0.0
    result = []
    for start, end in merged_cuts(project) + [(duration, duration)]:
        if start > cursor + 1e-8:
            length = start - cursor
            result.append({"source_start": cursor, "source_end": start, "edit_start": edit, "edit_end": edit + length})
            edit += length
        cursor = max(cursor, end)
    return result


def source_to_edit(project, source_time):
    for item in keep_ranges(project):
        if item["source_start"] <= source_time <= item["source_end"]:
            return item["edit_start"] + source_time - item["source_start"]
    return None


def join_words(words):
    text = " ".join(w["text"].strip() for w in words if w["text"].strip())
    return re.sub(r"\s+([,.;:!?%])", r"\1", text)


def wrap_caption(text, width=42):
    lines, current = [], ""
    for word in str(text).split():
        if current and len(current) + 1 + len(word) > width:
            lines.append(current)
            current = ""
        current = f"{current} {word}".strip()
    if current:
        lines.append(current)
    return "\n".join(lines)


def caption_cues(project, derived_words=None):
    words = derived_words if derived_words is not None else _derived_words(project)
    cues = []
    overrides = project["edits"]["captions"]
    for item in keep_ranges(project):
        group = []

        def flush():
            nonlocal group
            if not group:
                return
            text = join_words(group)
            if not text:
                group = []
                return
            first, last = group[0], group[-1]
            start = max(item["source_start"], first["start"])
            end = min(item["source_end"], max(max(word["correction_range_end"] for word in group), start + .04))
            word_ids = [index for word in group for index in word["correction_group_ids"]]
            cue_id = f"w{word_ids[0]}-{word_ids[-1]}"
            cue = {"id": cue_id, "start": item["edit_start"] + start - item["source_start"],
                   "end": item["edit_start"] + end - item["source_start"],
                   "text": wrap_caption(text), "word_ids": word_ids, "overridden": False}
            if cue["end"] > cue["start"]:
                cues.append(cue)
            group = []

        for word in words:
            if word["cut"] or not word["text"].strip():
                continue
            midpoint = (word["start"] + word["end"]) / 2
            if not item["source_start"] <= midpoint < item["source_end"]:
                continue
            if group and (len(join_words(group + [word])) > 80 or word["correction_range_end"] - group[0]["start"] > 6
                          or word["start"] - group[-1]["correction_range_end"] > .8 or word["speaker"] != group[-1]["speaker"]):
                flush()
            group.append(word)
            if re.search(r"[.!?][\"']?$", word["text"]) and len(join_words(group)) > 24:
                flush()
        flush()
    cues.sort(key=lambda c: (c["start"], c["end"]))
    duration = sum(item["source_end"] - item["source_start"] for item in keep_ranges(project))
    base_times = {cue["id"]: (cue["start"], cue["end"]) for cue in cues}
    inactive = set()
    for cue in cues:
        override = overrides.get(cue["id"])
        if override is not None:
            cue["text"] = override["text"]
            cue["overridden"] = True
            start = cue["start"] + override["start_offset"]
            end = cue["end"] + override["end_offset"]
            if not 0 <= start < end <= duration + 1e-6:
                inactive.add(cue["id"])
            else:
                cue.update(start=start, end=end)

    # A changed cut can invalidate a formerly valid timing offset. Fall back to
    # its current word anchors and keep the saved override for undo/review.
    # Repeat because one fallback can expose a conflict with an adjacent cue.
    for _ in range(len(cues) + 1):
        for cue in cues:
            if cue["id"] in inactive:
                cue["start"], cue["end"] = base_times[cue["id"]]
                cue["timing_override_inactive"] = True
        conflicts = set()
        for previous, current in zip(cues, cues[1:]):
            if previous["end"] > current["start"] + .001:
                conflicts.update(cue["id"] for cue in (previous, current)
                                 if cue["overridden"] and cue["id"] not in inactive)
        if not conflicts:
            break
        inactive.update(conflicts)
    return sorted(cues, key=lambda c: (c["start"], c["end"]))


def _derived_words(project):
    edits, cuts = project["edits"], merged_cuts(project)
    correction_groups = {}
    for group in edits.get("correction_ranges", []):
        ids = list(range(group["start_id"], group["end_id"] + 1))
        source_start = project["words"][ids[0]]["start"]
        source_end = max(project["words"][index]["end"] for index in ids)
        for index in ids:
            correction_groups[index] = (ids, source_start, source_end)
    result = []
    for word in project["words"]:
        key = str(word["id"])
        group_ids, source_start, source_end = correction_groups.get(
            word["id"], ([word["id"]], word["start"], word["end"]))
        midpoint = (word["start"] + word["end"]) / 2
        result.append({**word, "text": edits["corrections"].get(key, word["text"]),
                       "speaker": edits["assignments"].get(key, word.get("speaker", "s1")),
                       "cut": any(a <= midpoint < b for a, b in cuts),
                       "corrected": key in edits["corrections"],
                       "correction_group_ids": list(group_ids),
                       "correction_range_start": source_start,
                       "correction_range_end": source_end})
    return result


def view_project(project):
    validate_project(project)
    words, ranges = _derived_words(project), keep_ranges(project)
    cues = caption_cues(project, words)
    active_cue_ids = {cue["id"] for cue in cues}
    caption_warnings = []
    if set(project["edits"]["captions"]) - active_cue_ids:
        caption_warnings.append("A caption edit is preserved but inactive because its word anchors changed. Review captions after changing cuts.")
    if any(cue.get("timing_override_inactive") for cue in cues):
        caption_warnings.append("A saved caption timing adjustment no longer fits this edit. Word timing is shown; the adjustment is preserved for undo and review.")
    return {
        **{key: copy.deepcopy(project[key]) for key in ("schema_version", "id", "title", "revision", "created_at", "updated_at", "media", "transcription")},
        "words": words, "speakers": copy.deepcopy(project["edits"]["speakers"]),
        "cuts": copy.deepcopy(project["edits"]["cuts"]), "ranges": ranges,
        "duration": sum(r["source_end"] - r["source_start"] for r in ranges),
        "caption_cues": cues,
        "caption_warnings": caption_warnings,
        "history": {"can_undo": bool(project["history"]["past"]), "can_redo": bool(project["history"]["future"])},
        "files": [],
    }


def apply_edit(project, command):
    validate_project(project)
    if not isinstance(command, dict):
        raise ProjectError("Edit must be an object")
    if command.get("revision") != project["revision"]:
        raise RevisionConflict("The project changed. Refresh before editing again.")
    result = copy.deepcopy(project)
    edits, history = result["edits"], result["history"]
    action = command.get("action")
    if action in ("undo", "redo"):
        source, destination = ("past", "future") if action == "undo" else ("future", "past")
        if not history[source]:
            raise ProjectError(f"Nothing to {action}")
        history[destination].append(copy.deepcopy(edits))
        result["edits"] = history[source].pop()
    elif action == "rename":
        title = str(command.get("title", "")).strip()
        if not title or len(title) > 200:
            raise ProjectError("Use a project name of 1 to 200 characters")
        result["title"] = title
    else:
        history["past"].append(copy.deepcopy(edits))
        history["past"] = history["past"][-200:]
        history["future"] = []
        if action in ("cut", "restore", "correct", "assign_speaker"):
            ids = selected_ids(project, command.get("word_ids"))
        if action == "cut":
            intervals = selection_intervals(project, ids)
            # The frame grid can collapse a partition or put a collapsed model
            # anchor beyond its proposed cut. Do not acknowledge a cut that
            # removes unrelated media while leaving its selected word intact.
            # A larger reviewed selection supplies usable boundaries without
            # altering or inventing any of the recognizer's source timings.
            for start, end, group in intervals:
                if end <= start or any(
                    not start <= (project["words"][index]["start"] + project["words"][index]["end"]) / 2 < end
                    for index in group
                ):
                    raise ProjectError("This word range has uncertain or collapsed timing. Select neighboring words, then preview and adjust the cut boundary manually.")
                edits["cuts"].append({"id": uuid.uuid4().hex[:12], "start": start, "end": end, "word_ids": group})
            before_duration = sum(item["source_end"] - item["source_start"] for item in keep_ranges(project))
            after_duration = sum(item["source_end"] - item["source_start"] for item in keep_ranges(result))
            if before_duration - after_duration <= 1e-8:
                raise ProjectError("The selected media is already cut. Select a retained word range or restore this media first.")
        elif action == "restore_cut":
            cut_id = command.get("cut_id")
            if not any(cut["id"] == cut_id for cut in edits["cuts"]):
                raise ProjectError("That cut no longer exists")
            edits["cuts"] = [cut for cut in edits["cuts"] if cut["id"] != cut_id]
        elif action == "restore":
            for start, end, _ in selection_intervals(project, ids):
                restored = []
                for cut in edits["cuts"]:
                    if cut["end"] <= start or cut["start"] >= end:
                        restored.append(cut)
                        continue
                    for a, b in ((cut["start"], min(start, cut["end"])), (max(end, cut["start"]), cut["end"])):
                        if b > a + 1e-8:
                            restored.append({**cut, "id": uuid.uuid4().hex[:12], "start": a, "end": b,
                                             "word_ids": [i for i in cut.get("word_ids", []) if i not in ids]})
                edits["cuts"] = restored
        elif action == "correct":
            if ids != list(range(ids[0], ids[-1] + 1)):
                raise ProjectError("Correct one continuous word range")
            text = command.get("text")
            if not isinstance(text, str) or len(text) > 2000:
                raise ProjectError("Correction must be text, at most 2000 characters")
            text = " ".join(text.split())
            selected = set(ids)
            edits["correction_ranges"] = [
                group for group in edits.get("correction_ranges", [])
                if not selected.intersection(range(group["start_id"], group["end_id"] + 1))
            ]
            for i in ids:
                edits["corrections"][str(i)] = text if i == ids[0] else ""
            if len(ids) > 1:
                edits["correction_ranges"].append({"start_id": ids[0], "end_id": ids[-1]})
                edits["correction_ranges"].sort(key=lambda group: group["start_id"])
        elif action == "assign_speaker":
            speaker = str(command.get("speaker", ""))
            if speaker not in edits["speakers"]:
                raise ProjectError("Name this speaker before assigning words")
            for i in ids:
                edits["assignments"][str(i)] = speaker
        elif action == "rename_speaker":
            speaker, name = str(command.get("speaker", "")), str(command.get("name", "")).strip()
            if not re.fullmatch(r"s[1-9][0-9]?", speaker) or not name or len(name) > 100:
                raise ProjectError("Speaker name must be 1 to 100 characters")
            edits["speakers"][speaker] = name
        elif action == "cut_boundary":
            match = next((c for c in edits["cuts"] if c["id"] == command.get("cut_id")), None)
            if match is None:
                raise ProjectError("That cut no longer exists")
            start, end = quantize(project, number(command.get("start"))), quantize(project, number(command.get("end")))
            if end <= start:
                raise ProjectError("The cut must have a positive duration")
            match.update(start=start, end=end)
        elif action == "caption":
            cue_id = command.get("cue_id")
            cue = next((c for c in caption_cues(project) if c["id"] == cue_id), None)
            if cue is None:
                raise ProjectError("Caption anchors changed. Refresh captions first.")
            text = command.get("text")
            if not isinstance(text, str) or len(text) > 1000:
                raise ProjectError("Caption must be text, at most 1000 characters")
            start = number(command.get("start", cue["start"]))
            end = number(command.get("end", cue["end"]))
            duration = view_project(project)["duration"]
            if not 0 <= start < end <= duration + 1e-6:
                raise ProjectError("Caption times must lie within the edited media")
            for other in caption_cues(project):
                if other["id"] != cue_id and start < other["end"] - .001 and end > other["start"] + .001:
                    raise ProjectError("Caption overlaps another cue. Adjust the adjacent cue first.")
            base_project = copy.deepcopy(project)
            base_project["edits"]["captions"].pop(cue_id, None)
            base_cue = next(c for c in caption_cues(base_project) if c["id"] == cue_id)
            edits["captions"][cue_id] = {
                "text": text.replace("\r\n", "\n").replace("\r", "\n"),
                "start_offset": start - base_cue["start"], "end_offset": end - base_cue["end"],
            }
        else:
            raise ProjectError("Unknown edit action")
    result["revision"] += 1
    result["updated_at"] = utcnow()
    return validate_project(result)


def atomic_json(path, data):
    path = Path(path)
    # Compact encoding uses the C encoder rather than hundreds of thousands of
    # tiny Python writes for a full transcript. Keep both durability barriers.
    payload = (json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".partial")
    try:
        with temporary.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


class ProjectStore:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

    def directory(self, project_id):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", str(project_id)):
            raise ProjectError("Invalid project ID")
        return self.root / project_id

    def save(self, project):
        validate_project(project)
        with self.lock:
            path = self.directory(project["id"]) / "project.json"
            if path.exists():
                # A valid previous revision is the recovery point. Never replace
                # it with an unreadable partial file after an interrupted write.
                try:
                    previous = json.loads(path.read_text(encoding="utf-8"))
                    validate_project(previous)
                    atomic_json(path.with_name("project.backup.json"), previous)
                except (ValueError, OSError):
                    pass
            atomic_json(path, project)
        return project

    def load(self, project_id):
        with self.lock:
            directory = self.directory(project_id)
            path = directory / "project.json"
            try:
                return validate_project(json.loads(path.read_text(encoding="utf-8")))
            except FileNotFoundError:
                raise ProjectError("Project not found") from None
            except (ValueError, OSError):
                backup = directory / "project.backup.json"
                try:
                    result = validate_project(json.loads(backup.read_text(encoding="utf-8")))
                except (ValueError, OSError):
                    raise ProjectError("Project file and recovery copy are unreadable. Preserve the folder for recovery.") from None
                result["recovery_notice"] = "Recovered the last valid saved revision after an interrupted or corrupt write."
                atomic_json(path, result)
                return result

    def edit(self, project_id, command):
        with self.lock:
            return self.save(apply_edit(self.load(project_id), command))

    def list_projects(self):
        result = []
        for path in self.root.glob("*/project.json"):
            try:
                project = self.load(path.parent.name)
                result.append({"id": project["id"], "title": project["title"], "updated_at": project["updated_at"],
                               "word_count": len(project["words"]), "duration": sum(r["source_end"] - r["source_start"] for r in keep_ranges(project)),
                               "source_duration": project["media"]["duration"]})
            except ProjectError:
                continue
        return sorted(result, key=lambda p: p["updated_at"], reverse=True)
