"""Which files a background agent may change."""
from __future__ import annotations

import fnmatch

DEFAULT_DENY = (".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*")
DEFAULT_DENY_EXCEPT = (".env.example", ".env.sample", ".env.template")


def matches(rel: str, pattern: str, loose: bool = False) -> bool:
    """Glob match on a project-relative posix path. `*` also crosses `/`. `loose` also matches at any depth."""
    pat = pattern.replace("\\", "/")
    while pat.startswith("./"):
        pat = pat[2:]
    if not pat:
        return False
    if pat.endswith("/"):
        return rel.startswith(pat) or (loose and ("/" + pat) in ("/" + rel))
    if fnmatch.fnmatchcase(rel, pat) or rel.startswith(pat + "/"):
        return True
    return loose and fnmatch.fnmatchcase(rel.rsplit("/", 1)[-1], pat)


def is_allowed(rel: str, scope: list[str], deny: list[str]) -> bool:
    """Secrets and `deny` globs always win; an empty `scope` means "anywhere else"."""
    base = rel.rsplit("/", 1)[-1]
    if base not in DEFAULT_DENY_EXCEPT and any(matches(rel, p, loose=True) for p in DEFAULT_DENY):
        return False
    if any(matches(rel, p, loose=True) for p in deny):
        return False
    return not scope or any(matches(rel, p) for p in scope)
