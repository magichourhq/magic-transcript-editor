"""Single heavy-job queue with persistent, honest interruption receipts."""

from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path
import threading
import time
import uuid

from .domain import ProjectError, atomic_json, utcnow
from .media import Cancelled


class JobManager:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="magic-transcript-worker")
        self.jobs, self.events = {}, {}
        for path in self.root.glob("*.json"):
            try:
                job = json.loads(path.read_text(encoding="utf-8"))
                if job["status"] in ("queued", "running"):
                    job.update(status="interrupted", message="The previous process stopped. Saved project edits and completed transcription chunks are preserved. Resume from the project.",
                               interrupted_detected_at=utcnow())
                    atomic_json(path, job)
                self.jobs[job["id"]] = job
            except (OSError, ValueError, KeyError):
                continue

    def _save(self, job):
        atomic_json(self.root / (job["id"] + ".json"), job)

    def get(self, job_id):
        with self.lock:
            if job_id not in self.jobs:
                raise ProjectError("Job not found")
            return copy.deepcopy(self.jobs[job_id])

    def active(self, project_id):
        with self.lock:
            return [copy.deepcopy(j) for j in self.jobs.values() if j["project_id"] == project_id and j["status"] in ("queued", "running")]

    def latest(self, project_id, kind):
        with self.lock:
            matches = [job for job in self.jobs.values() if job["project_id"] == project_id and job["kind"] == kind]
            return copy.deepcopy(max(matches, key=lambda job: job["created_at"])) if matches else None

    def submit(self, kind, project_id, function, revision=None):
        with self.lock:
            existing = next((j for j in self.jobs.values() if j["project_id"] == project_id and j["kind"] == kind and j["status"] in ("queued", "running")), None)
            if existing:
                return existing["id"]
            job_id = uuid.uuid4().hex
            event = threading.Event()
            job = {"id": job_id, "kind": kind, "project_id": project_id, "revision": revision, "status": "queued", "progress": 0,
                   "message": "Queued locally", "created_at": utcnow(), "result": None, "error": None}
            self.jobs[job_id], self.events[job_id] = job, event
            self._save(job)

        def execute():
            last_save = [0.0]

            def update(progress, message=None):
                with self.lock:
                    job["progress"] = max(0, min(1, float(progress)))
                    changed_message = bool(message and message != job["message"])
                    if message:
                        job["message"] = message
                    if changed_message or time.monotonic() - last_save[0] > 1:
                        self._save(job)
                        last_save[0] = time.monotonic()

            try:
                if event.is_set():
                    raise Cancelled("Cancelled before starting")
                with self.lock:
                    job.update(status="running", started_at=utcnow(), message="Running locally")
                    self._save(job)
                result = function(update, event)
                with self.lock:
                    job.update(status="complete", progress=1, message="Complete", result=result, finished_at=utcnow())
            except Cancelled as error:
                with self.lock:
                    job.update(status="cancelled", message=str(error), finished_at=utcnow())
            except Exception as error:
                with self.lock:
                    job.update(status="failed", message="The operation stopped safely. Your source and saved edits are preserved.",
                               error=str(error), finished_at=utcnow())
            finally:
                with self.lock:
                    self._save(job)
                    self.events.pop(job_id, None)

        self.executor.submit(execute)
        return job_id

    def cancel(self, job_id):
        with self.lock:
            job = self.get(job_id)
            if job_id in self.events:
                self.events[job_id].set()
            return job

    def stop(self):
        with self.lock:
            for event in self.events.values():
                event.set()
        self.executor.shutdown(wait=True, cancel_futures=False)
