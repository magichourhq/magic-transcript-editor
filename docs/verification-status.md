# Tested workflows and limits

These results were recorded on 2026-12-02 for the frozen application source
`d73b361a5d0f79e66bc61d4722e07a3224df60d9`. They describe the tested local
application and offline installation. GitHub publication does not add other
platforms or establish recognition-quality parity.

## Public source and release

The 13 application files in this repository are byte-identical to the frozen
core identified by [SOURCE_PROVENANCE.json](../SOURCE_PROVENANCE.json). Public
documentation has been adapted for this source repository. The application and
model release archives preserve the original tested bytes; their checksums
identify those separate artifacts. The model build recipe is supplied for
preparing the pinned pack from source.

The source tests must also run from a fresh independent GitHub clone. That
publication check is separate from the historical application and installation
results below. This page does not claim a fresh-clone test result.

## Tested environment

Ubuntu 24.04 on Linux ARM64/aarch64, Python 3.12.3, glibc 2.39,
FFmpeg 6.1.1 and system Chromium. Python, FFmpeg/ffprobe and a browser must
already be installed.

The supplied model pack uses whisper.cpp v1.9.6 and English Whisper small.en
Q5_1. Its runtime, model, source archive and notices are checksummed.
See [offline installation](offline-install.md),
[model pack](model-pack.md) and
[third-party notices](../THIRD_PARTY_NOTICES.md).

## Recorded passes

| Workflow | Result and scope |
| --- | --- |
| Application regression tests | 415 tests passed against the frozen application. Some tests require FFmpeg, Node.js or the separately prepared model pack. A source-only test run can skip unavailable integrations. |
| Offline installation and transcription | A new application directory and project completed actual local recognition of the frozen 30-minute interview. Network access was restricted to loopback. An interrupted recognition job resumed from saved chunks. This was a provisioned host, not a fresh operating-system installation. |
| Transcript editing | A second fresh-data workflow exercised word seeking, text correction, media cuts, restore, undo/redo, manual speaker assignments, rendered cut previews, caption edits, native Save/Reopen and export through automated native browser controls. Text correction and media removal remained separate commands. |
| Actual interview output | The transcript-driven edit exported 300.60 seconds of video: 7,515 frames at 25 fps, a separate WAV, 65 SRT cues, marker CSV and a four-clip Shotcut MLT. |
| Editable handoff | Shotcut opened the MLT and flattened MP4. Checks covered clip ranges, sampled joins and ending, source relocation, and a separate split/Save/Reopen. Native SRT import and continuous five-minute Shotcut playback were not tested. |
| Recovery | Separate owned-server interruption tests covered an atomic save interrupted before replacement and an export interrupted during rendering followed by a successful retry. These were process-crash tests, not power-loss or disk-failure tests. |
| Audio-only editing | Fresh recognition, two text corrections, a media cut, undo/redo/restore, captions and native Save/Reopen passed on a separate audio-only fixture. |
| Playback and output checks | Complete 1x Source and Current edit playback passed the recorded browser checks. Sampled source-relative sync checks and comparisons of all prescribed output video frames also passed their stated checks. |

## Limits

Browser Current edit playback skips source ranges and can pause while seeking.
The complete installed edit playback recorded three waits; a stricter diagnostic
also observed two callbacks exactly at removed-range outpoints. This is not a
seamless-playback claim. Use rendered join previews and exported media to review
the actual cut.

Recognizer word boundaries are estimates. Speaker labels are assigned manually;
automatic diarization is not included. The interview boundary and targeted text
correction were not confirmed by human listening.

Actual Descript outputs, human hands-on time, cleanup effort, listening quality,
human-reference word-error rate and original-source lip-sync were not measured.
Pixel and source-relative sync measurements do not establish editorial quality
or proprietary-model parity.

macOS, Windows, x86-64, older glibc versions, other Python versions and fresh
operating-system installation remain untested. No remote recording, hosted
transcription, publishing service or general timeline editor is included.
