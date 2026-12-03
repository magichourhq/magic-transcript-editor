# Local playback copies

The importer can read AIFF audio and FFV1 video in Matroska even when the installed browser cannot decode those formats. A local playback copy supplies browser-compatible media while preserving the original for recognition, exports and interchange. This uses FFmpeg already required by the app. It downloads nothing and uses no model.

`magic_transcript_editor.playback` renders the **entire original source**, independently of current cuts, using the same `media.render_ranges` source-clock renderer as export. Video becomes H.264 YUV 4:2:0 plus AAC in MP4. Audio becomes stereo 48 kHz signed 16-bit PCM WAV. The copy preserves source time zero, relative stream offsets and the renderer's treatment of missing stream tails. Its final duration is rounded to the project frame grid, with a difference of less than one frame. Transcript and edit timestamps continue to refer to the original source clock. Recognition and export never use the playback copy.

This is a playback compatibility conversion, with video/audio encoding losses where applicable. It does not repair recognition, denoise sound, invent diarization or establish human listening quality. Browser decoding still needs testing with the installed browser. The component tests establish local conversion and integrity, not a browser pass.

## Measured native browser workflows

On the tested Ubuntu/Chromium installation, an eight-second AIFF imported through
the normal file picker but raised browser media error 4. The visible **Make a
playback copy** action completed locally, and the resulting WAV decoded and
advanced during Play. The same project then ran actual local recognition (22
words), a one-second transcript cut and Undo, caption edits, and a seven-second
WAV/SRT/MLT/marker export. Six source-relative audio correlation windows passed.
See `evidence/aiff-browser-playing-copy.json`,
`evidence/aiff-native-cut-workflow.json` and
`evidence/aiff-cut-r8-audio-preservation.json`.

A generated four-second FFV1/PCM Matroska file exposed a different failure:
Chromium reported ready media while displaying no picture (`videoWidth=0`). The
player now detects that condition for an imported video and offers the same
repair. The completed H.264/AAC copy displayed 320×180 video and advanced during
Play. The saved project hash remained unchanged. The first failed detection
attempt is retained separately from the passing retest in
`evidence/ffv1-browser-playback-fixed.json`. Native before/after screenshots were
inspected, and the temporary browser was closed. These passes cover those exact
formats and browser; they do not establish all-codec or subjective sound quality.

## API for application integration

```python
from magic_transcript_editor.playback import get_playback_info, prepare_playback

info = get_playback_info(project, project_dir)
# {"status": "not_ready", "version": "playback-v1"}

info = prepare_playback(project, project_dir, progress=on_fraction, cancel=event)
# {
#   "status": "ready", "file": ".work/playback-v1/playback.mp4",
#   "name": "playback.mp4", "content_type": "video/mp4",
#   "source_sha256": "...", "sha256": "...", "bytes": ...,
#   "duration": ..., "source_duration": ..., "frame_count": ...,
#   "version": "playback-v1", "render_version": "...",
#   "has_video": True, "verified_at": "...", "integrity_check": "sha256",
#   "reused": False
# }
```

`project_dir` is an existing project directory. The only returned media path is a fixed relative path below that directory; callers map it to their own guarded local route. Callers own job status, cancellation controls and browser UI. The component does not modify the project dictionary or save any revision. `progress` accepts a fraction from zero through one. `cancel` is an optional object with `is_set()`, such as `threading.Event`. Cancellation raises `media.Cancelled`; bad source data or checksums raise `ProjectError`. A failed preparation must be shown as a failed job rather than a ready copy.

`get_playback_info` is read-only and lightweight. It reads a small completion receipt and compares cache version, renderer version, source metadata, and source/output stat fingerprints. It performs no subprocess work or whole-file hashing. A matching completion receipt returns `integrity_check="unchanged_stat_fingerprints"`. This is explicitly the latest stat check against previously verified hashes, not a fresh hash verification. A repair/preparation action should call `prepare_playback`, which verifies the actual source and completed output hashes before reusing a cache. This detects even a changed file whose byte count and modification time were deliberately preserved. If normal file stats or the renderer version change, the lightweight view returns `not_ready`.

For audio, `frame_count` is `None`; the internal renderer still rounds its final duration to the project's frame grid. For video it is the verified encoded video frame count. Both kinds start at source time zero.

## Completion and interruption

The only cache directory is `.work/playback-v1/`. Fixed final names are `playback.mp4` or `playback.wav`, plus `receipt.json`. The receipt includes the source SHA-256, output SHA-256, renderer version, source/output fingerprints, duration, video frame count and verification time. It is not part of the native project edit state or a replacement for the original media.

Preparation verifies the original checksum first and again after rendering. It writes a private temporary directory inside the cache, verifies actual encoded stream durations/frame counts through the existing renderer, then atomically replaces the completed media. It publishes and fsyncs the JSON completion receipt last. An interrupted process may leave an unmarked disposable file, but that file cannot be reported ready. Cancellation or failure removes its temporary build directory and leaves the original and edits unchanged. A retry revalidates the source and creates or verifies a complete copy.

Per-directory thread and OS file locks serialize preparation by local app processes. Waiting for a lock is cancellable. Cache and source symlinks, special files and source path escapes are rejected. No network protocol is enabled by this component. Failed integrity checks remove the completion marker before raising or rebuilding; partial or malformed receipts never count as completion.

## Actual component checks

Run:

```sh
python3 -m unittest discover -s tests -p test_playback.py -v
```

The tests generate their own temporary media and remove it after all FFmpeg children finish. No customer interview, running server, model or existing browser is touched. The stereo AIFF test uses distinct changing frequencies per channel and compares decoded PCM at 0.1, 0.5 and 0.9 source seconds, including when the project's cuts would otherwise exclude part of that source. The FFV1/PCM Matroska test verifies H.264/AAC output, actual stream duration and all 30 encoded frames. Additional cases verify valid reuse without rerendering, corrupt output repair, source hash rejection with preserved file stats, renderer/stat invalidation, partial/malformed receipt rejection, cancellation after actual rendering, cancellation of an actual FFmpeg child followed by retry, cancellation while waiting for a lock, real decoder failure and path guards. These do not substitute generated words for actual recognition.
