from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _time(name: str, value: str) -> time:
    try:
        if re.fullmatch(r"\d{1,2}:\d{2}", value):
            hour, minute = value.split(":")
            return time(int(hour), int(minute))
    except ValueError:
        pass
    raise ValueError(f"{name} should be a time like 05:30, not {value!r}")


def _number(name: str, value: str, low: int, high: int) -> int:
    if re.fullmatch(r"[0-9]{1,9}", value) and low <= int(value) <= high:
        return int(value)
    raise ValueError(f"{name} should be a whole number from {low} to {high}, not {value!r}")


@dataclass
class Settings:
    incoming: Path
    assets: Path
    data: Path
    sonarr_url: str = ""
    sonarr_key: str = ""
    radarr_url: str = ""
    radarr_key: str = ""
    report_only: bool = True
    poll_seconds: int = 60
    settle_seconds: int = 60
    sync_time: time = time(5, 30)
    quiet_start: time = time(6, 25)
    quiet_end: time = time(7, 30)
    keep_days: int = 30
    quality: int = 85
    port: int = 8080
    timezone: str = "Europe/London"
    apprise_url: str = ""  # reminders are off when empty
    apprise_tag: str = ""
    notify_time: time = time(9, 0)
    page_url: str = ""
    build: str = ""  # set when GitHub builds the image

    @classmethod
    def from_env(cls, env=os.environ) -> "Settings":
        def get(name, default=""):
            """A setting left blank counts as not set."""
            return env.get(name, "").strip() or default

        def number(name, default, low, high):
            return _number(name, get(name, str(default)), low, high)

        def clock(name, default):
            return _time(name, get(name, default))

        missing = [n for n in ("SONARR_API_KEY", "RADARR_API_KEY") if not get(n)]
        if missing:
            raise ValueError("missing settings: " + ", ".join(missing))
        # Anything except an explicit "false" keeps the safe mode on.
        report_only = get("REPORT_ONLY", "true").lower() != "false"
        apprise_url = get("APPRISE_URL")
        if apprise_url and not apprise_url.startswith(("http://", "https://")):
            raise ValueError("APPRISE_URL should look like http://apprise:8000/notify/KEY")
        timezone = get("TZ", "Europe/London")
        try:
            ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise ValueError(f"TZ should be a time zone like Europe/London, not {timezone!r}") from None
        return cls(
            incoming=Path(get("INCOMING_DIR", "/incoming")),
            assets=Path(get("ASSETS_DIR", "/assets")),
            data=Path(get("DATA_DIR", "/data")),
            sonarr_url=get("SONARR_URL", "http://sonarr:8989").rstrip("/"),
            sonarr_key=get("SONARR_API_KEY"),
            radarr_url=get("RADARR_URL", "http://radarr:7878").rstrip("/"),
            radarr_key=get("RADARR_API_KEY"),
            report_only=report_only,
            poll_seconds=number("POLL_SECONDS", 60, 1, 86400),
            settle_seconds=number("SETTLE_SECONDS", 60, 0, 86400),
            sync_time=clock("SYNC_TIME", "05:30"),
            quiet_start=clock("QUIET_START", "06:25"),
            quiet_end=clock("QUIET_END", "07:30"),
            keep_days=number("KEEP_DAYS", 30, 1, 36500),
            quality=number("WEBP_QUALITY", 85, 1, 100),
            port=number("PORT", 8080, 1, 65535),
            timezone=timezone,
            apprise_url=apprise_url,
            apprise_tag=get("APPRISE_TAG"),
            notify_time=clock("NOTIFY_TIME", "09:00"),
            page_url=get("PAGE_URL"),
            build=get("BUILD_NUMBER"),
        )

    def now(self) -> datetime:
        return datetime.now(ZoneInfo(self.timezone))

    def is_quiet(self, at: datetime | None = None) -> bool:
        """True while Kometa is expected to be reading the assets folder."""
        t = (at or self.now()).time().replace(tzinfo=None)
        if self.quiet_start <= self.quiet_end:
            return self.quiet_start <= t < self.quiet_end
        return t >= self.quiet_start or t < self.quiet_end
