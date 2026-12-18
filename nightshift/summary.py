"""The agent's own account of what it did: the last paragraph of its output, cleaned up and shortened."""
from __future__ import annotations

import re

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def summarize(output: str, limit: int = 600) -> str:
    text = _CONTROL.sub("", _ANSI.sub("", (output or "").replace("\r", "")))
    paragraphs = [p for p in (p.strip() for p in re.split(r"\n\s*\n", text)) if p]
    if not paragraphs:
        return ""
    last = " ".join(paragraphs[-1].split())
    return last if len(last) <= limit else last[: limit - 1].rstrip() + "…"
