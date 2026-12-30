"""Runs button clicks one at a time in the background, so the page never waits."""
from __future__ import annotations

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
    state: str = "waiting"
    message: str = ""


class Jobs:
    def __init__(self):
        self._jobs = {}
        self._next = 1
        self._stopping = False
        self._changed = threading.Condition()
        self._thread = threading.Thread(target=self._run, name="jobs", daemon=True)
        self._thread.start()

    def add(self, label, work, items=()):
        """Queue some work and return at once. Work already queued isn't repeated."""
        items = frozenset(items)
        with self._changed:
            for job in self._jobs.values():
                if job.state != "done" and (job.label, job.items) == (label, items):
                    return job
            job = Job(self._next, label, work, items)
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
        """Finish the current job, drop the rest."""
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
                job.state = "running"
            try:
                message = job.work()
            except (Refused, ValueError) as error:
                message = str(error)
            except Exception as error:
                logging.exception("%s failed", job.label)
                message = f"Something went wrong: {error}"
            with self._changed:
                job.message, job.state = message, "done"
