# Moving a Shotcut handoff

An exported MLT links the original, uncut local source. The MP4 is a separate
rendered cut. Keep the source available while editing the MLT in Shotcut.

To move an edit to another local installation, save its `.mhte` native project
first. That archive includes the original media, transcript, separate text and
media edits, captions and undo history. The application verifies the enclosed
project and source checksums when opening it.

1. Copy the `.mhte` archive to the destination device.
2. Open Magic Transcript Editor and choose **Open project → Open a .mhte file**.
   This creates a new local project with its own original-source copy.
3. Choose **Export** in the reopened project. Use its newly exported MLT and
   caption sidecar. The MLT now links the source at the destination's actual
   local path.
4. Open that MLT in Shotcut and check the picture, clip count and duration before
   continuing the edit. Keep the reopened Magic Transcript Editor project data
   while Shotcut depends on its source.

Re-exporting after native reopen is the supported repair when an old MLT's
absolute source path no longer exists. Merely copying an MLT or the rendered
MP4 does not relocate its original-source reference. Native archive reopen and
export have retained technical receipts; final native Shotcut opening is
reported against the exact MLT and source that were actually tested.

The tested Shotcut version does not provide the requested native SRT import.
The UTF-8 SRT is an independently editable sidecar; see the recorded handoff
amendment. Caption text edits do not change the spoken audio.
