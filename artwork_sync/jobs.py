"""Runs button clicks one at a time in the background, so the page never waits."""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass

from .service import Refused

KEEP = 50


@dataclass
class Job:
    id: int
    label: str
    work: object
    items: frozenset  # rows this job will change, so the page can lock them
    record: int | None = None
    state: str = "waiting"
    message: str = ""


class Jobs:
    def __init__(self, service=None):
        self.service = service
        self._jobs = {}
        self._next = 1
        self._stopping = False
        self._changed = threading.Condition()
        self._thread = threading.Thread(target=self._run, name="jobs", daemon=True)
        if service:
            for row in service.store.all("select * from queue order by id"):
                self.submit(*json.loads(row["payload"]), record=row["id"])
        self._thread.start()

    def submit(self, action, args, record=None):
        """Only persist replayable actions. Notification delivery is not replayable."""
        service = self.service
        if action == "rename":
            items = [("rename", i) for i in args]
            label = "Renaming folders"

            def work():
                count, messages = service.approve(args)
                return " ".join([f"Renamed {count} folder(s)."] + messages[:3])
        elif action in ("restore", "retry"):
            from .maintenance import recover
            items = [(action, args[0])]
            label = "Restoring artwork" if action == "restore" else "Retrying import"

            def work():
                return recover(service, action, args[0])
        elif action == "restore-all":
            from .maintenance import recover_all
            items, label = [("restore", key) for key in args], "Restoring all artwork for a title"

            def work():
                return recover_all(service, args)
        elif action == "sync":
            items, label = [], "Checking folder names"

            def work():
                service.sync()
                return "Folder names checked."
        else:
            items = [("review", args[0])]
            label = "Filing artwork" if action == "file" else "Discarding artwork"

            def work():
                if action == "file":
                    service.file_review(*args)
                    return "Artwork filed."
                service.dismiss_review(*args)
                return "Artwork discarded."
        return self.add(label, work, items, record, json.dumps([action, args]))

    def add(self, label, work, items=(), record=None, payload=None):
        """Queue some work and return at once. Work already queued isn't repeated."""
        items = frozenset(items)
        with self._changed:
            for job in self._jobs.values():
                if job.state != "done" and (job.label, job.items) == (label, items):
                    return job
            if payload and not record:
                record = self.service.store.run("insert into queue(payload) values (?)", payload)
            job = Job(self._next, label, work, items, record)
            self._jobs[job.id] = job
            self._next += 1
            for old in [j.id for j in self._jobs.values() if j.state == "done"][:-KEEP]:
                del self._jobs[old]
            self._changed.notify_all()
            return job

    def get(self, job_id):
        with self._changed:
            return self._jobs.get(job_id)

    def unfinished(self):
        with self._changed:
            return [j for j in self._jobs.values() if j.state != "done"]

    def locked_items(self):
        return frozenset().union(*(j.items for j in self.unfinished()))

    def stop(self, timeout):
        """Finish the current job, leave durable jobs for the next startup."""
        with self._changed:
            self._stopping = True
            self._changed.notify_all()
        self._thread.join(timeout)

    def _run(self):
        while True:
            with self._changed:
                while not self._stopping and not (job := next(
                        (j for j in self._jobs.values() if j.state == "waiting"), None)):
                    self._changed.wait()
                if self._stopping:
                    return
                if job.record and job.items and self.service.s.is_quiet() and not self.service.s.report_only:
                    self._changed.wait(15)
                    continue
                job.state = "running"
            try:
                message = job.work()
            except (Refused, ValueError) as error:
                if job.record and isinstance(error, Refused) and self.service.s.is_quiet() and not self.service.s.report_only:
                    with self._changed:
                        job.state = "waiting"
                    continue
                message = str(error)
            except Exception as error:
                logging.exception("%s failed", job.label)
                message = f"Something went wrong: {error}"
            if job.record:
                try:
                    self.service.store.run("delete from queue where id=?", job.record)
                    self.service.log(f"{job.label}: {message}")
                except Exception:
                    logging.exception("Could not finalise job %s", job.record)
            with self._changed:
                job.message, job.state = message, "done"
