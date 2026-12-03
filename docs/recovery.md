# Interruption and recovery

Saved edits use an atomic JSON replacement, directory fsync and a separate last-valid recovery copy. Undo/redo snapshots survive reopening. The native portable project includes its source media and checksum.

Transcription saves verified chunks before moving to the next. Resume requires matching source, runtime and model hashes. Incomplete or unchecked recognition output is rerun rather than promoted into a completed chunk. The current chunk may need repeating; completed chunks are reused.

The single heavy-worker queue persists jobs. A queued or running receipt found after restart is marked interrupted, not complete. The original job's start time is kept. Resume is an explicit project operation; there is no scheduler or hidden background retry.

Normal cancellation terminates only the process group launched for that task. On Linux each local FFmpeg/recognizer child starts through a separate single-threaded Python launcher that sets PR_SET_PDEATHSIG to SIGKILL. If its owning server/thread dies, the kernel stops the child. A parent-PID check closes the launch-time race. This avoids unsafe preexec callbacks in the multithreaded server. Reference: https://man7.org/linux/man-pages/man2/PR_SET_PDEATHSIG.2const.html .

This mechanism is Linux-specific. Other platforms have not been verified. Native SIGKILL/restart, chunk-resume and offline install receipts are required before claiming the complete recovery workflow passed. Unit tests with synthetic processes are a separate category from actual recognition recovery.
