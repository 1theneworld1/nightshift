"""Unified diffs of a run's changes, read straight from the snapshot blobs (no git needed)."""
from __future__ import annotations

import difflib
import re
from pathlib import Path

from . import store

MAX_FILE_BYTES = 300_000


def _blob(root: Path, sha: str | None) -> bytes | None:
    """File content for a snapshot hash; b"" for "no file"; None when the blob is gone (pruned)."""
    if sha is None:
        return b""
    try:
        return (store.data_dir(root) / "blobs" / sha).read_bytes()
    except OSError:
        return None


def file_diff(root: Path, rel: str, change: dict, context: int = 3) -> dict:
    """{"path", "status", "lines", "added", "removed", "note"} for one changed file."""
    status = "added" if change["before"] is None else "deleted" if change["after"] is None else "modified"
    out = {"path": rel, "status": status, "lines": [], "added": 0, "removed": 0, "note": ""}
    before, after = _blob(root, change["before"]), _blob(root, change["after"])
    if before is None or after is None:
        out["note"] = "content is no longer available (snapshot pruned)"
        return out
    if b"\0" in before[:8000] or b"\0" in after[:8000]:
        out["note"] = f"binary file {status}"
        return out
    if len(before) > MAX_FILE_BYTES or len(after) > MAX_FILE_BYTES:
        out["note"] = f"file too large to diff ({max(len(before), len(after)) // 1024} KB)"
        return out
    old = before.decode("utf-8", errors="replace").splitlines()
    new = after.decode("utf-8", errors="replace").splitlines()
    lines = list(difflib.unified_diff(
        old, new,
        fromfile="/dev/null" if status == "added" else f"a/{rel}",
        tofile="/dev/null" if status == "deleted" else f"b/{rel}",
        n=context, lineterm="",
    ))
    out["lines"] = lines
    body = lines[2:]  # the first two lines are the ---/+++ file headers; a content line may itself start with "---"
    out["added"] = sum(1 for ln in body if ln.startswith("+"))
    out["removed"] = sum(1 for ln in body if ln.startswith("-"))
    return out


def run_diff(root: Path, run: dict, context: int = 3) -> list[dict]:
    return [file_diff(root, rel, change, context) for rel, change in sorted(run["changes"].items())]


def stat(diffs: list[dict]) -> dict:
    return {
        "files": len(diffs),
        "added": sum(d["added"] for d in diffs),
        "removed": sum(d["removed"] for d in diffs),
        "binary": sum(1 for d in diffs if d["note"].startswith("binary")),
    }


def format_text(diffs: list[dict]) -> str:
    out: list[str] = []
    for d in diffs:
        if d["note"]:
            out.append(f"# {d['path']} ({d['status']}): {d['note']}")
        elif not d["lines"]:
            out.append(f"# {d['path']} ({d['status']}): no textual difference")
        else:
            out.extend(d["lines"])
        out.append("")
    return "\n".join(out).rstrip("\n")


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)")


def changed_lines(diff: dict):
    """Yield ("+" | "-", new-file line number or 0, text) for every added and removed line of one file diff."""
    number = 0
    for ln in diff["lines"][2:]:  # the first two lines are the ---/+++ headers
        if ln.startswith("@@"):
            m = _HUNK.match(ln)
            number = int(m.group(1)) - 1 if m else 0
        elif ln.startswith("+"):
            number += 1
            yield "+", number, ln[1:]
        elif ln.startswith("-"):
            yield "-", 0, ln[1:]
        else:
            number += 1
