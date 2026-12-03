#!/usr/bin/env python3
"""Stream the frozen public fixture into the running local editor API.

This is an API integration receipt. It is deliberately not presented as a
browser file-picker pass. Reuses the previously imported benchmark if present.
"""
import argparse
import http.client
import json
from pathlib import Path
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--start-transcription", action="store_true")
    parser.add_argument("--receipt-file", type=Path, help="Use a separate receipt to import an independent benchmark run.")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    receipt_path = args.receipt_file.resolve() if args.receipt_file else root / "evidence/fixture-import.json"
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    connection = http.client.HTTPConnection("127.0.0.1", args.port, timeout=90)
    connection.request("GET", "/api/bootstrap")
    bootstrap = json.loads(connection.getresponse().read())
    previous = json.loads(receipt_path.read_text()) if receipt_path.exists() else {}
    project_id = previous.get("project_id")
    existing = next((p for p in bootstrap["projects"] if p["id"] == project_id), None)
    if existing is None:
        path = root / "benchmark/fixture-30m.mp4"
        started = time.monotonic()
        connection.putrequest("POST", "/api/projects/import?filename=fixture-30m.mp4")
        connection.putheader("X-MTE-Token", bootstrap["token"])
        connection.putheader("Content-Type", "video/mp4")
        connection.putheader("Content-Length", str(path.stat().st_size))
        connection.endheaders()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                connection.send(chunk)
        response = connection.getresponse()
        data = json.loads(response.read())
        if response.status != 201:
            raise SystemExit(data)
        project = data["project"]
        previous = {"method": "actual local HTTP streaming import, browser file transport separately tested",
                    "project_id": project["id"], "duration": project["media"]["duration"],
                    "source_sha256": project["media"]["sha256"], "elapsed_seconds": time.monotonic() - started}
        receipt_path.write_text(json.dumps(previous, indent=2) + "\n")
        project_id = project["id"]
        source_notes = root / "benchmark/source-license-notes.md"
        attribution = root / "data/projects" / project_id / "ATTRIBUTION.txt"
        if source_notes.exists() and attribution.parent.exists():
            attribution.write_text(source_notes.read_text())
    if args.start_transcription:
        connection.request("POST", f"/api/projects/{project_id}/transcribe", "{}",
                           {"Content-Type": "application/json", "X-MTE-Token": bootstrap["token"]})
        response = connection.getresponse()
        job = json.loads(response.read())
        if response.status != 202:
            raise SystemExit(job)
        previous["transcription_job_id"] = job["job_id"]
        receipt_path.write_text(json.dumps(previous, indent=2) + "\n")
    print(json.dumps(previous, indent=2))


if __name__ == "__main__":
    main()
