# Offline installation

The supplied application/model pair targets **Ubuntu 24.04, Linux aarch64**. It installs into a new or empty user-writable directory. It does not install Python, FFmpeg, ffprobe, a browser or system libraries. A clean application directory on this provisioned host is different from a fresh operating-system installation; only the workflows with retained test receipts are claimed.

## Prerequisites already present on the offline machine

- Python **3.12**, the tested version. Other Python versions have not been verified. No pip packages or virtual environment are required by the application.
- System `ffmpeg` and `ffprobe`, including the codecs used by the tested media export. The tested host uses FFmpeg 6.1.1. No FFmpeg binary is bundled.
- A local browser. The installer recognizes Chromium, Firefox and Google Chrome command names, or accepts `--browser /absolute/path/to/browser`. It checks availability without opening the browser and retains the selected executable in the launcher.
- The Ubuntu 24.04 aarch64 system runtime, including glibc. The supplied recognizer was built/tested with glibc 2.39.
- Ordinary `tar` and `sha256sum` tools for unpacking and integrity checks.

The installer has no apt, pip, npm, account sign-in, model download or network fallback. Missing prerequisites produce a local error explaining what is absent. Provision them separately before going offline.

## Verify and install the local archives

The two archives extract into sibling `app/` and `model-pack/` directories. Run these commands in the directory containing both delivered archives, `bundle-manifest.json` and `SHA256SUMS`:

```sh
sha256sum -c SHA256SUMS
tar -xzf magic-transcript-editor-linux-aarch64-app.tar.gz
tar -xzf magic-transcript-editor-linux-aarch64-model-pack.tar.gz
./magic-transcript-editor-linux-aarch64/app/install.sh \
  --prefix "$PWD/magic-transcript-editor-installed"
```

For a separately located model pack, add `--model-pack /absolute/path/to/model-pack`. Use `--browser /path/to/browser` if needed. The prefix must be new or empty; existing installations and projects are never overwritten.

Before copying, the installer checks every listed application file and the pinned model pack. It then checks the copied model pack, tests application import/help, creates an explicit-path launcher and records `installation-receipt.json`. The installed layout is:

```text
magic-transcript-editor-installed/
  app/                         original application source, docs and notices
  model-pack/                  verified runtime, model, notices and source archive
  data/                        initially empty local projects and job receipts
  magic-transcript-editor      launcher with explicit model and data paths
  installation-receipt.json   exact local installation checks
```

No existing project folder, media, export, browser profile, credential, Git history or development dependency directory is copied into an installation. Benchmark media is a separate deliverable. The small public interview recognition JSON retained for parser tests carries its own attribution in `THIRD_PARTY_NOTICES.md`.

## Launch and use local files

```sh
./magic-transcript-editor-installed/magic-transcript-editor
```

The launcher starts the app on loopback and opens the selected local browser.
The browser option is one executable path, without embedded arguments; paths
with spaces and symlink dispatch names are preserved. See
[browser selection checks](installed-browser.md). To open the printed loopback
URL yourself, or use another local port:

```sh
./magic-transcript-editor-installed/magic-transcript-editor --no-browser --port 8766
```

Import a local audio/video file through the editor. Transcription uses the installed local model paths. Source media stays intact; correcting text and cutting media are separate commands. Projects, edits, completed transcription chunks and exports stay under the installed `data/` directory. Press Ctrl+C in the server terminal to stop it safely.

The install receipt confirms file integrity and startup checks. It does not claim a full workflow pass. The recorded clean offline workflow must additionally cover import, actual local transcription, seeking, text correction, media cuts, restore/undo, speakers, save/reopen, rendered join preview and the actual video/SRT/editable handoff.

## Produce the two archives locally

This step is for the source checkout after the original app and model pack are complete. It does not publish anything:

```sh
python3 scripts/package_offline.py --plan
python3 scripts/package_offline.py --output-dir dist
```

The bundler uses an explicit source allowlist. It excludes current project data, exported media, credentials, Git metadata and disposable build/install directories. It verifies the installed model pack, builds separate application/model archives, reads every archive member back to check size/SHA-256, and writes `bundle-manifest.json` plus `SHA256SUMS`. Model archives contain only the pack's listed files and manifest. Application archives include original source, tests, README/docs and notices, plus selected public benchmark metadata and the real parser sample JSON. Runtime tools are not downloaded during packaging or installation.

`--name NAME` changes both archive names and their common extraction root. Documentation examples above use the default name. Repackaging replaces the same local output names atomically after verification; retain any previously accepted final version separately before deliberately replacing it.

The original application is MIT licensed. The recognition executable contains MIT whisper.cpp code and statically linked GCC runtime components covered by GPLv3-or-later with GCC Runtime Library Exception 3.1. The converted model is MIT. The bundle preserves the exact notices and source provenance; it does not label the complete recognition binary MIT-only. See [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) and [model-pack.md](model-pack.md).

Preparing a model pack from source is a separate, explicitly online build step documented in [model-pack.md](model-pack.md). That builder needs Python 3.12, CMake, GCC and Ubuntu/Debian runtime package notices; those tools are not needed to run an already prepared offline installation.
