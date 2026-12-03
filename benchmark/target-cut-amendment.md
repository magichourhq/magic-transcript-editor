# Review amendment to the frozen rough cut

The frozen interview, source license, source SHA-256 and original target remain
unchanged. The first exported rough cut is retained as revision 11: 300.16
seconds, with its actual handoff and preservation receipts. It ended the first
question at “misconceptions and,” resumed after “The brief,” and ended the final
passage at “their free.” Those are incomplete phrases in the actual recognizer
output. This amendment proposes text-based editorial repairs rather than
silently replacing that baseline or claiming a human audition.

The revised target omits the opening fragment and “Absolutely, so let's,” keeps
the complete question and beginning of the answer, ends the second and third
passages at “users.” and “GNU.”, and includes the final sentence through
“issues.” Its planned retained source ranges are:

| Start | End | Seconds |
| ---: | ---: | ---: |
| 4.84 | 11.48 | 6.64 |
| 11.52 | 121.68 | 110.16 |
| 600.00 | 689.20 | 89.20 |
| 1199.40 | 1294.00 | 94.60 |

That totals **300.60 seconds**, or 5:00.60 at 25 fps. The 11.48–11.52 edit is
one video frame inside the model's estimated speaker-separating dash
(11.46–11.55). It preserves both neighboring estimated word ranges. The app
must render and play the proposed join before its boundary controls apply it.
Playing the preview in a browser establishes decoding, not human listening.
The camera transition, text punctuation and model timing do not confirm the
actual voice boundary or a clean audible join.

The retained word “their” at 1289.26–1289.56 is a reference-supported correction
candidate for “the.” A contemporary viewer quotation links the same interview
and gives that sentence beginning “The free software movement”; see
[the source post](https://trisquel.info/en/forum/stallman-talk) and
`docs/recognition-review.md`. This is corroborating text, not audio ground truth
or a word error rate. The correction must preserve source anchors, cuts and
media duration. The original recognized text remains in the project.

Speaker names come from the interview metadata. Bounded manual assignments can
label the question and answer using the reviewed text and pictures, with their
inferred status recorded. Remaining speech stays Unassigned until reviewed.
The final clip starts near an uncertain chunk seam: the resumed assembler
recovers a possible “We” spanning 1199.01–1199.55, overlapping the previous
token. Moving that start to 1199.00 is a separate 0.40-second alternative;
neither join is audio-confirmed. Retain the warning and do not claim automatic
diarization, a reviewed full transcript, or editorial acceptance.

The amendment was applied through the actual editor controls on 2026-12-02,
ending at **revision 36**. The proposed join was rendered and its native video
control played before Apply boundary. Correct text changed baseline word3101
from `their` to `the` without changing media cuts or original recognized words.
Question anchors12–27 were manually assigned to Nikola Danaylov and answer
anchors29–43 to Richard Stallman; all other words remain Unassigned. These
assignments retain the inferred status described above.

The mistaken edit near30–33 seconds passed Cut, Undo, Redo and Undo, restoring
the exact prior edits. A separate caption capitalization edit left media ranges
unchanged. The actual MP4, WAV, SRT, MLT, markers and attribution exported as
`cut-r36*`. Native Save produced244,774,731bytes with SHA-256
`13be7f7d2a372c822b1c760e9e17fb9728cb623eaf7ce5645a2ecd39a6c3f144`;
both archive member checksums and exact saved edit/undo history were checked.
The complete [native receipt](../docs/verification-status.md) and
[workflow harness](../scripts/apply_amended_cut_ui.py) identify actual timings
and source bytes. This automated control run is not measured human hands-on
time. A fresh Shotcut handoff and full playback check are recorded separately.
