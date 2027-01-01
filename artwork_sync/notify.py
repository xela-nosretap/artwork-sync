"""Sends a daily reminder through Apprise when artwork is waiting for a decision."""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request

from .maintenance import health_report, inventory_files

TIMEOUT = 120  # Apprise can be slow to wake up
RETRY_SECONDS = 900
TITLES_SHOWN = 10


class Unsure(Exception):
    """Apprise didn't answer in time, so the message may have been sent."""


def send(url, title, body, tag=""):
    payload = {"title": title, "body": body, "type": "info"}
    if tag:
        payload["tag"] = tag
    request = urllib.request.Request(
        url, json.dumps(payload).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            if response.status != 200:  # 204 means nothing is saved under that key
                raise RuntimeError(f"Apprise answered {response.status}")
    except urllib.error.HTTPError as error:
        error.close()
        if error.code == 504:
            raise Unsure from None
        # The address can hold a private key, so it stays out of messages.
        raise RuntimeError(f"Apprise answered {error.code}") from None
    except TimeoutError:
        raise Unsure from None


def send_test(settings, send=send):
    """Send a test message now and return what happened, for the page."""
    body = "Notifications from Artwork sync are working."
    if settings.page_url:
        body += f"\n\n{settings.page_url}"
    try:
        send(settings.apprise_url, "Artwork sync: test", body, settings.apprise_tag)
    except Unsure:
        return "Apprise took too long to answer. The test may still arrive."
    except Exception as error:
        return f"Could not send the test: {getattr(error, 'reason', error)}"
    return "Test sent. Apprise says it was delivered."


class Reminder:
    def __init__(self, service, send=send):
        self.service, self.s, self._send = service, service.s, send
        self._retry_at = 0
        self._warned = ""

    def message(self):
        """Return (title, body), or None when nothing is waiting."""
        store = self.service.store
        reviews = store.all("select * from reviews order by title, year")
        failures = [path.name for path, *_ in inventory_files(self.service, "retry")]
        if not reviews and not failures:
            return None
        one = len(reviews) == 1
        lines = [f"- {self.service._label_row(r)}: {r['reason']}" for r in reviews[:TITLES_SHOWN]]
        if len(reviews) > TITLES_SHOWN:
            lines.append(f"- and {len(reviews) - TITLES_SHOWN} more")
        if failures:
            lines += ["", f"Failed imports ({len(failures)}):", *failures[:TITLES_SHOWN]]
        renames = store.one("select count(*) n from renames where status='pending'")["n"]
        if renames:
            lines += ["", f"Folder renames waiting for approval: {renames}"]
        health = health_report(store)
        if health:
            lines += ["", f"Health: {health['count']} findings across {health['images']} images"]
        if self.s.page_url:
            lines += ["", self.s.page_url]
        if not reviews:
            return "Artwork sync: failed imports", "\n".join(lines).strip()
        return (f"Artwork sync: {len(reviews)} {'item needs' if one else 'items need'} a folder name",
                "\n".join(lines))

    def check(self):
        """Send at most one reminder a day, at or after the chosen time."""
        now = self.s.now()
        today = str(now.date())
        if not self.s.apprise_url or now.time() < self.s.notify_time or time.monotonic() < self._retry_at:
            return
        if self.service.store.state("reminded") == today:
            return
        message = self.message()
        if message:
            try:
                self._send(self.s.apprise_url, *message, self.s.apprise_tag)
                self.service.log("Sent a reminder about artwork to review")
            except Unsure:
                # Sending again could deliver it twice.
                self.service.log("Apprise took too long to answer, so today's reminder may not have arrived",
                                 "warning")
            except Exception as error:
                self._retry_at = time.monotonic() + RETRY_SECONDS
                if self._warned != today:
                    self._warned = today
                    reason = getattr(error, "reason", error)
                    self.service.log(f"Could not send the reminder, will keep trying: {reason}", "warning")
                logging.getLogger("artwork").debug("Reminder failed", exc_info=True)
                return
        self.service.store.set_state("reminded", today)
