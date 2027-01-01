from __future__ import annotations

import logging
import signal
import sys
import threading

from .config import Settings
from .jobs import Jobs
from .maintenance import schedule
from .notify import Reminder
from .service import KINDS, Service
from .web import make_server


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = Settings.from_env()
    except ValueError as error:
        sys.exit(f"Settings problem: {error}")
    # A missing assets folder means a bad mount; creating it would hide that.
    for kind in KINDS:
        if not (settings.assets / kind).is_dir():
            sys.exit(f"Assets folder not found: {settings.assets / kind}")
        (settings.incoming / kind).mkdir(parents=True, exist_ok=True)

    service = Service(settings)
    service.reconcile()
    jobs = Jobs(service)
    reminder = Reminder(service)
    server = make_server(service, settings.port, jobs=jobs)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    service.log("Started in report-only mode" if settings.report_only else "Started")
    service.sync()
    now = settings.now()
    synced = now.date() if now.time() >= settings.sync_time else None
    try:
        service.process_incoming(startup=True)
    except Exception:
        logging.exception("Could not scan incoming, trying again shortly")
    while not stop.wait(settings.poll_seconds):
        try:
            now = settings.now()
            if now.time() >= settings.sync_time and synced != now.date():
                synced = now.date()
                service.sync()
            service.process_incoming()
        except Exception:
            logging.exception("Unexpected problem, trying again shortly")
        try:
            if not settings.is_quiet():
                schedule(service)
            reminder.check()
        except Exception:
            logging.exception("Could not check for reminders, trying again shortly")
    server.shutdown()
    jobs.stop(timeout=8)  # Docker allows 10 seconds before killing the app


if __name__ == "__main__":
    main()
