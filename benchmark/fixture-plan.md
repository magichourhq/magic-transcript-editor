# Frozen interview and five-minute benchmark

Frozen before the implementation clock on 2026-12-02.

The fixture is a real interview, not generated dialogue: **Richard Stallman on Free Software: Freedom is Worth the Inconvenience**, published by **Singularity Weblog**, 2016-04-01. The two participants are interviewer **Nikola Danaylov** and interviewee **Richard Stallman**. Publisher context: https://www.singularityweblog.com/richard-stallman-singularity-free-software/ . Original publisher video: https://www.youtube.com/watch?v=NB8mCcLRxlg .

The local fixture `fixture-30m.mp4` contains the half-open interval **[120.000, 1920.000)** seconds of the Wikimedia 480p derivative. It is **1800.000000 seconds** in its video stream, audio stream, and container. The picture is H.264, 854 x 480, 25 frames/second; audio is AAC, stereo, 48000 Hz. The benchmark preserves the source content and normalizes its codec and frame rate. The model may make recognition errors. Source participants, publisher, and Wikimedia do not endorse Magic Hour or this editor.

Fixture SHA-256: `e0f2f50065a8cbd9dfd3560bfb9f28443a030f1b249e2a3897c8edaf24f4565f`.

## Frozen target cut

Retain these fixture-time intervals in this order. Their total is exactly **300.000 seconds** before word-boundary adjustment:

| Fixture in | Fixture out | Duration | Original interview in | Original interview out |
| ---: | ---: | ---: | ---: | ---: |
| 0.000 | 10.000 | 10.000 | 120.000 | 130.000 |
| 12.500 | 122.500 | 110.000 | 132.500 | 242.500 |
| 600.000 | 690.000 | 90.000 | 720.000 | 810.000 |
| 1200.000 | 1290.000 | 90.000 | 1320.000 | 1410.000 |

These are a reproducible editing target, not a claim that the resulting highlights are already editorially polished. After local recognition, snap planned cuts to whole-word boundaries, record the exact final ranges and duration, and assess continuity in playback. Do not silently rewrite this frozen target or call a different edit the same benchmark.

## Required operations

1. Import the local fixture, transcribe offline, align words, and seek by clicking words. Record cold transcription time separately from hands-on edit time.
2. Correct an **actual observed recognition error** in retained text. Candidate difficult terms include GNU, GNU/Linux, and participant names. Pin the original recognizer token, corrected text, word IDs, time range, and audio evidence after the first run. Never seed a fake recognition error or claim one before observing the model output. Text correction must leave media duration, source timing, and cut state unchanged.
3. Make a cut at a speaker transition. The planned first cut **[10.000, 12.500)** brackets a visible camera transition near **10.975** seconds of the fixture: a two-shot showing Danaylov before a Stallman close-up. This is a **candidate** speaker boundary, not an audio-verified turn annotation. Confirm the actual voice transition from the recognizer/audio; if necessary move this test to the first confirmed transition and record the changed source range before using it in measured runs.
4. Temporarily remove retained fixture-time **[30.000, 33.000)**, then restore it with undo. Verify the words, playback, captions, and exported map all contain that material again. Redo and undo once more. The final target must not retain this accidental removal.
5. Name speakers Danaylov and Stallman, edit a caption independently of media cuts, save the native project, close the app, reopen it, and export again.

## Expected handoff

Expected video: a local MP4 containing the retained source ranges in order, H.264/AAC, 854 x 480, 25 frames/second. Exact planned duration is 300 seconds; a word-snapped result must state its actual duration and deviation. No remote recording, cloud transcription, publishing, or general timeline editing is part of this workflow.

Expected SRT: UTF-8 captions retimed to the edited output, with corrected text and monotonically ordered nonnegative cues. Deleted words must not leak into captions. Editable captions remain independent of source-word timing and media deletion.

The chosen external editor is **Shotcut 24.02.29**. Export an editable MLT project referring to the fixture with the individual source in/out ranges, then actually open it in Shotcut, inspect clip boundaries, play the beginning, every join, and the ending, and compare duration and A/V sync with the MP4. A generated XML file alone does not pass this handoff.

The native editor project, fixture, MP4, SRT, editable MLT file, model/license manifest, tested offline install, and short comparison recording must remain local. No publication or spending is authorized. Descript access and any missing benchmark must be labeled honestly; neither public documentation nor this fixture establishes a hands-on Descript result.
