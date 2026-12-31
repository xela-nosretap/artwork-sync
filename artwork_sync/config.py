from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo


def _time(value: str) -> time:
    if not re.fullmatch(r"\d{1,2}:\d{2}", value):
        raise ValueError(f"expected a time like 05:30, got {value!r}")
    hour, minute = value.split(":")
    return time(int(hour), int(minute))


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
        missing = [
            n for n in ("SONARR_API_KEY", "RADARR_API_KEY") if not env.get(n)
        ]
        if missing:
            raise ValueError("missing settings: " + ", ".join(missing))
        # Anything except an explicit "false" keeps the safe mode on.
        report_only = env.get("REPORT_ONLY", "true").strip().lower() != "false"
        apprise_url = env.get("APPRISE_URL", "").strip()
        if apprise_url and not apprise_url.startswith(("http://", "https://")):
            raise ValueError("APPRISE_URL should look like http://apprise:8000/notify/KEY")
        return cls(
            incoming=Path(env.get("INCOMING_DIR", "/incoming")),
            assets=Path(env.get("ASSETS_DIR", "/assets")),
            data=Path(env.get("DATA_DIR", "/data")),
            sonarr_url=env.get("SONARR_URL", "http://sonarr:8989").rstrip("/"),
            sonarr_key=env["SONARR_API_KEY"],
            radarr_url=env.get("RADARR_URL", "http://radarr:7878").rstrip("/"),
            radarr_key=env["RADARR_API_KEY"],
            report_only=report_only,
            poll_seconds=int(env.get("POLL_SECONDS", "60")),
            settle_seconds=int(env.get("SETTLE_SECONDS", "60")),
            sync_time=_time(env.get("SYNC_TIME", "05:30")),
            quiet_start=_time(env.get("QUIET_START", "06:25")),
            quiet_end=_time(env.get("QUIET_END", "07:30")),
            keep_days=int(env.get("KEEP_DAYS", "30")),
            quality=int(env.get("WEBP_QUALITY", "85")),
            port=int(env.get("PORT", "8080")),
            timezone=env.get("TZ") or "Europe/London",
            apprise_url=apprise_url,
            apprise_tag=env.get("APPRISE_TAG", "").strip(),
            notify_time=_time(env.get("NOTIFY_TIME") or "09:00"),
            page_url=env.get("PAGE_URL", "").strip(),
            build=env.get("BUILD_NUMBER", ""),
        )

    def now(self) -> datetime:
        return datetime.now(ZoneInfo(self.timezone))

    def is_quiet(self, at: datetime | None = None) -> bool:
        """True while Kometa is expected to be reading the assets folder."""
        t = (at or self.now()).time().replace(tzinfo=None)
        if self.quiet_start <= self.quiet_end:
            return self.quiet_start <= t < self.quiet_end
        return t >= self.quiet_start or t < self.quiet_end
