from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, detect, jobs, quota, recipes, review, runner, store
from .store import NightshiftError


def _print_results(results: list[dict]) -> None:
    if not results:
        print("nothing due")
    for res in results:
        if res["action"] == "skipped":
            print(f"job #{res['job']}: deferred - {res['reason']}")
        elif res["action"] == "would-run":
            print(f"job #{res['job']}: would run now")
        else:
            print("  " + review.run_line(res["run"]))
            if res["run"]["review"] == "pending":
                rid = res["run"]["id"]
                print(f"      keep: nightshift approve {rid}   undo: nightshift reject {rid}")


def _interrupted(results: list[dict]) -> bool:
    return any(r.get("run", {}).get("status") == "interrupted" for r in results)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nightshift",
        description="A local, quota-aware night shift for coding agents: queue tasks, let an unattended agent work, "
                    "review a morning brief, roll back exactly what you do not want.",
    )
    parser.add_argument("--root", type=Path, default=None, help="project folder (default: current folder or the nearest parent with .nightshift)")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_add = sub.add_parser("add", help="queue a task (or a ready-made recipe)")
    p_add.add_argument("task", nargs="?", default=None, help="what the agent should do (with --recipe: extra instructions)")
    p_add.add_argument("--recipe", default=None, metavar="NAME", help="start from a ready-made task, see `nightshift recipes`")
    p_add.add_argument("--scope", action="append", default=[], metavar="GLOB", help="the agent may only change files matching this (repeatable); other changes are reverted automatically")
    p_add.add_argument("--deny", action="append", default=[], metavar="GLOB", help="files the agent must never change (repeatable); .env, *.pem, *.key and ssh keys are always denied")
    p_add.add_argument("--agent", default=None, help="agent command; {prompt} is replaced by the task (default: $NIGHTSHIFT_AGENT or `claude -p --permission-mode acceptEdits {prompt}`)")
    when = p_add.add_mutually_exclusive_group()
    when.add_argument("--at", metavar="HH:MM", help="run once at the next HH:MM (local time)")
    when.add_argument("--daily", metavar="HH:MM", help="run every day at HH:MM (local time)")
    when.add_argument("--every", metavar="DURATION", help="run now, then every 30m / 6h / 1d")
    p_add.add_argument("--max-minutes", type=float, default=30.0, help="kill the agent after this long (default 30)")
    p_add.add_argument("--keep-on-fail", action="store_true", help="keep partial changes (for review) when the agent or the verification fails instead of rolling back")
    p_add.add_argument("--verify", default=None, metavar="CMD", help="command that must pass on the changes (e.g. \"python -m unittest\"); on failure everything is rolled back. Started without a shell. `auto` detects the project's test command")
    p_add.add_argument("--verify-minutes", type=float, default=10.0, help="kill the verification after this long (default 10)")
    p_add.add_argument("--notify", default=None, metavar="CMD", help="command to run when a run finishes; {title} and {message} are replaced (default: $NIGHTSHIFT_NOTIFY)")

    sub.add_parser("list", help="list queued jobs")
    p_rm = sub.add_parser("rm", help="remove a job")
    p_rm.add_argument("job_id", type=int)

    p_run = sub.add_parser("run", help="run due jobs once (use with cron / Task Scheduler) or keep watching")
    p_run.add_argument("--watch", action="store_true", help="keep running; check for due jobs every --interval seconds")
    p_run.add_argument("--interval", type=float, default=60.0, help="seconds between checks with --watch (default 60)")
    p_run.add_argument("--job", type=int, default=None, help="run this job now, even if it is not due")
    p_run.add_argument("--ignore-quota", action="store_true", help="run even if the plan limits are high")
    p_run.add_argument("--dry-run", action="store_true", help="show what would run or be deferred")

    sub.add_parser("recipes", help="list ready-made tasks for `add --recipe`")
    p_status_cmd = sub.add_parser("status", help="activity view: what is running now, what waits, what is next")
    p_status_cmd.add_argument("--json", action="store_true", help="machine-readable output")
    p_stop = sub.add_parser("stop", help="stop the running agent now (its changes are rolled back)")
    p_stop.add_argument("--run", type=int, default=None, help="run id (default: the running one)")

    p_brief = sub.add_parser("brief", help="what happened while you were away, what needs review")
    p_brief.add_argument("--peek", action="store_true", help="do not move the 'since last brief' marker")
    p_brief.add_argument("--json", action="store_true", help="machine-readable output")
    p_show = sub.add_parser("show", help="details of one run")
    p_show.add_argument("run_id", type=int)
    p_diff = sub.add_parser("diff", help="unified diff of what a run changed")
    p_diff.add_argument("run_id", type=int)
    p_diff.add_argument("--context", type=int, default=3, help="lines of context (default 3)")
    p_init = sub.add_parser("init", help="detect this project's test command and set up a verified nightly routine")
    p_init.add_argument("--yes", action="store_true", help="queue the suggested jobs (default: only show them)")
    p_init.add_argument("--tests-at", default="03:30", metavar="HH:MM", help="when the nightly tests job runs (default 03:30)")
    p_init.add_argument("--docs-at", default="04:30", metavar="HH:MM", help="when the nightly docs job runs (default 04:30)")
    p_serve = sub.add_parser("serve", help="local web dashboard: review queue with diffs, one-click approve / undo / stop")
    p_serve.add_argument("--port", type=int, default=0, help="port on 127.0.0.1 (default: any free port)")
    p_serve.add_argument("--open", action="store_true", help="open the dashboard in your browser")
    p_app = sub.add_parser("approve", help="keep the changes of a run")
    p_app.add_argument("run_id", type=int)
    p_app.add_argument("--commit", action="store_true", help="also git-commit exactly the files this run changed")
    p_app.add_argument("-m", "--message", default=None, help="commit message (default: built from the task, risk and the agent's summary)")
    p_rej = sub.add_parser("reject", help="roll back exactly what a run changed (never overwrites newer edits)")
    p_rej.add_argument("run_id", type=int)

    p_rule = sub.add_parser("rule", help="pinned rules injected into every agent prompt")
    rule_sub = p_rule.add_subparsers(dest="rule_command", required=True)
    p_radd = rule_sub.add_parser("add")
    p_radd.add_argument("text")
    rule_sub.add_parser("list")
    p_rrm = rule_sub.add_parser("rm")
    p_rrm.add_argument("number", type=int)

    sub.add_parser("snapshots", help="list snapshots (each run takes a before and an after snapshot)")
    p_restore = sub.add_parser("restore", help="restore a snapshot, e.g. the kept work of a failed run (takes a safety snapshot first)")
    p_restore.add_argument("snapshot_id")
    p_restore.add_argument("--clean", action="store_true", help="also delete files added after the snapshot")
    p_prune = sub.add_parser("prune", help="delete old snapshots (never those a pending review needs) and unused blobs")
    p_prune.add_argument("--keep", type=int, default=50, help="number of newest snapshots to keep (default 50)")

    p_status = sub.add_parser("statusline", help="Claude Code statusline command: records plan usage from stdin so runs can respect your limits")
    p_status.add_argument("--quiet", action="store_true", help="record only, print nothing (to chain with your own statusline)")
    return parser


def _resolve_verify(root: Path, spec: str | None) -> str | None:
    if spec != "auto":
        return spec
    found = detect.best_verify(root)
    if not found:
        raise NightshiftError("could not detect a test command here; pass --verify CMD")
    print(f"verify: {found['command']}  ({found['why']})")
    return found["command"]


def _init(root: Path, args: argparse.Namespace) -> None:
    found = detect.detect(root)
    print(f"project: {root}")
    if found:
        print("test command: " + found[0]["command"] + f"  ({found[0]['why']})")
        for other in found[1:]:
            print(f"  also found: {other['command']}  ({other['why']})")
    else:
        print("test command: none detected (jobs will run unverified unless you pass --verify CMD)")
    existing = {j.get("recipe") for j in jobs.list_jobs(root)}
    plan = []
    if "tests" not in existing and found:
        plan.append(("tests", found[0]["command"], args.tests_at))
    if "docs-sync" not in existing:
        plan.append(("docs-sync", None, args.docs_at))
    if not plan:
        print("nothing to add: the tests and docs-sync routines are already queued")
    for recipe, verify, at in plan:
        line = f"nightshift add --recipe {recipe}" + (f' --verify "{verify}"' if verify else "") + f" --daily {at}"
        if not args.yes:
            print("  would run: " + line)
            continue
        info = recipes.get(recipe)
        job = jobs.add_job(root, recipes.compose_task(recipe, None), scope=info["scope"], verify=verify, daily=at, recipe=recipe)
        print(f"  queued job #{job['id']}: {line}")
    print()
    if plan and not args.yes:
        print("run `nightshift init --yes` to queue these.")
    print("next:")
    print("  nightshift run --watch     keep checking for due jobs (or put `nightshift run` in cron)")
    print("  nightshift serve --open    the review dashboard")
    print("  nightshift statusline      record plan usage so runs respect your limits (see README)")


def _dispatch(root: Path, args: argparse.Namespace) -> int:
    cmd = args.command
    if cmd == "init":
        _init(root, args)
    elif cmd == "add":
        task, scope = args.task, args.scope
        if args.recipe:
            task = recipes.compose_task(args.recipe, args.task)
            scope = args.scope or recipes.get(args.recipe)["scope"]
        elif not task:
            raise NightshiftError("give a task, or --recipe NAME (see `nightshift recipes`)")
        job = jobs.add_job(root, task, scope=scope, deny=args.deny, agent=args.agent, at=args.at,
                           daily=args.daily, every=args.every, max_minutes=args.max_minutes, keep_on_fail=args.keep_on_fail,
                           verify=_resolve_verify(root, args.verify), verify_minutes=args.verify_minutes, notify=args.notify, recipe=args.recipe)
        print(f"job #{job['id']} queued")
        print(jobs.describe_job(job))
    elif cmd == "list":
        queue = jobs.list_jobs(root)
        print("\n".join(jobs.describe_job(j) for j in queue) if queue else "no jobs")
    elif cmd == "rm":
        print(f"removed job #{jobs.remove_job(root, args.job_id)['id']}")
    elif cmd == "run":
        kwargs = {"ignore_quota": args.ignore_quota, "dry_run": args.dry_run, "only": args.job}
        if args.watch and not args.dry_run:
            try:
                for results in runner.watch(root, interval=args.interval, **kwargs):
                    _print_results(results)
                    if _interrupted(results):
                        return 130
            except KeyboardInterrupt:
                return 130
            return 0
        results = runner.run_due(root, **kwargs)
        _print_results(results)
        if _interrupted(results):
            return 130
    elif cmd == "brief":
        print(review.brief_json(root, peek=args.peek) if args.json else review.brief(root, peek=args.peek))
    elif cmd == "show":
        print(review.show_run(root, args.run_id))
    elif cmd == "diff":
        print(review.diff_text(root, args.run_id, args.context))
    elif cmd == "serve":
        from . import web

        server, _ = web.make_server(root, args.port)
        link = web.url(server)
        print(f"nightshift dashboard: {link}")
        print("local only (127.0.0.1); the secret in the link is the password. Ctrl-C to stop.")
        if args.open:
            import webbrowser

            webbrowser.open(link)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
    elif cmd == "recipes":
        for name in recipes.names():
            r = recipes.get(name)
            print(f"{name:<15} {r['summary']}")
            print(f"{'':<15} default scope: {', '.join(r['scope']) if r['scope'] else '(none: pass --scope)'}")
    elif cmd == "status":
        print(review.status_json(root) if args.json else review.status_text(root))
    elif cmd == "stop":
        ids = runner.stop(root, args.run)
        print("stopping run " + ", ".join(f"#{i}" for i in ids) + "; it will be rolled back in a moment")
    elif cmd == "approve":
        run = review.approve_run(root, args.run_id, commit=args.commit, message=args.message)
        print(f"run #{run['id']} approved: changes kept" + (f" and committed as {run['commit']}" if run.get("commit") else ""))
    elif cmd == "reject":
        res = review.reject_run(root, args.run_id)
        print(f"run #{args.run_id} rolled back: {len(res['reverted'])} files restored")
        for rel in res["conflicts"]:
            print(f"  [kept, edited since the run] {rel}")
    elif cmd == "rule":
        if args.rule_command == "add":
            print(f"rule {jobs.add_rule(root, args.text)} added")
        elif args.rule_command == "list":
            rules = jobs.list_rules(root)
            print("\n".join(f"{i}. {r}" for i, r in enumerate(rules, 1)) if rules else "no rules")
        else:
            print(f"removed: {jobs.remove_rule(root, args.number)}")
    elif cmd == "snapshots":
        snaps = store.list_snapshots(root)
        print("\n".join(f"{s['id']}  {len(s['files']):>5} files  {s['label']}" for s in snaps) if snaps else "no snapshots")
    elif cmd == "restore":
        res = store.restore_snapshot(root, args.snapshot_id, clean=args.clean)
        print(f"restored: {len(res['restored'])} files, unchanged: {res['unchanged']}")
        print(f"safety snapshot before restore: {res['safety_snapshot']}")
        for rel in res["cleaned"]:
            print(f"  [deleted] {rel}")
        if res["new_since_snapshot"]:
            print("files added after the snapshot (not deleted; use --clean):")
            for rel in res["new_since_snapshot"]:
                print(f"  {rel}")
    elif cmd == "prune":
        res = store.prune_snapshots(root, args.keep, protect=review.protected_snapshots(root))
        print(f"kept: {res['kept']}, removed snapshots: {res['removed_snapshots']}, removed blobs: {res['removed_blobs']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    if args.command == "statusline":
        return quota.statusline(sys.stdin.read(), quiet=args.quiet)
    root = args.root.resolve() if args.root else store.find_root(Path.cwd())
    try:
        return _dispatch(root, args)
    except NightshiftError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
