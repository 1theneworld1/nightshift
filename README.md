# nightshift

Türkçe: [README.tr.md](README.tr.md)

A local, quota-aware **night shift** for coding agents. Queue tasks, let an unattended agent work while you are away, and come back to a deterministic morning brief. Nothing leaves your machine, background work respects your plan limits, and every change can be rolled back exactly.

Inspired by proactive background agents such as Claude Duet. nightshift is not affiliated with Anthropic and does not replace them: it is a small, local tool for **code projects**, with the guard rails those agents lack on your own files.

No cloud service, no database, zero dependencies, zero LLM calls of its own (the agent is just a command you configure). Pure Python standard library, Python 3.10+.

## Install

```bash
pip install git+https://github.com/1theneworld1/nightshift
```

## Quick start

```bash
cd your-project
nightshift rule add "NEVER modify prisma/schema.prisma"          # injected into every agent prompt
nightshift add "Add unit tests for calc.py" --scope "src/**" --scope "tests/**" --daily 03:30
nightshift add "Triage TODO comments into issues.md" --scope issues.md --every 6h --max-minutes 20
nightshift list

nightshift run              # run what is due, once (put this in cron / Task Scheduler)
nightshift run --watch      # or keep checking every 60 s

nightshift brief            # the morning brief
nightshift show 3           # one run: files changed, log, blocked changes
nightshift approve 3        # keep the changes
nightshift reject 3         # roll back exactly what run 3 changed
```

A brief looks like this:

```
NIGHTSHIFT BRIEF  2026-12-18 13:19

Quota: 5h 15% (resets in 2h29m) | 7d 12% (resets in 83h19m)

Awaiting your review (1):
  #1 job 1 [review] Add unit tests for calc.py -> 1 files changed (0 modified, 1 added, 0 deleted) (0s)
      ! 2 out-of-scope change(s) were blocked
      keep: nightshift approve 1   undo: nightshift reject 1   details: nightshift show 1

Since the last brief (0 run(s)):
  nothing new

Jobs (1 active):
  #1 next 2026-12-18 19:19 - Add unit tests for calc.py

Repo: branch main, 2 uncommitted change(s)
```

## How it keeps you safe

| Guard | What it does |
| --- | --- |
| **Quota gate** | Before each job it reads your plan usage and defers the job while the 5-hour window is above 60% or the weekly window above 80% (`NIGHTSHIFT_5H_MAX`, `NIGHTSHIFT_7D_MAX`, or `--ignore-quota`). A usage window only grows until it resets, so an old reading still counts while its reset time is in the future. Unknown numbers never block. |
| **Scope** | `--scope` lists the only paths the agent may change, `--deny` the paths it must not. `.env*` (except `.env.example`), `*.pem`, `*.key` and ssh keys are always denied. Any change outside the scope is reverted automatically and shown as blocked in the brief. |
| **Review gate** | Successful changes stay in your working tree, flagged as awaiting review. A recurring job will not start again until its previous run is approved or rejected. |
| **Exact rollback** | Every run has a before and an after snapshot. `reject` reverts only the files that still have the run's content, so it never overwrites edits you made afterwards (those are reported as conflicts). |
| **Failures** | A failed or timed-out run is rolled back automatically, but its partial work is kept in the "after" snapshot (`nightshift restore <id>`). `--keep-on-fail` leaves it in the tree for review instead. |
| **Bounded** | `--max-minutes` (default 30) kills the agent and its child processes. One runner at a time (lock file); a run left "running" by a crashed runner is marked interrupted. |
| **No shell injection** | The agent command is split into arguments and started without a shell, so task text can never inject commands. |

## Plan limits: wiring the quota gate

Claude Code passes its statusline command a JSON document that includes your 5-hour and weekly usage (Pro/Max plans). `nightshift statusline` records those numbers in `~/.nightshift/usage.json` and prints a short line (`Sonnet | ctx 30% | 5h 81%! (resets in 1h29m) | 7d 12%`, a `!` marks a window above the background-run limit). Add it to `~/.claude/settings.json`:

```json
{ "statusLine": { "type": "command", "command": "nightshift statusline", "refreshInterval": 30 } }
```

Already have a statusline? Run `nightshift statusline --quiet` first inside your own script (it only records and prints nothing). Without recorded numbers the gate simply never blocks.

Numbers are written only while a Claude Code terminal session renders its statusline, so overnight the last reading is old; that is why a still-valid reset time makes an old reading count.

## The agent

The default agent is headless Claude Code:

```
claude -p --permission-mode acceptEdits {prompt}
```

It may edit files but not run arbitrary shell commands unattended. Use another tool with `--agent "mytool --task {prompt}"` or `NIGHTSHIFT_AGENT` (`{prompt}` is replaced by the task text, rules and scope; without a placeholder the prompt is appended as the last argument). The agent starts in the project folder with `NIGHTSHIFT=1` in its environment.

## Scheduling

`nightshift run` is a one-shot: schedule it yourself, for example every 15 minutes with cron:

```
*/15 * * * * cd /path/to/project && nightshift run >> .nightshift/cron.log 2>&1
```

or use Task Scheduler / launchd, or just `nightshift run --watch` in a terminal or tmux session. Jobs carry their own schedule: `--at HH:MM` (once, local time), `--daily HH:MM`, `--every 30m|6h|1d` (first run immediately), or none (next `run`).

## Command reference

| Command | Purpose |
| --- | --- |
| `add TASK [--scope G] [--deny G] [--agent CMD] [--at\|--daily\|--every] [--max-minutes N] [--keep-on-fail]` | queue a task |
| `list`, `rm ID` | show or remove jobs |
| `run [--watch] [--interval S] [--job ID] [--ignore-quota] [--dry-run]` | run due jobs |
| `brief [--peek]`, `show ID` | morning brief, one run in detail |
| `approve ID`, `reject ID` | keep or roll back a run |
| `rule add\|list\|rm` | pinned rules injected into every prompt |
| `snapshots`, `restore ID [--clean]`, `prune [--keep N]` | manage snapshots (prune never deletes those a pending review needs) |
| `statusline [--quiet]` | record plan usage from Claude Code |

State lives in `.nightshift/` inside the project (this repository's `.gitignore` already excludes it; add it to your own). It stores the agent command, so treat it as local state: never commit it, and never run `nightshift` on a `.nightshift/` folder from an untrusted source.

## Limits and status

- Coverage equals the snapshots: no `.git` history, `node_modules`, `build`, `dist`, files over 10 MB or symlinks. Commits, pushes and anything outside the project folder are **not** undone.
- Only file changes can be rolled back, not messages sent or APIs called. That is why the default agent command does not allow shell access.
- Tested with a fake agent on Linux (60 unit and CLI tests on Python 3.11, 3.12 and 3.13, mutation-checked guards). **Not tested yet:** a live `claude -p` run, Windows (including the `taskkill` process-tree kill) and Python 3.10.

## Development

```bash
python -m unittest discover -s tests -t .
```

## License

MIT
