"""The job queue and the pinned rules."""
from __future__ import annotations

import time

from . import state
from .store import NightshiftError
from .util import fmt_dur, fmt_time, next_occurrence, parse_clock, parse_duration, short


def add_job(
    root,
    task: str,
    scope: list[str] | None = None,
    deny: list[str] | None = None,
    agent: str | list[str] | None = None,
    at: str | None = None,
    daily: str | None = None,
    every: str | None = None,
    max_minutes: float = 30.0,
    keep_on_fail: bool = False,
    verify: str | list[str] | None = None,
    verify_minutes: float = 10.0,
    notify: str | list[str] | None = None,
    recipe: str | None = None,
    now: float | None = None,
) -> dict:
    task = (task or "").strip()
    if not task:
        raise NightshiftError("task cannot be empty")
    if sum(x is not None for x in (at, daily, every)) > 1:
        raise NightshiftError("use only one of --at, --daily, --every")
    if max_minutes <= 0 or verify_minutes <= 0:
        raise NightshiftError("--max-minutes and --verify-minutes must be positive")
    now = time.time() if now is None else now
    kind, clock, every_seconds, next_run = "once", None, None, now
    if at is not None:
        kind, clock = "at", at.strip()
        next_run = next_occurrence(*parse_clock(clock), now)
    elif daily is not None:
        kind, clock = "daily", daily.strip()
        next_run = next_occurrence(*parse_clock(clock), now)
    elif every is not None:
        kind, every_seconds = "every", parse_duration(every)

    def fn(data: dict) -> dict:
        job = {
            "id": data["next_job"], "task": task, "scope": list(scope or []), "deny": list(deny or []),
            "agent": agent, "kind": kind, "clock": clock, "every_seconds": every_seconds,
            "next_run": next_run, "enabled": True, "max_minutes": max_minutes, "keep_on_fail": keep_on_fail,
            "verify": verify, "verify_minutes": verify_minutes, "notify": notify, "recipe": recipe,
            "created": now, "deferred": None, "last_run": None,
        }
        data["next_job"] += 1
        data["jobs"].append(job)
        return job

    return state.update(root, fn)


def list_jobs(root) -> list[dict]:
    return state.load(root)["jobs"]


def remove_job(root, job_id: int) -> dict:
    def fn(data: dict) -> dict:
        job = state.get(data["jobs"], job_id, "job")
        data["jobs"] = [j for j in data["jobs"] if j["id"] != job_id]
        return job

    return state.update(root, fn)


def advance(job: dict, finished: float) -> None:
    """Schedule the next run after one finished (recurring jobs), or retire the job (one-shot jobs)."""
    if job["kind"] == "every":
        job["next_run"] = finished + job["every_seconds"]
    elif job["kind"] == "daily":
        job["next_run"] = next_occurrence(*parse_clock(job["clock"]), finished)
    else:
        job["enabled"] = False
        job["next_run"] = None


def describe_job(job: dict) -> str:
    sched = {"once": "once, at the next run", "at": f"once at {job['clock']}", "daily": f"daily {job['clock']}",
             "every": f"every {fmt_dur(job['every_seconds'] or 0)}"}[job["kind"]]
    status = "active" if job["enabled"] else "done"
    extra = f" | scope: {', '.join(job['scope'])}" if job["scope"] else ""
    extra += f" | deny: {', '.join(job['deny'])}" if job["deny"] else ""
    if job.get("verify"):
        extra += f" | verify: {job['verify'] if isinstance(job['verify'], str) else ' '.join(job['verify'])}"
    if job.get("recipe"):
        extra += f" | recipe: {job['recipe']}"
    nxt = f" | next: {fmt_time(job['next_run'])}" if job["enabled"] else ""
    deferred = f" | deferred: {job['deferred']}" if job.get("deferred") else ""
    return f"#{job['id']} [{status}] {sched}{nxt}{extra}{deferred}\n      {short(job['task'], 100)}"


# --------------------------------------------------------------------------- pinned rules

def add_rule(root, text: str) -> int:
    text = text.strip()
    if not text:
        raise NightshiftError("rule cannot be empty")

    def fn(data: dict) -> int:
        data["rules"].append(text)
        return len(data["rules"])

    return state.update(root, fn)


def list_rules(root) -> list[str]:
    return state.load(root)["rules"]


def remove_rule(root, number: int) -> str:
    def fn(data: dict) -> str:
        if not 1 <= number <= len(data["rules"]):
            raise NightshiftError(f"invalid rule number: {number}")
        return data["rules"].pop(number - 1)

    return state.update(root, fn)
