# Expected export and handoff, pre-build freeze

Target: a five-minute rough cut from the frozen 30-minute, two-speaker interview. Preserve source order. The fixture manifest pins the target source intervals. Word-boundary adjustments must be recorded against that baseline, with the resulting exact expected duration. This is a spoken interview rough cut, not a claim of an editorially finished five-minute story.

## Deliverables

- Native editable project: source media reference/copy, immutable word timing, original recognizer text, separate corrected text and speaker labels, source-time cut decisions, caption overrides, undo/redo state, and schema version. Reopening must reproduce the same edit and caption output. Provide a portable project archive including source if practical.
- Edited video: MP4, H.264, yuv420p, 854x480, constant 25 frames/s, AAC 48 kHz stereo (source mono duplicated if needed). No synthetic speech, cleaning, inserted B-roll or identity assets. Original source audio retained except explicit cuts. No watermark. Expected duration is sum of frame-quantized retained source ranges, tolerance one video frame.
- Edited audio: WAV PCM16 stereo 48 kHz for audio-only workflows and sync inspection.
- Captions: editable UTF-8 SRT on the EDITED timebase. Exclude cut words, include corrections, prevent captions spanning removed source material. Default at most two lines and 42 characters per line; preserve explicit user overrides when valid. Captions do not change the audio or media edit list.
- Editable handoff: Shotcut MLT XML linking the uncut local source, with the retained source ranges as individually editable timeline clips and an optional sidecar marker CSV. Source path relocation must have a documented repair.
- Short continuous recording of actual local-app workflow and tested external-editor opening. Include actual Descript output only if it is later available. Public docs do not count as Descript execution evidence.

## Frozen external editor

Shotcut, Ubuntu 24.04 arm64 distribution package candidate 24.02.29+ds-1build1, selected 2026-12-02 before implementation. It is free and open source. Install and record actual version after the clock starts. It is an external handoff target; the Magic Transcript Editor UI will not add a general timeline.

In Shotcut open the exported MLT, verify source resolves, at least two separate retained clips are editable, output length matches within one frame, video/audio play, and cut-point start/middle/end sync is checked. Import the edited MP4 and SRT separately. XML syntax validation alone is not a handoff pass.

## Test gates

0-4 hours: actual local transcription and word alignment, transcript click-to-seek and one actual transcript-driven media export.
4-8 hours: reversible word-range cuts, undo/redo, named speakers, save/reopen, separate text correction vs media removal, cut-point preview, editable captions.
8-12 hours: A/V sync, process interruption/recovery, errors in recognition/pronunciation, boundary cuts, video/SRT/MLT export, actual Shotcut opening, clean offline-install full workflow.

Record real times and receipts. Do not fast-forward the 12-hour clock or claim unperformed gates. Audio pronunciation errors remain audible after a text correction; synthesized voice repair is outside scope.
