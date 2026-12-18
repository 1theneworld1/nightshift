"""Runs due jobs: snapshot, run the agent, enforce scope, roll back failures, hold changes for review."""
from __future__ import annotations

import os
import shlex
import shutil
import signal
import subprocess
import time
from pathlib import Path

from . import jobs, quota, scope, state, store
from .store import NightshiftError
from .util import fmt_dur

DEFAULT_AGENT = "claude -p --permission-mode acceptEdits {prompt}"


# --------------------------------------------------------------------------- the agent process

def build_prompt(root: Path, job: dict) -> str:
    lines = [
        "You are running UNATTENDED as a background job started by `nightshift`. No human can answer questions "
        "right now: never wait for confirmation; if you are blocked, stop and explain why in your final message.",
        "Work only inside this project folder. Never push, publish, send messages, make payments, or delete data outside it.",
        "",
        "TASK:",
        job["task"].strip(),
    ]
    try:
        rules = state.load(root)["rules"]
    except NightshiftError:
        rules = []
    if rules:
        lines += ["", "PINNED RULES (never violate):"] + [f"{i}. {r}" for i, r in enumerate(rules, 1)]
    if job["scope"]:
        lines += ["", "You may ONLY modify files matching: " + ", ".join(job["scope"])]
    never = [*scope.DEFAULT_DENY, *job["deny"]]
    lines += ["", "Never modify: " + ", ".join(never) + ". Changes outside the allowed scope are reverted automatically."]
    lines += ["", "The user reviews every change afterwards. Finish with a short plain-language summary of what you changed and why."]
    return "\n".join(lines)


def split_agent(agent: str | list[str] | None, prompt: str) -> list[str]:
    """Build the argv for the agent. No shell is involved, so the task text can never inject commands."""
    spec = agent or os.environ.get("NIGHTSHIFT_AGENT") or DEFAULT_AGENT
    if isinstance(spec, list):
        tokens = [str(t) for t in spec]
    else:
        try:
            tokens = shlex.split(spec, posix=os.name != "nt")
        except ValueError as exc:
            raise NightshiftError(f"cannot parse agent command: {exc}") from exc
        if os.name == "nt":
            tokens = [t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'" else t for t in tokens]
    if not tokens:
        raise NightshiftError("agent command is empty")
    if any("{prompt}" in t for t in tokens):
        return [t.replace("{prompt}", prompt) for t in tokens]
    return [*tokens, prompt]


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=15)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
        except OSError:
            pass


def _run_agent(argv: list[str], root: Path, timeout: float) -> tuple[int | None, str, bool, bool]:
    """Returns (exit_code, output, timed_out, interrupted). The whole process tree is killed on timeout/Ctrl-C."""
    exe = shutil.which(argv[0]) or argv[0]
    kwargs: dict = {"start_new_session": True} if os.name != "nt" else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    env = {**os.environ, "NIGHTSHIFT": "1"}
    try:
        proc = subprocess.Popen(
            [exe, *argv[1:]], cwd=root, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, **kwargs,
        )
    except OSError as exc:
        raise NightshiftError(f"agent could not be started: {argv[0]} ({exc})") from exc
    timed_out = interrupted = False
    out = b""
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    except KeyboardInterrupt:
        interrupted = True
    if timed_out or interrupted:
        _kill_tree(proc)
        try:
            out, _ = proc.communicate(timeout=10)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            out = b""
    return proc.returncode, (out or b"").decode("utf-8", errors="replace"), timed_out, interrupted


# --------------------------------------------------------------------------- one run

def _execute(root: Path, job: dict, run: dict) -> None:
    prompt = build_prompt(root, job)
    argv = split_agent(job.get("agent"), prompt)
    pre = store.take_snapshot(root, label=f"job {job['id']} run {run['id']} (before)")
    run["pre_snapshot"] = pre["id"]
    started = time.time()
    code, output, timed_out, interrupted = _run_agent(argv, root, job["max_minutes"] * 60)
    run["exit_code"] = code
    log = store.ensure_layout(root) / "logs" / f"run-{run['id']}.log"
    log.write_text(output, encoding="utf-8")
    run["log"] = str(log)
    post = store.take_snapshot(root, label=f"job {job['id']} run {run['id']} (after)")
    run["post_snapshot"] = post["id"]
    changes = store.diff_files(pre["files"], post["files"])
    failed = timed_out or interrupted or code != 0
    run["violations"] = [rel for rel in changes if not scope.is_allowed(rel, job["scope"], job["deny"])]
    to_revert = list(changes) if failed and not job["keep_on_fail"] else run["violations"]
    outcome = store.revert_changes(root, changes, only=to_revert) if to_revert else {"reverted": [], "conflicts": []}
    reverted = set(outcome["reverted"])
    run["reverted"] = outcome["reverted"]
    run["conflicts"] = outcome["conflicts"]
    run["changes"] = {rel: c for rel, c in changes.items() if rel not in reverted}
    if timed_out:
        run["status"], run["reason"] = "timeout", f"timed out after {fmt_dur(job['max_minutes'] * 60)}"
    elif interrupted:
        run["status"], run["reason"] = "interrupted", "interrupted by the user"
    elif code != 0:
        run["status"], run["reason"] = "failed", f"agent exited with code {code}"
    else:
        run["status"] = "review" if run["changes"] else "ok"
    run["review"] = "pending" if run["changes"] else None
    run["duration"] = time.time() - started


def run_job(root: Path, job_id: int) -> dict:
    """Run one job now (ignoring its schedule and the quota gate) and record the run."""
    root = Path(root)
    job = dict(state.get(state.load(root)["jobs"], job_id, "job"))

    def begin(d: dict) -> dict:
        run = {
            "id": d["next_run"], "job_id": job_id, "task": job["task"], "started": time.time(), "finished": None,
            "status": "running", "exit_code": None, "reason": "", "pre_snapshot": None, "post_snapshot": None,
            "changes": {}, "violations": [], "reverted": [], "conflicts": [], "review": None, "log": None, "duration": 0,
        }
        d["next_run"] += 1
        d["runs"].append(run)
        return dict(run)

    run = state.update(root, begin)
    try:
        _execute(root, job, run)
    except (NightshiftError, OSError) as exc:
        run["status"], run["reason"] = "failed", str(exc)
    finally:
        if run["status"] == "running":
            run["status"], run["reason"] = "failed", run["reason"] or "runner crashed"
        run["finished"] = time.time()

        def finish(d: dict) -> None:
            d["runs"] = [run if r["id"] == run["id"] else r for r in d["runs"]]
            current = next((j for j in d["jobs"] if j["id"] == job_id), None)
            if current:
                current["last_run"] = run["id"]
                current["deferred"] = None
                jobs.advance(current, run["finished"])

        state.update(root, finish)
    return run


# --------------------------------------------------------------------------- scheduler

def _reap_orphans(root: Path) -> None:
    """Runs still marked "running" while we hold the lock belong to a runner that died."""
    def fn(data: dict) -> None:
        for run in data["runs"]:
            if run["status"] == "running":
                run["status"], run["finished"] = "interrupted", time.time()
                run["reason"] = "the runner died mid-run; changes were NOT rolled back (compare with the 'before' snapshot)"
    state.update(root, fn)


def run_due(root: Path, now: float | None = None, ignore_quota: bool = False, dry_run: bool = False, only: int | None = None) -> list[dict]:
    """Run every due job once. Returns one result per considered job: {"job", "action", "reason"?, "run"?}."""
    root = Path(root)
    now = time.time() if now is None else now
    if only is not None:
        state.get(state.load(root)["jobs"], only, "job")

    def considered() -> list[dict]:
        queue = state.load(root)["jobs"]
        if only is not None:
            return [j for j in queue if j["id"] == only]
        due = [j for j in queue if j["enabled"] and j["next_run"] is not None and j["next_run"] <= now]
        return sorted(due, key=lambda j: (j["next_run"], j["id"]))

    def block_reason(job: dict) -> str | None:
        for run in state.load(root)["runs"]:
            if run["job_id"] == job["id"] and run["review"] == "pending":
                return f"run #{run['id']} of this job still awaits review"
        return None if ignore_quota else quota.quota_block(now)

    def work() -> list[dict]:
        results: list[dict] = []
        for job in considered():
            reason = block_reason(job)
            if reason:
                if not dry_run:
                    state.update(root, lambda d, j=job, r=reason: state.get(d["jobs"], j["id"], "job").update(deferred=r))
                results.append({"job": job["id"], "action": "skipped", "reason": reason})
                continue
            if dry_run:
                results.append({"job": job["id"], "action": "would-run"})
                continue
            run = run_job(root, job["id"])
            results.append({"job": job["id"], "action": "ran", "run": run})
            if run["status"] == "interrupted":
                break
        return results

    if dry_run:
        return work()
    with state.lock(root):
        _reap_orphans(root)
        return work()


def watch(root: Path, interval: float = 60.0, max_cycles: int | None = None, sleep=time.sleep, **kwargs):
    """Generator: run due jobs every `interval` seconds, yielding each cycle's results."""
    cycles = 0
    while max_cycles is None or cycles < max_cycles:
        results = run_due(root, **kwargs)
        yield results
        if any(r.get("run", {}).get("status") == "interrupted" for r in results):
            return
        cycles += 1
        if max_cycles is None or cycles < max_cycles:
            sleep(interval)
