#!/usr/bin/env python3
"""Record actual local FFmpeg format tests without touching a running editor."""

import argparse
import datetime as dt
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def source_hashes():
    paths = ["magic_transcript_editor/media.py", "magic_transcript_editor/domain.py",
             "tests/test_media_formats.py", "scripts/verify_media_formats.py"]
    return {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in paths}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--retain-fixtures", type=Path)
    arguments = parser.parse_args()
    before_sources = source_hashes()
    spec = importlib.util.spec_from_file_location("test_media_formats", ROOT / "tests/test_media_formats.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.RETAIN_FIXTURES = arguments.retain_fixtures
    started = dt.datetime.now(dt.timezone.utc).isoformat()
    output = io.StringIO()
    result = unittest.TextTestRunner(stream=output, verbosity=2).run(unittest.defaultTestLoader.loadTestsFromModule(module))
    after_sources = source_hashes()
    stable_sources = before_sources == after_sources
    report = {
        "started_at": started, "finished_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "scope": "Generated local FFmpeg signals, actual probe/extract/cut/export/decode. No model, browser, running project or customer media.",
        "ffmpeg": subprocess.check_output(["ffmpeg", "-version"], text=True).splitlines()[0],
        "tested_source_sha256": before_sources, "source_unchanged_during_run": stable_sources,
        "tests_run": result.testsRun, "passed": result.wasSuccessful() and stable_sources,
        "failures": [{"test": str(test), "traceback": trace} for test, trace in result.failures],
        "errors": [{"test": str(test), "traceback": trace} for test, trace in result.errors],
        "measurements": module.RECEIPTS, "test_log": output.getvalue(),
        "cleanup": "TemporaryDirectory fixtures and outputs removed after all child processes exited. Explicit retained generated reproducers are listed in measurements.",
    }
    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(json.dumps(report, indent=2) + "\n")
    print(output.getvalue(), end="")
    print(json.dumps({"receipt": str(arguments.output), "passed": report["passed"],
                      "tests_run": result.testsRun, "measurements": len(module.RECEIPTS)}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
