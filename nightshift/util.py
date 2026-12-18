"""Small parsing and formatting helpers."""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta

from .store import NightshiftError

_DURATION = re.compile(r"^(\d+)\s*([mhd])$", re.IGNORECASE)
_CLOCK = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_duration(text: str) -> int:
    m = _DURATION.match(text.strip())
    if not m:
        raise NightshiftError(f"invalid duration {text!r}; use e.g. 30m, 6h, 1d")
    seconds = int(m.group(1)) * {"m": 60, "h": 3600, "d": 86400}[m.group(2).lower()]
    if seconds < 60:
        raise NightshiftError("duration must be at least 1m")
    return seconds


def parse_clock(text: str) -> tuple[int, int]:
    m = _CLOCK.match(text.strip())
    if not m:
        raise NightshiftError(f"invalid time {text!r}; use HH:MM (24h, local time)")
    return int(m.group(1)), int(m.group(2))


def next_occurrence(hour: int, minute: int, now: float) -> float:
    """The next local HH:MM strictly after `now`."""
    candidate = datetime.fromtimestamp(now).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate.timestamp() <= now:
        candidate += timedelta(days=1)
    return candidate.timestamp()


def fmt_time(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "-"


def fmt_dur(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"{m}m{s:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m"


def short(text: str, limit: int = 60) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
