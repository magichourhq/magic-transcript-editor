# Actual local format verification

`scripts/verify_media_formats.py` generates its own small signals and runs the
real importer, recognition-audio extraction, transcript-range edits, exporter and
FFmpeg decoder. It does not contact an editor server, run recognition, use the
interview, or change a saved project. Synthetic word anchors select known source
seconds. These checks do not establish recognition accuracy, subjective audio
quality or browser playback support for every container.

Run from the repository root, using the documented system FFmpeg prerequisite:

```sh
python3 scripts/verify_media_formats.py --output evidence/media-formats-current.json
```

The optional `--retain-fixtures evidence/media-format-fixtures` preserves the
small generated video reproducers. Generation arguments, exact hashes,
byte counts and their CC0 provenance are recorded in the JSON receipt. All other
media and render intermediates live in a `TemporaryDirectory` and are removed
after their child processes finish.

The harness records hashes of the renderer, domain module, tests and harness,
checks that these sources remain unchanged during the run, and reports failure
if the source changes. Retained files use a hash suffix when a filename already
contains different bytes. This matters because a new Matroska container can have
different IDs even when its generated picture and audio are identical.

The audio check imports eight real encodings: mono 16 kHz WAV, stereo 48 kHz WAV,
44.1 kHz MP3, 44.1 kHz FLAC, Vorbis/Ogg, Opus/Ogg, AAC/M4A and mono AIFF. Each
source has a continuously changing signal; stereo sources have different left
and right signals. Cutting the first and last second and a middle range leaves
two actual source clips. The exported 48 kHz stereo PCM is compared with decoded
source audio at six retained positions. The recognition WAV must be mono 16 kHz
and preserve the imported playback duration. Lossy input decoding is the
reference, so these checks do not claim that transcoding restores information
lost by MP3, Opus or AAC.

The video checks cover actual variable frame intervals of 40 and 80 milliseconds,
audio that outlasts picture, picture that outlasts audio, and a retained range
entirely after one of the streams ends. The exporter must produce the frame count
and duration it reports, retain an actual video stream in a video project and
provide silence after source audio ends. Existing delayed-stream and unusual
container-origin checks remain in `tests/test_review_regressions.py`; see
`docs/media-time.md` for the supported timestamp policy.

Additional checks encode a frame number as eight black/white picture bars. They
decode every retained frame and compare it with the source picture actually held
at that source timestamp. The stereo audio changes continuously and is checked
against the same source positions. These checks cover cuts at the beginning,
middle and end, nonzero source starts, joins, clamped seeks into an audio tail,
missing saved video-end metadata, and an actual Matroska source without recognized
stream-duration tags. That source keeps its valid four-second container duration;
the test renames equal-size EBML tag names with CRC writing disabled, without
changing media timestamps or codec data.

The first receipt, `evidence/media-formats-before-fix.json`, found two real defects
in the then-current renderer. A four-second MKV containing only two seconds of
picture exported 50 video frames while reporting 100. An end-only retained range
produced an MP4 with no video stream. A four-second VFR source exported 99 video
frames while reporting 100. The receipt preserves the failures and generated
reproducers. The early optional-retention helper overwrote the same-named generated
files on a later run. Consequently, the original retained-fixture hashes in those
early receipts no longer match the current retained bytes. The historical logs
remain evidence of those observed runs, but are not byte-exact input bundles.

`evidence/media-formats-content-source-pinned.json` independently passes seven
tests and 27 measurements against the renderer with video-tail padding and an
earlier seek. `evidence/media-formats-identical-fixture-comparison.json` compares
the renderer from local commit `49bf585` with the fixed renderer on identical
currently retained inputs. All four baseline cases fail and all four fixed cases
pass, including a VFR first-picture error that a frame-count check alone misses.
That receipt identifies the exact renderer sources and exact retained input hashes.

The first sparse-frame check, captured in
`evidence/media-formats-sparse-vfr-review.json`, uses a six-second source with
pictures at zero, two and four seconds. It fails with the fixed one-second
preroll: the picture appears 0.8 seconds early, and a cut wholly inside the final
held picture fails export verification. The regression was then strengthened to
a twelve-second source whose pictures occur at zero, four and eight seconds.

`evidence/media-formats-final-content-source-pinned.json` passes all eight tests
and 29 measurements after the renderer starts its seek early enough for the
actual packet presentation gap. It compares 536 coded picture frames with zero
mismatches and 105 source-relative audio windows, including the four-second-gap
source and joins. Exact source hashes remained unchanged during the run, and all
retained fixture hashes in this final receipt match the stored files. This is
bounded format and timing evidence for these generated inputs. It does not
establish support for every possible VFR encoding, recognition accuracy,
subjective audio quality or any proprietary-model comparison.
