# Caption drafts when another window changes the media

Caption drafts belong to the open browser tab. Saved caption edits belong to the
project. A draft does not change the transcript or remove footage.

If another window cuts or regroups the draft's source words, the caption anchor
ID can disappear. Saving from the older window receives a revision conflict and
loads the current project. The draft stays in the Captions tab, even when no
active captions remain. It displays:

- The unsaved text and its previous edited start/end times. These remain editable.
- Its original caption and source-time context when captured with the draft, plus
  its source anchor ID. Older drafts without that context still retain their exact
  text, times and anchor ID.
- An explanation that the source words changed elsewhere. The previous edited
  times do not describe the new edit.
- A disabled Save caption button. A draft cannot be silently assigned to a
  different caption.

Restoring the same media and caption anchors in another window, then refreshing
the project in the original window, makes the retained draft saveable again.
Alternatively, **Discard draft** clears only that one local draft. It does not
write a project revision or change saved captions, cuts, source media or other
drafts. **Undo discard** appears in the same row and receives keyboard focus.
Undo restores the draft while that row remains visible, without replacing any
newer draft for the same anchors. This is a tab-local action, not a persistent
project undo entry; leaving or rerendering the view removes that undo affordance.

The existing guards continue to require saving, resetting or discarding drafts
before export, media edits or project navigation. An inactive draft always has a
visible escape through Discard draft. A caption typed while an earlier failed
save is pending is retained in preference to the older submitted text.

## Verification

`python3 -m unittest tests.test_caption_conflicts tests.test_caption_drafts -v`
runs the actual `app.js` input, save, revision-conflict refresh, discard, undo,
export and navigation handlers in an isolated Node VM. The before/after project
revisions are produced by the Python domain model from synthetic words. No real
project, browser, server or media file is changed.

Before the fix, four of the initial five conflict checks failed: drafts vanished
when some or all source cues disappeared, no discard escape existed, and newer
input typed during a failed save was overwritten. After the fix, all seven
conflict checks and six existing draft navigation/race checks pass. The checks
also cover old drafts without context, clearing only one draft, restoring the
original anchors and refusing to overwrite a newer draft during Undo discard.
This is handler-level proof; it does not claim native browser visual verification.

Native Chromium proof on an independently imported eight-second licensed audio extract also passed. A real local-model transcript produced cue `w0-11`. A separate HTTP edit removed that cue while the browser kept a draft; Save received an actual409 revision conflict. The draft stayed visible, Discard/Undo discard retained its exact text, restoring source anchors made it saveable, and native Save persisted the draft without changing media. The test caption was then undone before the audio cut/export. Receipts and inspected screenshot: `evidence/caption-conflict-native*.json` and `evidence/caption-conflict-native.png`. This bounded native check is separate from the synthetic VM cases above.
