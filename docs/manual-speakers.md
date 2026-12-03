# Manual speaker labels

Local recognition does not perform speaker diarization. New projects label its default `s1` words **Unassigned**, and provide `s2` and `s3` as **Speaker 1** and **Speaker 2**. Naming these slots leaves every unreviewed word unassigned. Select words after reviewing the source, then choose the named speaker from the Speaker menu. Returning words to **Unassigned** uses the same explicit assignment action.

The Name speakers dialog keeps the **Unassigned speech** field read-only when its existing `s1` label is **Unassigned**. The explanation beside it says that words remain there until explicitly assigned. Other saved labels remain editable, including existing projects whose `s1` already names a person. No saved map, source word or timestamp is migrated.

**Add speaker** adds a focused, labeled name field to the dialog. It uses the first available ID from `s1` through `s99`, and saves through the existing `rename_speaker` action. Canceling the dialog creates no speaker. Names are checked before any save begins. Each saved name and assignment remains an independent undoable edit, and survives save/reopen.

`tests/test_manual_speakers.py` verifies new defaults, naming without assignment, explicit assignments, adding names, history, persistence and unchanged legacy maps on synthetic words. Its isolated JavaScript VM runs the real dialog handler to check the read-only unassigned field, accessible Add speaker control, dynamic names, legacy editability, cancel behavior and the 99-slot limit. These checks do not establish that any real interview speaker has been correctly identified. Native browser review and manual boundary validation are separate workflow checks.
