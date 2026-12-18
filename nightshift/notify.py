"""Tell a human that a run needs attention, through any command you like (desktop notifier, ntfy, curl to a webhook...)."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from . import review
from .store import NightshiftError
from .util import short, split_command


def compose(run: dict) -> tuple[str, str]:
    title = f"nightshift: run #{run['id']} {run['status']}"
    return title, f"{short(run['task'], 60)} - {review.summary(run)}"


def send(root: Path, job: dict, run: dict) -> str | None:
    """Run the notify command for a finished run. Returns "ok" or a short error; never raises. Quiet runs ("ok") are not announced."""
    spec = job.get("notify") or os.environ.get("NIGHTSHIFT_NOTIFY")
    if not spec or run["status"] == "ok":
        return None
    try:
        tokens = split_command(spec)
    except NightshiftError as exc:
        return f"invalid notify command: {exc}"
    title, body = compose(run)
    argv = [t.replace("{title}", title).replace("{message}", body) for t in tokens]
    if not any("{title}" in t or "{message}" in t for t in tokens):
        argv.append(body)
    argv[0] = shutil.which(argv[0]) or argv[0]
    try:
        proc = subprocess.run(argv, cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"failed: {exc}"
    return "ok" if proc.returncode == 0 else f"exit {proc.returncode}"
