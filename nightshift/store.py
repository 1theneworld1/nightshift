"""Content-addressed file snapshots, diffs and exact reverts. Pure standard library."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

IGNORED_DIRS = {
    ".git", ".nightshift", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
    # tool caches that test runs create (a verify command must not look like it left stray files)
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox", ".gradle", ".next", ".nuxt",
}
BUILD_MARKERS = ("Cargo.toml", "pom.xml", "build.gradle", "build.gradle.kts")


def _ignored_dir(dirpath: str, name: str) -> bool:
    """Ignored folders: the fixed list, plus `target` next to a Cargo/Maven/Gradle build file (build output, often huge)."""
    if name in IGNORED_DIRS:
        return True
    return name == "target" and any(os.path.exists(os.path.join(dirpath, marker)) for marker in BUILD_MARKERS)
MAX_FILE_BYTES = 10 * 1024 * 1024


class NightshiftError(Exception):
    pass


def find_root(start: Path) -> Path:
    start = start.resolve()
    for candidate in [start, *start.parents]:
        if (candidate / ".nightshift").is_dir():
            return candidate
    return start


def data_dir(root: Path) -> Path:
    return root / ".nightshift"


def ensure_layout(root: Path) -> Path:
    base = data_dir(root)
    for sub in ("blobs", "snapshots", "logs"):
        (base / sub).mkdir(parents=True, exist_ok=True)
    return base


def git(root: Path, *args: str) -> str:
    try:
        out = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=5)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_hash_cache(root: Path) -> dict:
    try:
        return json.loads((data_dir(root) / "hashes.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def scan(root: Path, use_cache: bool = True) -> dict[str, str]:
    """{relative posix path: sha256} for every regular file (symlinks, huge files and ignored folders are skipped)."""
    cache = _load_hash_cache(root) if use_cache else {}
    fresh: dict[str, list] = {}
    result: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if not _ignored_dir(dirpath, name)]
        for name in filenames:
            full = Path(dirpath) / name
            try:
                if full.is_symlink():
                    continue
                st = full.stat()
                if st.st_size > MAX_FILE_BYTES:
                    continue
                rel = full.relative_to(root).as_posix()
                hit = cache.get(rel) if use_cache else None
                if hit and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
                    sha = hit[2]
                else:
                    sha = sha256_file(full)
                result[rel] = sha
                fresh[rel] = [st.st_size, st.st_mtime_ns, sha]
            except OSError:
                continue
    if data_dir(root).is_dir():
        (data_dir(root) / "hashes.json").write_text(json.dumps(fresh), encoding="utf-8")
    return result


def take_snapshot(root: Path, label: str = "", use_cache: bool = True) -> dict:
    base = ensure_layout(root)
    files = scan(root, use_cache=use_cache)
    for rel, sha in files.items():
        blob = base / "blobs" / sha
        if not blob.exists():
            shutil.copyfile(root / rel, blob)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    snap_id, counter = stamp, 1
    while (base / "snapshots" / f"{snap_id}.json").exists():
        counter += 1
        snap_id = f"{stamp}-{counter}"
    record = {"id": snap_id, "created": time.time(), "label": label, "files": files}
    (base / "snapshots" / f"{snap_id}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    return record


def list_snapshots(root: Path) -> list[dict]:
    folder = data_dir(root) / "snapshots"
    if not folder.is_dir():
        return []
    records = [json.loads(p.read_text(encoding="utf-8")) for p in folder.glob("*.json")]
    return sorted(records, key=lambda r: (r["created"], r["id"]))


def _load_snapshot(root: Path, snap_id: str) -> dict:
    path = data_dir(root) / "snapshots" / f"{snap_id}.json"
    if not path.is_file():
        raise NightshiftError(f"snapshot not found: {snap_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def _safe_target(root: Path, rel: str) -> Path:
    target = (root / rel).resolve()
    if root.resolve() not in target.parents:
        raise NightshiftError(f"path is outside the project: {rel}")
    return target


def _remove_empty_parents(root: Path, start: Path) -> None:
    parent = start
    while parent != root.resolve() and parent != root:
        try:
            if any(parent.iterdir()):
                break
            parent.rmdir()
            parent = parent.parent
        except OSError:
            break


def restore_snapshot(root: Path, snap_id: str, clean: bool = False) -> dict:
    """Bring every file of a snapshot back. A safety snapshot is taken first, so a restore can itself be undone."""
    base = ensure_layout(root)
    record = _load_snapshot(root, snap_id)
    missing = [rel for rel, sha in record["files"].items() if not (base / "blobs" / sha).exists()]
    if missing:
        raise NightshiftError(f"missing blobs, restore cancelled: {', '.join(missing[:5])}")
    for rel in record["files"]:
        _safe_target(root, rel)
    safety = take_snapshot(root, label=f"before-restore {snap_id}")
    restored, unchanged = [], 0
    for rel, sha in record["files"].items():
        target = _safe_target(root, rel)
        if target.is_file() and sha256_file(target) == sha:
            unchanged += 1
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(base / "blobs" / sha, target)
        restored.append(rel)
    new_files = sorted(rel for rel in scan(root) if rel not in record["files"])
    cleaned = []
    if clean:
        for rel in new_files:
            target = _safe_target(root, rel)
            if target.is_file():
                target.unlink()
                cleaned.append(rel)
                _remove_empty_parents(root, target.parent)
        new_files = []
    return {
        "restored": sorted(restored),
        "unchanged": unchanged,
        "new_since_snapshot": new_files,
        "cleaned": sorted(cleaned),
        "safety_snapshot": safety["id"],
    }


def diff_files(old: dict[str, str], new: dict[str, str]) -> dict[str, dict]:
    """Compare two {path: sha} maps. Returns {path: {"before": sha|None, "after": sha|None}} for every difference."""
    changes: dict[str, dict] = {}
    for rel in sorted(set(old) | set(new)):
        before, after = old.get(rel), new.get(rel)
        if before != after:
            changes[rel] = {"before": before, "after": after}
    return changes


def change_counts(changes: dict[str, dict]) -> dict[str, int]:
    return {
        "modified": sum(1 for c in changes.values() if c["before"] is not None and c["after"] is not None),
        "added": sum(1 for c in changes.values() if c["before"] is None),
        "deleted": sum(1 for c in changes.values() if c["after"] is None),
    }


def revert_changes(root: Path, changes: dict[str, dict], only: list[str] | None = None) -> dict:
    """Undo recorded changes without touching anything else.

    A file is reverted only while it still has the recorded "after" content. If somebody edited it since,
    it is left alone and reported as a conflict, so a rollback can never overwrite newer human work.
    """
    base = ensure_layout(root)
    wanted = sorted(changes if only is None else (rel for rel in only if rel in changes))
    for rel in wanted:
        _safe_target(root, rel)
        before = changes[rel]["before"]
        if before is not None and not (base / "blobs" / before).exists():
            raise NightshiftError(f"missing blob for {rel} (snapshot pruned?), rollback cancelled")
    reverted, conflicts = [], []
    for rel in wanted:
        target = _safe_target(root, rel)
        before, after = changes[rel]["before"], changes[rel]["after"]
        current = sha256_file(target) if target.is_file() else None
        if current == before:
            continue  # already in the "before" state
        if current != after:
            conflicts.append(rel)
            continue
        if before is None:
            target.unlink()
            _remove_empty_parents(root, target.parent)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(base / "blobs" / before, target)
        reverted.append(rel)
    return {"reverted": reverted, "conflicts": conflicts}


def prune_snapshots(root: Path, keep: int, protect: set[str] | frozenset[str] = frozenset()) -> dict:
    """Delete old snapshots (never the `protect`ed ones) and every blob no remaining snapshot needs."""
    if keep < 1:
        raise NightshiftError("--keep must be at least 1")
    base = ensure_layout(root)
    snaps = list_snapshots(root)
    doomed = [rec for rec in (snaps[:-keep] if len(snaps) > keep else []) if rec["id"] not in protect]
    for rec in doomed:
        (base / "snapshots" / f"{rec['id']}.json").unlink()
    referenced = {sha for rec in list_snapshots(root) for sha in rec["files"].values()}
    removed_blobs = 0
    for blob in (base / "blobs").iterdir():
        if blob.name not in referenced:
            blob.unlink()
            removed_blobs += 1
    return {"removed_snapshots": len(doomed), "removed_blobs": removed_blobs, "kept": len(snaps) - len(doomed)}
