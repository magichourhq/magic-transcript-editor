# Component and model review

Reviewed on 2026-12-02 before the implementation clock. This is a source and license inspection, not an execution result. No code, artwork, branding or assets from Descript, Audapolis or StoryToolkitAI have been incorporated by this review.

## Decision

Implement the local editor independently, with a source-timed edit list, separate transcript correction commands, FFmpeg as an external system prerequisite, and a pinned whisper.cpp subprocess. Use an English small.en model in a separate checksummed pack. Do not call this a clean-room process: public open-source code was inspected for architecture and compatibility. Do not claim parity with any proprietary transcription, alignment or cleanup model.

## Audapolis

Inspected [bugbakery/audapolis at e82659e33d931d1549a53750a7042596b6908439](https://github.com/bugbakery/audapolis/tree/e82659e33d931d1549a53750a7042596b6908439), committed 2026-06-24. Its [license](https://github.com/bugbakery/audapolis/blob/e82659e33d931d1549a53750a7042596b6908439/LICENSE) is AGPL-3.0. Relevant components are:

- [document.ts](https://github.com/bugbakery/audapolis/blob/e82659e33d931d1549a53750a7042596b6908439/app/src/core/document.ts): versioned native projects, source references, per-item source start/duration, and serialization.
- [transcript_correction.ts](https://github.com/bugbakery/audapolis/blob/e82659e33d931d1549a53750a7042596b6908439/app/src/state/editor/transcript_correction.ts): correction preserves the selected media duration and source, including an empty-text representation. This supports keeping text correction distinct from cutting.
- [edit.ts](https://github.com/bugbakery/audapolis/blob/e82659e33d931d1549a53750a7042596b6908439/app/src/state/editor/edit.ts): selection editing and speaker-boundary handling.
- [OTIO export selector](https://github.com/bugbakery/audapolis/blob/e82659e33d931d1549a53750a7042596b6908439/app/src/pages/Editor/ExportOptions/Otio.tsx): editable interchange through several adapters.

These components are technically relevant but are not permissively licensed drop-ins. Copying or adapting their implementation would require satisfying the applicable AGPL obligations and corresponding-source terms. This build instead writes original implementations and retains the inspected version as a reference. No Audapolis fonts, logo or other assets are reused.

## StoryToolkitAI

Inspected [octimot/StoryToolkitAI at 91ab42b11f509aa84bb3801a5a1ba31cf5cf74cb](https://github.com/octimot/StoryToolkitAI/tree/91ab42b11f509aa84bb3801a5a1ba31cf5cf74cb), committed 2026-07-27. Its [license](https://github.com/octimot/StoryToolkitAI/blob/91ab42b11f509aa84bb3801a5a1ba31cf5cf74cb/LICENSE) is GPL-3.0. The [transcription module](https://github.com/octimot/StoryToolkitAI/blob/91ab42b11f509aa84bb3801a5a1ba31cf5cf74cb/storytoolkitai/core/toolkit_ops/transcription.py) includes segment IDs, word precision, timeline timecodes, speaker metadata, dirty state, delayed saves, backups and SRT export. Its [Resolve integration](https://github.com/octimot/StoryToolkitAI/blob/91ab42b11f509aa84bb3801a5a1ba31cf5cf74cb/storytoolkitai/integrations/mots_resolve.py) is an integration reference.

Direct reuse would require GPL compliance and would bring a substantially larger Python/ML dependency surface. This build reimplements only the needed local project, captions and interchange behavior. It does not include the assistant, search, remote-model features or Resolve API integration. It does not redistribute gated diarization weights or infer their rights from the application's GPL license.

## Pinned runtime and model pack

Use [whisper.cpp v1.9.6, commit 96ec4d9823e9d0211944172da35f9f29134af990](https://github.com/ggml-org/whisper.cpp/tree/96ec4d9823e9d0211944172da35f9f29134af990), under [MIT](https://github.com/ggml-org/whisper.cpp/blob/96ec4d9823e9d0211944172da35f9f29134af990/LICENSE). Its CLI supports CPU inference, full JSON output, word segmentation and DTW token timestamps. Candidate command after converting input audio to mono 16 kHz PCM WAV:

```sh
whisper-cli -m model-pack/ggml-small.en-q5_1.bin -f audio16k.wav -l en -ojf -ml 1 -sow -dtw small.en -of transcript
```

DTW is an alignment candidate to measure on the fixture, not a guarantee of accurate cut boundaries. Test its actual memory, speed, timing and pronunciation errors before enabling it by default. Manual named-speaker labels are sufficient for this scope; automatic diarization is not promised.

The candidate [ggml-small.en-q5_1.bin](https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-small.en-q5_1.bin) is pinned to Hugging Face revision `5359861c739e955e79d9a303bcbc70fb988958b1`. The [model card](https://huggingface.co/ggerganov/whisper.cpp/blob/5359861c739e955e79d9a303bcbc70fb988958b1/README.md) identifies MIT licensing; the [upstream Whisper license](https://github.com/openai/whisper/blob/86098128c0b4f24f0e2aa2994de830614b474227/LICENSE) is MIT. Preserve both model and engine notices in the pack. Exact expected bytes and SHA-256 are in [model-sources.json](../licenses/model-sources.json). Metadata checksums are not proof that a local artifact passed verification; downloaded bytes must be hashed separately.

Build a CPU runtime from the pinned source. Record compiler, CMake flags, platform, architecture, shared-library dependencies and binary hash. The tested platform claim must match the actual clean-install test. Do not claim macOS or Windows installation from a Linux-only result. A ready offline install requires the runtime, model, notices and documented system prerequisites to be present before disconnecting the network.

## FFmpeg and interchange

Use the system FFmpeg executable without bundling it in this task's installer. Record the installed version, build configuration and license in test receipts. [FFmpeg's official license notes](https://ffmpeg.org/legal.html) distinguish its LGPL base from optional GPL components. A binary's actual flags and linked components determine its licensing; do not label the whole dependency stack MIT. Packaging FFmpeg later would need the matching license notices and corresponding-source compliance for the exact binary.

An original marker or editor-project writer avoids a runtime interchange dependency. [OpenTimelineIO](https://github.com/AcademySoftwareFoundation/OpenTimelineIO/blob/main/LICENSE.txt) is a separately available Apache-2.0 option if native OTIO parsing becomes necessary. Neither a syntactically valid interchange file nor a successful export proves handoff. Open the delivered file in the one frozen external editor, verify source paths, retained cuts, total duration, captions/markers and A/V sync, and retain native evidence.

## Claims held until tests

No reference-application hands-on time, recognition comparison, cleanup comparison, five-minute cut result, offline install pass, model-byte checksum pass, interchange pass or A/V-sync pass is established by this review. Record each from actual runs. Public Descript workflow documentation can pin expected behaviors but cannot support an invented Descript execution metric.
