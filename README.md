# Magic Transcript Editor by Magic Hour

A free, open-source local editor that cuts actual video and audio by editing its
transcript. Click a word to seek, select a passage and choose **Cut media**, and
restore struck words whenever you need them. Your original recording stays intact.

**Correct text** changes transcript and caption text. **Cut media** removes that
source interval from the edit. Text corrections never remove media or replace a
voice.

## Download and run

The tested build targets **Ubuntu 24.04, Linux ARM64/aarch64** with Python 3.12,
glibc 2.39, system FFmpeg/ffprobe and a browser with H.264/AAC playback.
The application needs no pip or npm packages.

Download the application archive, model-pack archive, `bundle-manifest.json` and
`SHA256SUMS` from the
[v0.1.0 release](https://github.com/magichourhq/magic-transcript-editor/releases/tag/v0.1.0).
On the offline machine, put those four files together and run:

```sh
sha256sum -c SHA256SUMS
tar -xzf magic-transcript-editor-linux-aarch64-app.tar.gz
tar -xzf magic-transcript-editor-linux-aarch64-model-pack.tar.gz
./magic-transcript-editor-linux-aarch64/app/install.sh \
  --prefix "$PWD/magic-transcript-editor-installed"
./magic-transcript-editor-installed/magic-transcript-editor
```

Python, FFmpeg/ffprobe, the browser and system libraries must already be installed.
The installer never downloads dependencies. See [offline installation](docs/offline-install.md)
for prerequisites, verification and browser selection. The server listens only
on loopback, normally `http://127.0.0.1:8765`. Keep it local.

## Edit a recording

1. **Import media** makes a project-owned copy with a checksum.
2. **Transcribe locally** runs the pinned English Whisper small.en Q5_1 model
   through whisper.cpp. Completed five-minute chunks can be resumed after interruption.
3. Click words to seek. Select a range and choose **Cut media**, **Restore media**,
   **Undo** or **Redo**. Choose **Correct text** separately to fix recognition mistakes.
4. Name speakers and assign passages manually. Automatic diarization is not included.
5. Review rendered previews around cut points and adjust estimated word boundaries.
6. Edit caption text and times in **Captions**. Review captions after changing cuts.
7. Export a video cut, WAV, SRT, editable Shotcut MLT and marker CSV. Save a native
   `.mhte` project containing the original media, transcript, edits and history.

Edits save atomically, with a previous valid recovery copy. Up to 200 undo states
survive reopening. Browser Edit playback skips source ranges and can pause while
seeking; rendered previews and exported media show the actual joins.

See [playback copies](docs/playback-copy.md), [recovery](docs/recovery.md),
[correction ranges](docs/correction-ranges.md) and
[Shotcut source relocation](docs/shotcut-source-relocation.md).

## Run from source

```sh
git clone https://github.com/magichourhq/magic-transcript-editor.git
cd magic-transcript-editor
```

Place a verified release model pack at `model-pack/`, or build it while online:

```sh
python3 scripts/build_model_pack.py
python3 scripts/verify_model_pack.py --pack-dir model-pack
python3 -m magic_transcript_editor --model-pack model-pack
```

The model builder needs Python 3.12, CMake, GCC and the documented Ubuntu/Debian
runtime notices. See the [pinned build recipe and checksums](docs/model-pack.md).
The editor itself never downloads a model or falls back to a remote service.
Project data defaults to `~/.local/share/magic-transcript-editor`; use
`--data-dir /your/project/folder` to choose another directory.

`install.sh` installs generated application archives with an `app-manifest.json`.
For a source checkout, use the module command above, or generate both archives:

```sh
python3 scripts/package_offline.py --output-dir dist
```

## Tests and measured scope

```sh
python3 -B -m unittest discover -s tests -v
```

Install FFmpeg, ffprobe and Node.js for the synthetic media and JavaScript checks.
The native transcription recovery tests also need Linux pidfd support, a C
compiler available as `cc` and the C standard library headers. On Ubuntu, install
`gcc` and `libc6-dev` for these tests.

Keep the verified model pack at `model-pack/` for checks that use it. The test
suite reports skips when a prerequisite is missing. Browser automation scripts
have their own prerequisites.

The original local build passed 415 regression tests and actual offline interview,
audio-only, interruption-recovery and Shotcut workflows. The interview cut was
300.60 seconds. See [tested workflows and limits](docs/verification-status.md).
Only Linux ARM64 was tested. A new application directory on a provisioned host
was tested, rather than a fresh operating-system installation.

Actual Descript outputs, human hands-on time, cleanup effort, listening quality,
human-reference word-error rate and original-source lip-sync were not measured.
This project makes no proprietary recognition or cleanup-model parity claim.

## License and components

Original application code and product assets: [MIT](LICENSE). The model pack
has separate MIT and GCC runtime terms, retained source and notices. See
[third-party notices](THIRD_PARTY_NOTICES.md), the
[model/license manifest](MODEL_LICENSE_MANIFEST.json), and the
[Audapolis and StoryToolkitAI review](docs/component-review.md). No code or product
assets from those editors were copied. The editor uses its own design and assets.

The small real recognition fixtures derive from a CC BY 3.0 public interview;
[attribution and modifications](benchmark/source-license-notes.md) apply separately.
The participants and publisher do not endorse this project.

No remote recording, hosted transcription, publishing service, synthetic voice
repair, proprietary cleanup model or general-purpose timeline editor is included.
