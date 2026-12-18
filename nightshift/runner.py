"""Runs due jobs: snapshot, run the agent, enforce scope, verify, roll back failures, hold changes for review."""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

from . import diffs, jobs, notify, quota, risk, scope, state, store, summary
from .store import NightshiftError
from .util import fmt_dur, split_command

DEFAULT_AGENT = "claude -p --permission-mode acceptEdits {prompt}"


# --------------------------------------------------------------------------- prompt and argv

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
    if job.get("verify"):
        shown = job["verify"] if isinstance(job["verify"], str) else " ".join(job["verify"])
        lines += ["", f"After your changes this command must pass, otherwise everything is rolled back: {shown}"]
    lines += ["", "The user reviews every change afterwards. Finish with a short plain-language summary of what you changed and why."]
    return "\n".join(lines)


def split_agent(agent: str | list[str] | None, prompt: str) -> list[str]:
    """Build the argv for the agent. No shell is involved, so the task text can never inject commands."""
    tokens = split_command(agent or os.environ.get("NIGHTSHIFT_AGENT") or DEFAULT_AGENT)
    if any("{prompt}" in t for t in tokens):
        return [t.replace("{prompt}", prompt) for t in tokens]
    return [*tokens, prompt]


# --------------------------------------------------------------------------- processes

def kill_pid_tree(pid: int) -> None:
    """Kill a process and its children (the agent is started in its own process group / session)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=15)
    else:
        os.killpg(pid, signal.SIGKILL)


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        kill_pid_tree(proc.pid)
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
        except OSError:
            pass


def stop_flag(root: Path, run_id: int) -> Path:
    return store.data_dir(root) / f"stop-{run_id}"


def _run_proc(argv: list[str], root: Path, timeout: float, env_extra: dict | None = None, on_start=None, flag: Path | None = None) -> dict:
    """Run a process without a shell. The whole process tree is killed on timeout, Ctrl-C or `nightshift stop`."""
    exe = shutil.which(argv[0]) or argv[0]
    kwargs: dict = {"start_new_session": True} if os.name != "nt" else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    env = {**os.environ, "NIGHTSHIFT": "1", **(env_extra or {})}
    try:
        proc = subprocess.Popen(
            [exe, *argv[1:]], cwd=root, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, **kwargs,
        )
    except OSError as exc:
        raise NightshiftError(f"could not start {argv[0]}: {exc}") from exc
    if on_start:
        on_start(proc.pid)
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
    stopped = bool(flag and flag.exists())
    if flag:
        flag.unlink(missing_ok=True)
    return {
        "code": proc.returncode, "output": (out or b"").decode("utf-8", errors="replace"),
        "timed_out": timed_out, "interrupted": interrupted, "stopped": stopped and not timed_out,
    }


def stop(root: Path, run_id: int | None = None) -> list[int]:
    """Stop the running agent (and its children). The run is then rolled back like a failed one. Returns the run ids."""
    root = Path(root)
    runs = [r for r in state.load(root)["runs"] if r["status"] == "running" and r.get("pid") and (run_id is None or r["id"] == run_id)]
    if not runs:
        raise NightshiftError("no running run to stop" if run_id is None else f"run #{run_id} is not running")
    if not (store.data_dir(root) / "run.lock").is_file():
        raise NightshiftError("no active runner: the run marked as running is stale (the next `nightshift run` cleans it up)")
    stopped = []
    for run in runs:
        flag = stop_flag(root, run["id"])
        flag.write_text("stop", encoding="utf-8")
        try:
            kill_pid_tree(run["pid"])
        except (OSError, subprocess.SubprocessError) as exc:
            flag.unlink(missing_ok=True)
            raise NightshiftError(f"could not stop process {run['pid']}: {exc}") from exc
        stopped.append(run["id"])
    return stopped


# --------------------------------------------------------------------------- verification

def _verify(root: Path, job: dict, run: dict) -> None:
    """Run the job's verify command on the state that would be kept. It must be read-only: files it creates are removed again."""
    spec = job["verify"]
    shown = spec if isinstance(spec, str) else " ".join(spec)
    entry = {"command": shown, "result": "error", "exit_code": None, "log": None, "side_effects_reverted": 0, "duration": 0}
    run["verify"] = entry
    started = time.time()
    clean = store.take_snapshot(root, label=f"job {job['id']} run {run['id']} (before verify)")
    try:
        res = _run_proc(split_command(spec), root, job["verify_minutes"] * 60, env_extra={"NIGHTSHIFT_VERIFY": "1"})
    except NightshiftError as exc:
        entry["error"] = str(exc)
        return
    log = store.ensure_layout(root) / "logs" / f"run-{run['id']}.verify.log"
    log.write_text(res["output"], encoding="utf-8")
    entry["log"] = str(log)
    entry["exit_code"] = res["code"]
    entry["result"] = "timeout" if res["timed_out"] else "passed" if res["code"] == 0 else "failed"
    after = store.take_snapshot(root, label=f"job {job['id']} run {run['id']} (after verify)")
    extra = store.diff_files(clean["files"], after["files"])
    if extra:
        entry["side_effects_reverted"] = len(store.revert_changes(root, extra)["reverted"])
    entry["duration"] = time.time() - started


# --------------------------------------------------------------------------- one run

def _set_pid(root: Path, run_id: int, pid: int) -> None:
    def fn(data: dict) -> None:
        for run in data["runs"]:
            if run["id"] == run_id:
                run["pid"] = pid

    state.update(root, fn)


def _execute(root: Path, job: dict, run: dict) -> None:
    prompt = build_prompt(root, job)
    argv = split_agent(job.get("agent"), prompt)
    pre = store.take_snapshot(root, label=f"job {job['id']} run {run['id']} (before)")
    run["pre_snapshot"] = pre["id"]
    started = time.time()
    res = _run_proc(argv, root, job["max_minutes"] * 60, on_start=lambda pid: _set_pid(root, run["id"], pid), flag=stop_flag(root, run["id"]))
    run["exit_code"] = res["code"]
    run["summary"] = summary.summarize(res["output"])
    log = store.ensure_layout(root) / "logs" / f"run-{run['id']}.log"
    log.write_text(res["output"], encoding="utf-8")
    run["log"] = str(log)
    post = store.take_snapshot(root, label=f"job {job['id']} run {run['id']} (after)")
    run["post_snapshot"] = post["id"]
    changes = store.diff_files(pre["files"], post["files"])
    failed = res["timed_out"] or res["interrupted"] or res["stopped"] or res["code"] != 0
    run["violations"] = [rel for rel in changes if not scope.is_allowed(rel, job["scope"], job["deny"])]
    to_revert = list(changes) if failed and not job["keep_on_fail"] else run["violations"]
    outcome = store.revert_changes(root, changes, only=to_revert) if to_revert else {"reverted": [], "conflicts": []}
    reverted = set(outcome["reverted"])
    run["reverted"] = outcome["reverted"]
    run["conflicts"] = outcome["conflicts"]
    run["changes"] = {rel: c for rel, c in changes.items() if rel not in reverted}
    verify_failed = False
    if not failed and job.get("verify") and run["changes"]:
        _verify(root, job, run)
        verify_failed = run["verify"]["result"] != "passed"
        if verify_failed and not job["keep_on_fail"]:
            undo = store.revert_changes(root, run["changes"])
            run["reverted"] = sorted(set(run["reverted"]) | set(undo["reverted"]))
            run["conflicts"] = sorted(set(run["conflicts"]) | set(undo["conflicts"]))
            run["changes"] = {rel: c for rel, c in run["changes"].items() if rel not in set(undo["reverted"])}
    if res["timed_out"]:
        run["status"], run["reason"] = "timeout", f"timed out after {fmt_dur(job['max_minutes'] * 60)}"
    elif res["stopped"]:
        run["status"], run["reason"] = "stopped", "stopped by the user (nightshift stop)"
    elif res["interrupted"]:
        run["status"], run["reason"] = "interrupted", "interrupted by the user"
    elif res["code"] != 0:
        run["status"], run["reason"] = "failed", f"agent exited with code {res['code']}"
    elif verify_failed:
        v = run["verify"]
        detail = v.get("error") or (f"exit {v['exit_code']}" if v["result"] == "failed" else v["result"])
        run["status"], run["reason"] = "failed", f"verification {v['result']} ({detail}): {v['command']}"
    else:
        run["status"] = "review" if run["changes"] else "ok"
    if run["changes"]:
        file_diffs = diffs.run_diff(root, run)
        run["stat"] = diffs.stat(file_diffs)
        run["risk"] = risk.assess(run, run["stat"], file_diffs)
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
            "pid": None, "verify": None, "stat": None, "risk": None, "notified": None, "summary": "",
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
        run["pid"] = None
        run["notified"] = notify.send(root, job, run)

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
                run["status"], run["finished"], run["pid"] = "interrupted", time.time(), None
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
