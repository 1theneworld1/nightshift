"""Reviewing runs (approve / reject) and the morning brief."""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from . import diffs, quota, risk, state, store
from .store import NightshiftError
from .util import fmt_dur, fmt_time, short


def _git(root: Path, *args: str) -> str:
    try:
        proc = subprocess.run(["git", "--literal-pathspecs", *args], cwd=root, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        raise NightshiftError(f"git {args[0]} could not run: {exc}") from exc
    if proc.returncode != 0:
        raise NightshiftError(f"git {args[0]} failed: {(proc.stderr or proc.stdout).strip()[:400]}")
    return proc.stdout.strip()


def commit_message(run: dict) -> str:
    head = f"nightshift: {short(run['task'].splitlines()[0] if run['task'] else 'run', 60)}"
    body = [f"Run #{run['id']} (job {run['job_id']})"]
    rl = risk_line(run)
    if rl:
        body.append(rl)
    if run.get("summary"):
        body += ["", "Agent summary: " + run["summary"]]
    return head + "\n\n" + "\n".join(body)


def _commit(root: Path, run: dict, message: str | None) -> str:
    """Commit exactly the files this run changed (and nothing else that is staged). Returns the short commit hash."""
    if _git(root, "rev-parse", "--is-inside-work-tree") != "true":
        raise NightshiftError("not a git repository")
    stale = []
    for rel, change in run["changes"].items():
        path = root / rel
        now = store.sha256_file(path) if path.is_file() else None
        if now != change["after"]:
            stale.append(rel)
    if stale:
        raise NightshiftError("cannot commit: edited since the run: " + ", ".join(sorted(stale)[:5]) + " (approve without --commit, or review them first)")
    paths = sorted(run["changes"])
    _git(root, "add", "-A", "--", *paths)
    _git(root, "commit", "-m", message or commit_message(run), "--", *paths)
    return _git(root, "rev-parse", "--short", "HEAD")


def approve_run(root: Path, run_id: int, commit: bool = False, message: str | None = None) -> dict:
    root = Path(root)
    run = state.get(state.load(root)["runs"], run_id, "run")
    if run["review"] != "pending":
        raise NightshiftError(f"run #{run_id} has nothing awaiting review")
    sha = _commit(root, run, message) if commit else None

    def fn(data: dict) -> dict:
        target = state.get(data["runs"], run_id, "run")
        if target["review"] != "pending":
            raise NightshiftError(f"run #{run_id} has nothing awaiting review")
        target["review"], target["reviewed"] = "approved", time.time()
        if sha:
            target["commit"] = sha
        return dict(target)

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
    label = run["review"] if run["review"] in ("approved", "rejected") else run["status"]
    head = f"#{run['id']} job {run['job_id']} [{label}] {short(run['task'], 50)}"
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


def summary(run: dict) -> str:
    """A short human summary of a finished run, used in notifications."""
    parts = []
    if run["changes"]:
        parts.append(f"{len(run['changes'])} files changed")
    if run.get("risk"):
        parts.append(f"risk {run['risk']['level']}")
    if run.get("verify"):
        parts.append(f"verify {run['verify']['result']}")
    if run["reason"]:
        parts.append(run["reason"])
    return ", ".join(parts) or run["status"]


def risk_line(run: dict) -> str | None:
    r, st = run.get("risk"), run.get("stat")
    if not r:
        return None
    bits = [f"risk {r['level']}"]
    if st:
        bits.append(f"+{st['added']} -{st['removed']} lines in {st['files']} files")
    v = run.get("verify")
    if v:
        bits.append(f"verify {v['result']}" + (f" ({v['side_effects_reverted']} stray files removed)" if v.get("side_effects_reverted") else ""))
    text = " | ".join(bits)
    return text + (f"  [{'; '.join(r['reasons'])}]" if r["reasons"] else "")


def diff_text(root: Path, run_id: int, context: int = 3) -> str:
    run = state.get(state.load(root)["runs"], run_id, "run")
    if not run["changes"]:
        raise NightshiftError(f"run #{run_id} has no changes to show")
    return diffs.format_text(diffs.run_diff(Path(root), run, context))


def status_text(root: Path, now: float | None = None) -> str:
    """The activity view: what is running right now, what waits, what is next."""
    now = time.time() if now is None else now
    data = state.load(root)
    out = [f"NIGHTSHIFT STATUS  {fmt_time(now)}", "", f"Quota: {quota.quota_summary(now)}", ""]
    running = [r for r in data["runs"] if r["status"] == "running"]
    active = (store.data_dir(root) / "run.lock").is_file()
    if running:
        out.append("Running now:" if active else "Marked running, but no runner is active (stale):")
        for r in running:
            out.append(f"  #{r['id']} job {r['job_id']} for {fmt_dur(now - r['started'])} (pid {r.get('pid') or '?'}) - {short(r['task'], 60)}")
        if active:
            out.append("  stop it with: nightshift stop")
    else:
        out.append("Running now: nothing")
    pending = [r for r in data["runs"] if r["review"] == "pending"]
    out.append(f"Awaiting review: {len(pending)}" + ("  (nightshift brief)" if pending else ""))
    upcoming = sorted((j for j in data["jobs"] if j["enabled"]), key=lambda j: (j["next_run"] or 0, j["id"]))
    for j in upcoming[:5]:
        note = f"deferred: {j['deferred']}" if j.get("deferred") else f"next {fmt_time(j['next_run'])}"
        out.append(f"  job #{j['id']} {note} - {short(j['task'], 60)}")
    return "\n".join(out)


def show_run(root: Path, run_id: int) -> str:
    run = state.get(state.load(root)["runs"], run_id, "run")
    out = [run_line(run), f"  started: {fmt_time(run['started'])}   review: {run['review'] or '-'}" + (f"   commit: {run['commit']}" if run.get("commit") else "")]
    if run.get("summary"):
        out.append(f"  agent says: {run['summary']}")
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
    for run in sorted(pending, key=lambda r: (risk.rank(r), r["id"])):
        out.append("  " + run_line(run))
        rl = risk_line(run)
        if rl:
            out.append("      " + rl)
        if run.get("summary"):
            out.append("      agent: " + short(run["summary"], 150))
        if run["violations"]:
            out.append(f"      ! {len(run['violations'])} out-of-scope change(s) were blocked")
        out.append(f"      keep: nightshift approve {run['id']}   undo: nightshift reject {run['id']}   diff: nightshift diff {run['id']}")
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


def run_data(run: dict) -> dict:
    """A run as plain data for scripts (`brief --json`, `status --json`)."""
    return {
        "id": run["id"], "job_id": run["job_id"], "task": run["task"], "status": run["status"], "review": run["review"],
        "reason": run["reason"], "risk": run.get("risk"), "stat": run.get("stat"), "verify": run.get("verify"),
        "files": sorted(run["changes"]), "violations": run["violations"], "conflicts": run["conflicts"],
        "summary": run.get("summary", ""), "commit": run.get("commit"),
        "started": run["started"], "finished": run["finished"], "duration": run.get("duration"),
    }


def _job_data(job: dict) -> dict:
    return {"id": job["id"], "task": job["task"], "kind": job["kind"], "next_run": job["next_run"],
            "deferred": job.get("deferred"), "verify": job.get("verify"), "recipe": job.get("recipe")}


def brief_json(root: Path, peek: bool = False, now: float | None = None) -> str:
    """The same information as `brief`, as JSON."""
    now = time.time() if now is None else now
    data = state.load(Path(root))
    since = data["last_brief"] or now - 24 * 3600
    pending = sorted((r for r in data["runs"] if r["review"] == "pending"), key=lambda r: (risk.rank(r), r["id"]))
    recent = [r for r in data["runs"] if r["review"] != "pending" and (r["finished"] or 0) >= since and r["status"] != "running"]
    payload = {
        "generated": now, "quota": quota.quota_summary(now), "pending": [run_data(r) for r in pending],
        "recent": [run_data(r) for r in recent], "jobs": [_job_data(j) for j in data["jobs"] if j["enabled"]],
    }
    if not peek:
        state.update(Path(root), lambda d: d.update(last_brief=now))
    return json.dumps(payload, indent=2)


def status_json(root: Path, now: float | None = None) -> str:
    now = time.time() if now is None else now
    data = state.load(Path(root))
    active = (store.data_dir(Path(root)) / "run.lock").is_file()
    payload = {
        "generated": now, "quota": quota.quota_summary(now), "runner_active": active,
        "running": [run_data(r) for r in data["runs"] if r["status"] == "running"],
        "pending": sum(1 for r in data["runs"] if r["review"] == "pending"),
        "jobs": [_job_data(j) for j in data["jobs"] if j["enabled"]],
    }
    return json.dumps(payload, indent=2)
