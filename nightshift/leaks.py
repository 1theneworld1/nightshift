"""Spot credentials that an agent added to the code. Looks only at added lines and never repeats the value it found."""
from __future__ import annotations

import re

from . import diffs

# (label, pattern, level): well-known token formats are high, a generic `password = "..."` is medium.
_PATTERNS = (
    ("private key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"), 2),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), 2),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})\b"), 2),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), 2),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), 2),
    ("API key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{24,}\b"), 2),
    ("hard-coded credential", re.compile(
        r"""(?i)\b(?:api[_-]?key|secret|token|passwd|password|private[_-]?key)\b["']?\s*[:=]\s*["']([^"'\s]{12,})["']"""), 1),
)
_PLACEHOLDER = ("example", "your", "xxxx", "changeme", "placeholder", "dummy", "sample", "<", ">", "${", "{{", "%(",
                "process.env", "os.environ", "getenv", "....", "redacted", "todo")
ALLOW_MARKER = "nightshift: allow"
MAX_FINDINGS = 20


def _is_placeholder(text: str) -> bool:
    low = text.lower()
    return any(word in low for word in _PLACEHOLDER) or len(set(text)) <= 2


def scan(file_diffs: list[dict]) -> list[dict]:
    """[{"path", "line", "kind", "level"}], level 2 = high, 1 = medium. Values are never included."""
    found: list[dict] = []
    for d in file_diffs:
        if d["note"] or not d["lines"]:
            continue
        per_file = 0
        for sign, number, text in diffs.changed_lines(d):
            if sign != "+" or ALLOW_MARKER in text or len(text) > 2000:
                continue
            for kind, pattern, level in _PATTERNS:
                m = pattern.search(text)
                if not m or _is_placeholder(m.group(1) if m.groups() else m.group(0)):
                    continue
                found.append({"path": d["path"], "line": number, "kind": kind, "level": level})
                per_file += 1
                break
            if per_file >= 5 or len(found) >= MAX_FINDINGS:
                break
        if len(found) >= MAX_FINDINGS:
            break
    return found
