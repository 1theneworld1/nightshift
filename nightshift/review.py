"""Reviewing runs (approve / reject) and the morning brief."""
from __future__ import annotations

import time
from pathlib import Path

from . import quota, state, store
from .store import NightshiftError
from .util import fmt_dur, fmt_time, short


def approve_run(root: Path, run_id: int) -> dict:
    def fn(data: dict) -> dict:
        run = state.get(data["runs"], run_id, "run")
        if run["review"] != "pending":
            raise NightshiftError(f"run #{run_id} has nothing awaiting review")
        run["review"], run["reviewed"] = "approved", time.time()
        return dict(run)

    return state.update(root, fn)


def reject_run(root: Path, run_id: int) -> dict:
    """Undo what a run changed. Files edited by someone else since are left alone and reported as conflicts."""
    run = state.get(state.load(root)["runs"], run_id, "run")
    if run["review"] not in ("pending", "approved") or not run["changes"]:
        raise NightshiftError(f"run #{run_id} has no changes to roll back")
    outcome = store.revert_changes(Path(root), run["changes"])

    def fn(d: dict) -> None:
        target = state.get(d["runs"], run_id, "run")
        target["review"], target["reviewed"] = "rejected", time.time()
        target["conflicts"] = outcome["conflicts"]

    state.update(root, fn)
    return outcome


def protected_snapshots(root: Path) -> set[str]:
    """Snapshot ids that `nightshift prune` must keep: a run awaiting review needs them to be rolled back."""
    try:
        runs = state.load(root)["runs"] if state.state_path(root).is_file() else []
    except NightshiftError:
        return set()
    return {sid for r in runs if r["review"] == "pending" for sid in (r["pre_snapshot"], r["post_snapshot"]) if sid}


def run_line(run: dict) -> str:
    counts = store.change_counts(run["changes"])
    head = f"#{run['id']} job {run['job_id']} [{run['status']}] {short(run['task'], 50)}"
    if run["changes"]:
        total = sum(counts.values())
        head += f" -> {total} files changed ({counts['modified']} modified, {counts['added']} added, {counts['deleted']} deleted)"
    elif run["reason"]:
        head += f" -> {run['reason']}"
    if run["reverted"] and run["status"] in ("failed", "timeout", "interrupted"):
        head += f"; {len(run['reverted'])} files rolled back (work kept in snapshot {run['post_snapshot']})"
    if run.get("duration"):
        head += f" ({fmt_dur(run['duration'])})"
    return head


def show_run(root: Path, run_id: int) -> str:
    run = state.get(state.load(root)["runs"], run_id, "run")
    out = [run_line(run), f"  started: {fmt_time(run['started'])}   review: {run['review'] or '-'}"]
    out.append(f"  snapshots: before {run['pre_snapshot']}, after {run['post_snapshot']}")
    if run["log"]:
        out.append(f"  agent log: {run['log']}")
    for rel, ch in sorted(run["changes"].items()):
        tag = "added" if ch["before"] is None else "deleted" if ch["after"] is None else "modified"
        out.append(f"  [{tag}] {rel}")
    if run["violations"]:
        out.append(f"  out-of-scope changes ({len(run['violations'])}), reverted automatically:" if run["reverted"] else "  out-of-scope changes:")
        out += [f"  [blocked] {rel}" for rel in run["violations"][:30]]
    if run["conflicts"]:
        out.append("  could not roll back (edited since the run):")
        out += [f"  [conflict] {rel}" for rel in run["conflicts"]]
    return "\n".join(out)


def brief(root: Path, peek: bool = False, now: float | None = None) -> str:
    root = Path(root)
    now = time.time() if now is None else now
    data = state.load(root)
    since = data["last_brief"] or now - 24 * 3600
    out = [f"NIGHTSHIFT BRIEF  {fmt_time(now)}", "", f"Quota: {quota.quota_summary(now)}"]
    pending = [r for r in data["runs"] if r["review"] == "pending"]
    out += ["", f"Awaiting your review ({len(pending)}):"]
    for run in pending:
        out.append("  " + run_line(run))
        if run["violations"]:
            out.append(f"      ! {len(run['violations'])} out-of-scope change(s) were blocked")
        out.append(f"      keep: nightshift approve {run['id']}   undo: nightshift reject {run['id']}   details: nightshift show {run['id']}")
    if not pending:
        out.append("  nothing")
    recent = [r for r in data["runs"] if r["review"] != "pending" and (r["finished"] or 0) >= since and r["status"] != "running"]
    out += ["", f"Since the last brief ({len(recent)} run(s)):"]
    for run in recent:
        out.append("  " + run_line(run))
        if run["violations"]:
            out.append(f"      ! {len(run['violations'])} out-of-scope change(s) were blocked")
        if run["log"] and run["status"] in ("failed", "timeout", "interrupted"):
            out.append(f"      log: {run['log']}")
    if not recent:
        out.append("  nothing new")
    active = [j for j in data["jobs"] if j["enabled"]]
    out += ["", f"Jobs ({len(active)} active):"]
    for job in sorted(active, key=lambda j: (j["next_run"] or 0, j["id"])):
        note = f"deferred: {job['deferred']}" if job.get("deferred") else f"next {fmt_time(job['next_run'])}"
        out.append(f"  #{job['id']} {note} - {short(job['task'], 60)}")
    if not active:
        out.append("  none")
    branch = store.git(root, "rev-parse", "--abbrev-ref", "HEAD")
    if branch:
        dirty = len(store.git(root, "status", "--short").splitlines())
        out += ["", f"Repo: branch {branch}, {dirty} uncommitted change(s)"]
    text = "\n".join(out)
    if not peek:
        try:
            (store.data_dir(root) / "brief.md").write_text(text + "\n", encoding="utf-8")
        except OSError:
            pass
        state.update(root, lambda d: d.update(last_brief=now))
    return text
