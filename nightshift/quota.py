"""Plan-limit awareness: record Claude Code's usage numbers and decide whether a background run may start.

Claude Code hands its statusline command a JSON document that includes the 5-hour and weekly usage of
Pro/Max plans. `nightshift statusline` stores those numbers in ~/.nightshift/usage.json; the runner reads them.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .util import fmt_dur

USAGE_MAX_AGE_SECONDS = 15 * 60


def home_dir() -> Path:
    base = os.environ.get("NIGHTSHIFT_HOME")
    return Path(base) if base else Path.home() / ".nightshift"


def usage_file() -> Path:
    return home_dir() / "usage.json"


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass  # recording numbers must never break a session


def env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def limits() -> tuple[float, float]:
    """(5-hour %, weekly %) above which background runs are deferred."""
    return env_float("NIGHTSHIFT_5H_MAX", 60.0), env_float("NIGHTSHIFT_7D_MAX", 80.0)


def fmt_reset(epoch) -> str:
    if not isinstance(epoch, (int, float)):
        return ""
    secs = int(epoch - time.time())
    if secs <= 0:
        return " (reset)"
    h, m = divmod(secs // 60, 60)
    return f" (resets in {h}h{m:02d}m)" if h else f" (resets in {m}m)"


def quota_block(now: float | None = None) -> str | None:
    """Why the plan limits forbid a background run right now, or None. Unknown numbers never block.

    A usage window only grows until it resets, so even an old reading is a valid lower bound while its
    reset time is still in the future.
    """
    now = time.time() if now is None else now
    snap = read_json(usage_file(), None)
    if not isinstance(snap, dict):
        return None
    try:
        stale = now - float(snap.get("ts") or 0) > USAGE_MAX_AGE_SECONDS
    except (TypeError, ValueError):
        stale = True
    five, seven = limits()
    windows = (
        ("5-hour", "five_hour_pct", "five_hour_resets_at", five),
        ("weekly", "seven_day_pct", "seven_day_resets_at", seven),
    )
    for label, key, reset_key, limit in windows:
        pct, reset = snap.get(key), snap.get(reset_key)
        if not isinstance(pct, (int, float)):
            continue
        if isinstance(reset, (int, float)):
            if reset <= now:
                continue  # that window has already reset
        elif stale:
            continue  # no reset time and an old reading: cannot tell
        if pct >= limit:
            return f"{label} quota {pct:.0f}% used{fmt_reset(reset)}, above the {limit:.0f}% limit for background runs"
    return None


def quota_summary(now: float | None = None) -> str:
    now = time.time() if now is None else now
    snap = read_json(usage_file(), None)
    if not isinstance(snap, dict):
        return "unknown (wire up `nightshift statusline` so Claude Code records it)"
    parts = []
    for label, key, reset_key in (("5h", "five_hour_pct", "five_hour_resets_at"), ("7d", "seven_day_pct", "seven_day_resets_at")):
        pct, reset = snap.get(key), snap.get(reset_key)
        if not isinstance(pct, (int, float)):
            continue
        if isinstance(reset, (int, float)) and reset <= now:
            parts.append(f"{label} reset")
        else:
            parts.append(f"{label} {pct:.0f}%{fmt_reset(reset)}")
    if not parts:
        return "unknown"
    try:
        age = now - float(snap.get("ts") or 0)
    except (TypeError, ValueError):
        age = 0
    note = f" (reading is {fmt_dur(age)} old)" if age > USAGE_MAX_AGE_SECONDS else ""
    return " | ".join(parts) + note


def record_usage(data: dict) -> dict:
    ctx = data.get("context_window") or {}
    rate = data.get("rate_limits") or {}
    snap = {
        "ts": time.time(),
        "session_id": data.get("session_id"),
        "context_pct": ctx.get("used_percentage"),
        "five_hour_pct": (rate.get("five_hour") or {}).get("used_percentage"),
        "five_hour_resets_at": (rate.get("five_hour") or {}).get("resets_at"),
        "seven_day_pct": (rate.get("seven_day") or {}).get("used_percentage"),
        "seven_day_resets_at": (rate.get("seven_day") or {}).get("resets_at"),
    }
    write_json(usage_file(), snap)
    return snap


def render_statusline(snap: dict, model: str = "") -> str:
    """A short line; a trailing "!" marks a window above the background-run limit."""
    five, seven = limits()
    parts = [model] if model else []
    ctx = snap.get("context_pct")
    if isinstance(ctx, (int, float)):
        parts.append(f"ctx {ctx:.0f}%")
    for label, key, reset_key, limit in (("5h", "five_hour_pct", "five_hour_resets_at", five), ("7d", "seven_day_pct", "seven_day_resets_at", seven)):
        pct = snap.get(key)
        if isinstance(pct, (int, float)):
            over = pct >= limit
            parts.append(f"{label} {pct:.0f}%{'!' if over else ''}{fmt_reset(snap.get(reset_key)) if over else ''}")
    return " | ".join(parts) or "nightshift"


def statusline(raw: str, quiet: bool = False) -> int:
    """Claude Code statusline command: reads its JSON on stdin, records usage, prints a short line."""
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    snap = record_usage(data)
    if not quiet:
        print(render_statusline(snap, (data.get("model") or {}).get("display_name") or ""))
    return 0
