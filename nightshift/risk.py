"""Deterministic review triage: how much attention does a run deserve? No model involved, every reason is visible."""
from __future__ import annotations

from . import leaks, store, testguard

LEVELS = ("low", "medium", "high")

_SENSITIVE_DIRS = (".github/workflows/", "migrations/", "terraform/", "infra/", ".circleci/")
_SENSITIVE_NAMES = (
    "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock", "pyproject.toml",
    "setup.py", "setup.cfg", "requirements.txt", "pipfile", "pipfile.lock", "cargo.toml", "cargo.lock", "go.mod",
    "go.sum", "gemfile", "gemfile.lock", "composer.json", "composer.lock", "dockerfile", "docker-compose.yml",
    "docker-compose.yaml", "makefile", "codeowners", ".gitignore", ".gitlab-ci.yml", "jenkinsfile",
)
_SENSITIVE_SUFFIXES = (".sql", ".tf", ".tfvars")


def is_sensitive(rel: str) -> bool:
    low = rel.lower()
    base = low.rsplit("/", 1)[-1]
    return (
        any(("/" + low).find("/" + d) != -1 for d in _SENSITIVE_DIRS)
        or base in _SENSITIVE_NAMES
        or base.startswith("requirements") and base.endswith(".txt")
        or base.endswith(_SENSITIVE_SUFFIXES)
    )


def _more(items: list[str], limit: int = 3) -> str:
    return ", ".join(items[:limit]) + (f" (+{len(items) - limit} more)" if len(items) > limit else "")


def assess(run: dict, stat: dict, file_diffs: list[dict] | None = None) -> dict:
    """{"level": low|medium|high, "reasons": [...]}. The level is the worst signal; "not verified" is shown but never raises it."""
    level = 0
    reasons: list[str] = []

    def bump(to: int, why: str) -> None:
        nonlocal level
        level = max(level, to)
        reasons.append(why)

    verify = (run.get("verify") or {}).get("result")
    if verify in ("failed", "timeout", "error"):
        bump(2, f"verification {verify}")
    elif verify is None:
        reasons.append("not verified")
    if run.get("violations"):
        bump(1, f"agent tried to change {len(run['violations'])} out-of-scope file(s)")
    deleted = store.change_counts(run["changes"])["deleted"]
    if deleted:
        bump(2 if deleted >= 5 else 1, f"deletes {deleted} file(s)")
    files, lines = stat["files"], stat["added"] + stat["removed"]
    if files > 50:
        bump(2, f"{files} files changed")
    elif files > 20:
        bump(1, f"{files} files changed")
    if lines > 1500:
        bump(2, f"{lines} lines changed")
    elif lines > 400:
        bump(1, f"{lines} lines changed")
    sensitive = sorted(rel for rel in run["changes"] if is_sensitive(rel))
    if sensitive:
        bump(1, "touches " + ", ".join(sensitive[:3]) + (f" (+{len(sensitive) - 3} more)" if len(sensitive) > 3 else ""))
    if run.get("conflicts"):
        bump(1, f"{len(run['conflicts'])} file(s) could not be rolled back")
    if file_diffs:
        secrets = leaks.scan(file_diffs)
        if secrets:
            bump(max(f["level"] for f in secrets), "possible secret: " + _more([f"{f['kind']} at {f['path']}:{f['line']}" for f in secrets]))
        weak = testguard.scan(file_diffs)
        if weak["deleted"]:
            bump(2, "deletes test file(s) (verify can pass without them): " + _more(weak["deleted"]))
        if weak["skips"]:
            bump(2, "adds skipped or ignored tests in " + _more(sorted(weak["skips"])))
        if weak["assertions"]:
            bump(1, "removes more assertions than it adds in " + _more([f"{p} (-{n})" for p, n in sorted(weak["assertions"].items())]))
    return {"level": LEVELS[level], "reasons": reasons}


def rank(run: dict) -> int:
    """Sort key for the review queue: low-risk runs first (fast approvals), unknown last."""
    level = (run.get("risk") or {}).get("level")
    return LEVELS.index(level) if level in LEVELS else len(LEVELS)
