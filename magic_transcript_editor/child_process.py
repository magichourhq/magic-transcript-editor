"""Exec a task-owned command with a Linux parent-death signal.

This separate, single-threaded launcher avoids preexec_fn in the threaded
server. It does not import the application or touch user project data.
"""

import ctypes
import os
import signal
import sys


def main():
    if len(sys.argv) < 3:
        raise SystemExit("Internal child launcher requires its parent PID and command")
    parent_pid = int(sys.argv[1])
    if sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None, use_errno=True)
        # PR_SET_PDEATHSIG. Stop immediately if the owning server/thread dies.
        if libc.prctl(1, int(signal.SIGKILL), 0, 0, 0) != 0:
            errno = ctypes.get_errno()
            raise OSError(errno, os.strerror(errno))
        # Close the race where the parent died before prctl was installed.
        if os.getppid() != parent_pid:
            raise SystemExit(125)
    os.execvp(sys.argv[2], sys.argv[2:])


if __name__ == "__main__":
    main()
