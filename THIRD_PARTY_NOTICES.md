# Third-party notices

Magic Transcript Editor's original application code and original product assets are licensed under the repository's MIT [LICENSE](LICENSE). The model pack and benchmark material have the separate terms below. The complete installed recognition binary is not described as MIT-only.

## Recognition engine and model

- **whisper.cpp v1.9.6**, commit `96ec4d9823e9d0211944172da35f9f29134af990`. Copyright The ggml authors. MIT. The exact notice is retained in [licenses/whisper.cpp-MIT.txt](licenses/whisper.cpp-MIT.txt) and the installed model pack. [Pinned source](https://github.com/ggml-org/whisper.cpp/tree/96ec4d9823e9d0211944172da35f9f29134af990).
- **OpenAI Whisper small.en**, converted to GGML Q5_1. Copyright OpenAI. MIT. The upstream notice is retained in [licenses/openai-whisper-MIT.txt](licenses/openai-whisper-MIT.txt). The converted artifact is pinned by immutable revision, byte count and SHA-256 in [licenses/model-sources.json](licenses/model-sources.json). [Converted model card](https://huggingface.co/ggerganov/whisper.cpp/blob/5359861c739e955e79d9a303bcbc70fb988958b1/README.md).

The model pack includes the exact engine source archive and a file checksum manifest. It does not include a proprietary recognition, denoising or cleanup model, or gated speaker-diarization weights.

## Statically linked GCC runtime components

The supplied Linux aarch64 recognition executable was linked with `-static-libstdc++ -static-libgcc`. It contains GCC runtime components from **libstdc++-13-dev** and **libgcc-13-dev**, version `13.3.0-6ubuntu2~24.04.1`. These components are licensed under **GPL version 3 or later with the GCC Runtime Library Exception version 3.1**. The exception provides additional permission for eligible compilations; the original application remains separately MIT licensed.

The bundle and pack retain:

- [Exact system package copyright](licenses/GCC-runtime-copyright.txt), which identifies the runtime components and their terms.
- [GNU GPL version 3](licenses/GPL-3.0.txt).
- [GCC Runtime Library Exception version 3.1](licenses/GCC-Runtime-Library-Exception-3.1.txt), extracted without changing its wording from the package copyright.
- [Inspected archive and package provenance](licenses/gcc-runtime-sources.json). The installed pack manifest records the actual linked archive hashes, package versions and notice hashes for that build.

Primary reference: [GCC libstdc++ license documentation](https://gcc.gnu.org/onlinedocs/libstdc++/manual/license.html). The builder captures the actual system runtime notices on subsequent builds and refuses an unknown notice layout. A compiler or the complete GCC distribution is not included.

## System prerequisites, not bundled binaries

Python, FFmpeg, ffprobe, a browser, glibc and other host system components are installed separately by the user or system administrator. This bundle does not include their binaries. The installer performs local prerequisite checks and never installs system packages. FFmpeg's precise license depends on its build configuration; see [FFmpeg's official license notes](https://ffmpeg.org/legal.html). Do not apply the application's MIT license to those independent prerequisites.

## Public interview benchmark and derived sample transcripts

The optional benchmark documentation and retained recognition JSON derive from **Richard Stallman on Free Software: Freedom is Worth the Inconvenience**, Singularity Weblog, published 2016-04-01. Interview by Nikola Danaylov with Richard Stallman. [Original publisher video](https://www.youtube.com/watch?v=NB8mCcLRxlg). Licensed **CC BY 3.0**, [license](https://creativecommons.org/licenses/by/3.0/) and [legal terms](https://creativecommons.org/licenses/by/3.0/legalcode).

Benchmark modifications: a 30-minute excerpt, local codec/frame-rate normalization, local model transcription, and a transcript-driven cut. The retained 30-second JSON samples are recognizer output and can contain errors. No endorsement by the participants, publisher, Wikimedia or model authors is implied. Rights/provenance receipts and the complete attribution are in [benchmark/source-license-notes.md](benchmark/source-license-notes.md). No interview media is included in the application or model archives; separately delivered benchmark media retains this attribution.

## Inspected references

Audapolis (AGPL-3.0), StoryToolkitAI (GPL-3.0) and public Descript workflow documentation were inspected as references. Their application code, artwork, logos and other assets are not included. [Component review](docs/component-review.md) records the inspected versions and scope. The editor uses its own design and assets.
