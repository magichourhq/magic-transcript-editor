"""Real, low-CPU process lifecycle tests. No model or app server is started.

The crash/cancel checks run in their own Linux subreaper so every test-owned
descendant can be reaped, including a child whose direct parent was killed.
"""

from contextlib import suppress
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from magic_transcript_editor.media import Cancelled, run_command


SLEEPER = r'''
import json, os, pathlib, sys, time
root, label = pathlib.Path(sys.argv[1]), sys.argv[2]
identity = {"pid": os.getpid(), "ppid": os.getppid(), "pgid": os.getpgrp(), "sid": os.getsid(0)}
(root / (label + ".json")).write_text(json.dumps(identity))
print(label + " ready", flush=True)
counter = 0
while True:
    counter += 1
    pending = root / (label + ".heartbeat.tmp")
    pending.write_text(str(counter))
    os.replace(pending, root / (label + ".heartbeat"))
    time.sleep(.05)
'''

PARENT = r'''
import json, os, pathlib, sys
sys.path.insert(0, sys.argv[1])
from magic_transcript_editor.media import run_command
root = pathlib.Path(sys.argv[2])
(root / "owner.json").write_text(json.dumps({"pid": os.getpid()}))
run_command([sys.executable, "-c", sys.argv[3], str(root), "command"], root / "command.log", timeout=20)
'''

GROUP_COMMAND = r'''
import json, os, pathlib, subprocess, sys, time
root = pathlib.Path(sys.argv[1])
subprocess.Popen([sys.executable, "-c", sys.argv[2], str(root), "grandchild"])
(root / "command.json").write_text(json.dumps({"pid": os.getpid(), "ppid": os.getppid(), "pgid": os.getpgrp(), "sid": os.getsid(0)}))
print("group command ready", flush=True)
while True:
    time.sleep(.05)
'''


def process_identity(pid):
    """Read state plus Linux start ticks to reject a reused PID."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return None
    fields = stat.rsplit(")", 1)[1].split()
    return {"pid": int(pid), "state": fields[0], "ppid": int(fields[1]),
            "pgid": int(fields[2]), "sid": int(fields[3]), "start_ticks": int(fields[19])}


def wait_file(path, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            value = json.loads(path.read_text())
            if isinstance(value, dict):
                return value
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        time.sleep(.02)
    raise RuntimeError(f"Owned test process did not write {path.name}")


def wait_for_stop(identity, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = process_identity(identity["pid"])
        if current is None:
            return {"ceased_execution": True, "observed_state": "absent", "reaped": True}
        if current["start_ticks"] != identity["start_ticks"]:
            return {"ceased_execution": True, "observed_state": "pid_reused", "reaped": False}
        if current["state"] == "Z":
            # A zombie cannot execute. Report it explicitly, then reap it rather
            # than counting an unreaped zombie as complete process cleanup.
            try:
                reaped, status = os.waitpid(identity["pid"], os.WNOHANG)
            except ChildProcessError:
                reaped, status = 0, None
            if reaped:
                return {"ceased_execution": True, "observed_state": "zombie", "reaped": True,
                        "wait_status": status}
        time.sleep(.02)
    current = process_identity(identity["pid"])
    return {"ceased_execution": bool(current and current["state"] == "Z"),
            "observed_state": current["state"] if current else "absent", "reaped": current is None}


def supervised_scenario(scenario, root):
    """Own every spawned PID and signal only identities created in this call."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "Could not become test-only subreaper")
    receipt = {"scenario": scenario, "scope": "real sleeping processes; no model inference",
               "started_at": datetime.now(timezone.utc).isoformat(),
               "supervisor_pid": os.getpid(), "signals": [], "owned": {}, "checks": {}, "errors": []}
    receipt["source_sha256"] = {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
                                for path in (ROOT / "magic_transcript_editor" / "media.py",
                                             ROOT / "magic_transcript_editor" / "child_process.py",
                                             Path(__file__).resolve())}
    known = {}
    popens = []
    outcome = {}

    def register_popen(label, process):
        # Register the Popen identity before waiting for a marker. Even a
        # broken marker-writing command must be covered by failure cleanup.
        popens.append(process)
        identity = process_identity(process.pid)
        if identity:
            known[label] = identity
            receipt["owned"][label] = identity

    def remember(label):
        marker = wait_file(root / f"{label}.json")
        identity = process_identity(marker["pid"])
        if identity is None:
            raise RuntimeError(f"Owned {label} exited before its identity was recorded")
        known[label] = identity
        receipt["owned"][label] = identity
        return identity

    def send_owned(identity, sig, reason):
        current = process_identity(identity["pid"])
        if current and current["start_ticks"] == identity["start_ticks"] and current["state"] != "Z":
            os.kill(identity["pid"], sig)
            receipt["signals"].append({"kind": "pid", "pid": identity["pid"], "signal": int(sig), "reason": reason})

    sentinel = subprocess.Popen([sys.executable, "-c", SLEEPER, str(root), "sentinel"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    register_popen("sentinel", sentinel)
    try:
        sentinel_id = remember("sentinel")
        if scenario == "parent_sigkill":
            parent = subprocess.Popen([sys.executable, "-c", PARENT, str(ROOT), str(root), SLEEPER],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            register_popen("owner", parent)
            remember("owner")
            child = remember("command")
            # Observe real execution before the interruption.
            time.sleep(.15)
            before = int((root / "command.heartbeat").read_text())
            receipt["checks"]["command_executed_before_kill"] = before > 1
            receipt["checks"]["command_has_owned_session"] = child["pid"] == child["pgid"] == child["sid"]
            send_owned(known["owner"], signal.SIGKILL, "test_owner_interruption")
            parent.wait(timeout=5)
            receipt["checks"]["owner_returncode"] = parent.returncode
            outcome["command"] = wait_for_stop(child)
            heartbeat = (root / "command.heartbeat").read_text()
            time.sleep(.15)
            receipt["checks"]["command_heartbeat_stopped"] = heartbeat == (root / "command.heartbeat").read_text()
            receipt["checks"]["crash_command_log_saved"] = (root / "command.log").exists()
        elif scenario == "cancel_group":
            cancel = threading.Event()
            errors = []

            def cancel_after_started():
                try:
                    remember("command")
                    remember("grandchild")
                    cancel.set()
                except Exception as error:
                    errors.append(str(error))
                    cancel.set()

            thread = threading.Thread(target=cancel_after_started)
            original_killpg = os.killpg

            def record_killpg(pgid, sig):
                # Observe the real signal and reject any unowned target.
                if not any(identity["pid"] == pgid == identity["pgid"] for identity in known.values()):
                    raise RuntimeError("run_command tried to signal a process group not owned by this test")
                receipt["signals"].append({"kind": "process_group", "pgid": pgid,
                                            "signal": int(sig), "reason": "run_command_cancellation"})
                return original_killpg(pgid, sig)

            thread.start()
            try:
                with patch("magic_transcript_editor.media.os.killpg", side_effect=record_killpg):
                    run_command([sys.executable, "-c", GROUP_COMMAND, str(root), SLEEPER],
                                root / "command.log", cancel=cancel, timeout=10)
                receipt["checks"]["raised_cancelled"] = False
            except Cancelled:
                receipt["checks"]["raised_cancelled"] = True
            finally:
                thread.join(timeout=6)
            receipt["errors"].extend(errors)
            receipt["checks"]["cancellation_watcher_stopped"] = not thread.is_alive()
            for label in ("command", "grandchild"):
                if label in known:
                    outcome[label] = wait_for_stop(known[label])
            receipt["checks"]["group_shared_by_command_and_grandchild"] = known["command"]["pgid"] == known["grandchild"]["pgid"]
            receipt["checks"]["cancel_log_saved"] = "group command ready" in (root / "command.log").read_text()
        else:
            raise ValueError("Unknown process test scenario")
        current = process_identity(sentinel_id["pid"])
        receipt["checks"]["sentinel_survived_test_action"] = bool(current and current["start_ticks"] == sentinel_id["start_ticks"]
                                                                    and current["state"] not in ("Z", "X"))
        receipt["outcome_before_cleanup"] = outcome
    except Exception as error:
        receipt["errors"].append(f"{type(error).__name__}: {error}")
    finally:
        # Failure cleanup is bounded and identity checked. No broad PID, port,
        # name-based, or process-group cleanup occurs here.
        for label, identity in reversed(list(known.items())):
            send_owned(identity, signal.SIGKILL, "owned_test_cleanup")
        for process in popens:
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=5)
        receipt["cleanup"] = {label: wait_for_stop(identity) for label, identity in known.items()}
        receipt["all_owned_pids_reaped"] = all(item["reaped"] for item in receipt["cleanup"].values())
        receipt["finished_at"] = datetime.now(timezone.utc).isoformat()
    return receipt


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux parent-death signal and /proc required")
class ProcessRecoveryTests(unittest.TestCase):
    def run_supervised(self, scenario):
        with tempfile.TemporaryDirectory(prefix="mte-process-recovery-") as temporary:
            process = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--scenario", scenario, temporary],
                                     stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=25)
            self.assertEqual(process.returncode, 0, process.stderr)
            receipt = json.loads(process.stdout)
            temporary_path = temporary
        receipt["temporary_directory_removed"] = not Path(temporary_path).exists()
        evidence = os.environ.get("MTE_PROCESS_RECOVERY_EVIDENCE")
        if evidence:
            destination = Path(evidence)
            destination.mkdir(parents=True, exist_ok=True)
            (destination / f"process-recovery-{scenario}.json").write_text(json.dumps(receipt, indent=2) + "\n")
        self.assertEqual(receipt["errors"], [], json.dumps(receipt, indent=2))
        self.assertTrue(receipt["checks"]["sentinel_survived_test_action"], receipt)
        self.assertTrue(receipt["all_owned_pids_reaped"], receipt)
        self.assertTrue(receipt["temporary_directory_removed"], receipt)
        for result in receipt["outcome_before_cleanup"].values():
            self.assertTrue(result["ceased_execution"], receipt)
            self.assertTrue(result["reaped"], receipt)
        return receipt

    def test_sigkill_of_owner_stops_real_launched_command(self):
        receipt = self.run_supervised("parent_sigkill")
        self.assertEqual(receipt["checks"]["owner_returncode"], -signal.SIGKILL)
        self.assertTrue(receipt["checks"]["command_executed_before_kill"])
        self.assertTrue(receipt["checks"]["command_has_owned_session"])
        self.assertTrue(receipt["checks"]["command_heartbeat_stopped"])
        actions = [action for action in receipt["signals"] if action["reason"] != "owned_test_cleanup"]
        self.assertEqual(actions, [{"kind": "pid", "pid": receipt["owned"]["owner"]["pid"],
                                    "signal": signal.SIGKILL, "reason": "test_owner_interruption"}])

    def test_cancel_stops_only_the_owned_process_group(self):
        receipt = self.run_supervised("cancel_group")
        for key in ("raised_cancelled", "cancellation_watcher_stopped", "group_shared_by_command_and_grandchild", "cancel_log_saved"):
            self.assertTrue(receipt["checks"][key], key)
        actions = [action for action in receipt["signals"] if action["reason"] != "owned_test_cleanup"]
        self.assertTrue(actions)
        for action in actions:
            self.assertEqual(action["kind"], "process_group")
            self.assertEqual(action["pgid"], receipt["owned"]["command"]["pid"])
            self.assertIn(action["signal"], (signal.SIGTERM, signal.SIGKILL))

    def test_wrong_expected_parent_exits_before_command_marker(self):
        with tempfile.TemporaryDirectory(prefix="mte-parent-race-") as temporary:
            marker = Path(temporary) / "should-not-run.txt"
            command = [sys.executable, str(ROOT / "magic_transcript_editor" / "child_process.py"),
                       str(os.getpid() + 1000000), sys.executable, "-c",
                       "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('ran')", str(marker)]
            result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 125, result.stderr)
            self.assertFalse(marker.exists(), "The command ran before the expected-parent check")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--scenario":
        print(json.dumps(supervised_scenario(sys.argv[2], Path(sys.argv[3]))))
    else:
        unittest.main()
