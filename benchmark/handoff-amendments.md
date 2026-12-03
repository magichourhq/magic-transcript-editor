# External-editor capability amendment

Recorded after implementation began on 2026-12-02. The frozen source, target ranges, and **Shotcut 24.02.29** target remain unchanged.

The installed Ubuntu package is **24.02.29+ds-1build1**, while its actual startup banner reports **24.04.01**. Both exact identifiers are retained in native receipts. This distribution build predates Shotcut's native Subtitles panel and SRT import, introduced in **24.08.29**, according to the publisher's release announcement: https://www.shotcut.org/blog/new-release-240829/ . Therefore the earlier export-contract instruction to import SRT natively into this pinned version cannot be claimed as passed.

The handoff to this pinned target verifies the **editable MLT timeline** and **edited MP4** in the actual native editor. SRT remains a separate UTF-8 editable sidecar, tested for edited-time correctness, Unicode, deleted-word exclusion, valid syntax, and application caption preview. A separate subtitle rendering test can verify the sidecar against media without representing it as native Shotcut 24.02.29 import.

Native captures and structural MLT tests are separate receipts. An XML parser pass does not establish native editor opening. A headless native playback capture can establish visible frames, timeline clips, advancing time, and audio meters where shown; it does not establish that a human heard the audio device. The decoded-media sync checks and actual source listening must be reported separately.

Preflight evidence is in `evidence/shotcut/preflight-visual-review.json`. It verifies native compatibility of the frozen interval plan: source resolution, visible video, advancing playhead, stereo meters, five-minute length, four distinct clips, and first/second clip Properties durations of 10 and 110 seconds. This was built before actual transcription and does not replace opening the editor's final exported MLT.

For headless Linux capture, the Qt Quick software backend produced blank custom player/timeline surfaces. The working native capture uses Mesa software OpenGL (`LIBGL_ALWAYS_SOFTWARE=1`, `QSG_RHI_BACKEND=opengl`) in its isolated Xvfb display. The failed attempt remains identified separately. All sessions started by the verification script are stopped before its temporary configuration/cache is removed.
