"""Persistent queue state (.nightshift/state.json) and the single-runner lock."""
from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

from .store import NightshiftError, data_dir

LOCK_STALE_SECONDS = 12 * 3600


def state_path(root: Path) -> Path:
    return data_dir(root) / "state.json"


def load(root: Path) -> dict:
    try:
        data = json.loads(state_path(root).read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as exc:
        raise NightshiftError(f"{state_path(root)} is unreadable ({exc}); fix or remove it") from exc
    data.setdefault("next_job", 1)
    data.setdefault("next_run", 1)
    data.setdefault("jobs", [])
    data.setdefault("runs", [])
    data.setdefault("rules", [])
    data.setdefault("last_brief", None)
    return data


def save(root: Path, data: dict) -> None:
    folder = data_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "state.json.tmp"
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, state_path(root))


def update(root: Path, fn):
    """Load, apply `fn(data)`, save, and return fn's result. Keep `fn` short: this is the critical section."""
    data = load(root)
    result = fn(data)
    save(root, data)
    return result


def get(items: list[dict], item_id: int, what: str) -> dict:
    for item in items:
        if item["id"] == item_id:
            return item
    raise NightshiftError(f"{what} not found: {item_id}")


@contextmanager
def lock(root: Path):
    """Only one runner at a time. A lock file older than LOCK_STALE_SECONDS is taken over."""
    folder = data_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "run.lock"
    fd = None
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                age = time.time() - path.stat().st_mtime
            except OSError:
                continue
            if age > LOCK_STALE_SECONDS:
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            raise NightshiftError(f"another `nightshift run` is active (lock file: {path}); delete it if that is stale")
    if fd is None:
        raise NightshiftError(f"could not acquire the runner lock: {path}")
    try:
        os.write(fd, json.dumps({"pid": os.getpid(), "ts": time.time()}).encode())
        os.close(fd)
        yield
    finally:
        try:
            path.unlink()
        except OSError:
            pass
