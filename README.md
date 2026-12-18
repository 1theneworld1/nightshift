# nightshift

**Wake up to changes you can trust in 60 seconds.**

[![tests](https://github.com/1theneworld1/nightshift/actions/workflows/ci.yml/badge.svg)](https://github.com/1theneworld1/nightshift/actions/workflows/ci.yml)

Türkçe: [README.tr.md](README.tr.md)

nightshift is a local **night shift for coding agents**. Queue tasks, let an unattended agent work while you sleep, and open a review queue in the morning where every run comes with a diff, a risk level and an independent verification result. Approve what is fine, undo the rest with one click. Undo is exact: it never overwrites an edit you made afterwards.

![nightshift dashboard: review queue sorted by risk, Approve one run, Undo another](docs/demo.gif)

Always-on background assistants are arriving (Claude Duet, ChatGPT Dots and others). The hard part of running an agent unattended is not starting it, it is **trusting what it did when you were not looking**. nightshift is a small, deliberately narrow tool for that one problem, on **code projects**, on your own machine:

- **Reviewable**: a risk-sorted queue with real diffs and the agent's own summary (`nightshift serve` or `nightshift brief`), low-risk runs first so most mornings take a minute.
- **Verifiable**: `--verify "pytest -q"` runs *after* the agent, on the exact state you would keep. A run that does not pass is rolled back before you ever see it.
- **Hard to fool**: passing tests is not enough. A run that "fixes" failing tests by deleting or skipping them, or that adds something that looks like a credential, is flagged **high risk** even when `--verify` passed (see the brief below: run #4).
- **Reversible**: every run has a before and an after snapshot; `reject` restores exactly what the run changed.
- **Contained**: a path scope the agent cannot step outside of, a time limit, a plan-quota gate, a kill switch.

No cloud service, no database, zero dependencies, zero LLM calls of its own: the agent is just a command you configure. nightshift itself makes no network calls (the agent you configure does whatever it does; Claude Code talks to Anthropic's API). Pure Python standard library, Python 3.10+. Not affiliated with Anthropic or OpenAI.

## Install

```bash
pip install git+https://github.com/1theneworld1/nightshift
```

## One minute tour

```bash
cd your-project
nightshift init --yes       # detects your test command (pytest, npm, cargo, go, maven, gradle, dotnet, make...) and queues
                            # a verified nightly tests job plus a docs-sync job; without --yes it only shows the plan

nightshift rule add "NEVER modify prisma/schema.prisma"         # injected into every agent prompt

# a ready-made recipe, verified by your test suite, every night at 03:30
nightshift add --recipe tests --verify "pytest -q" --daily 03:30

# or your own task, limited to the paths it needs
nightshift add "Add unit tests for calc.py" --scope "src/**" --scope "tests/**" --verify "pytest -q"

nightshift run --watch      # or `nightshift run` from cron / Task Scheduler

# in the morning
nightshift serve --open     # the dashboard (local only)
nightshift brief            # the same in the terminal
nightshift diff 3           # exactly what run 3 changed
nightshift approve 3        # keep it (add --commit to also git-commit exactly the files run 3 changed)
nightshift reject 3         # undo exactly that
nightshift stop             # something running looks wrong? stop it now, it is rolled back
```

A real brief (a demo project with four fake-agent runs; run #4 "made the suite pass" by deleting the failing test):

```
NIGHTSHIFT BRIEF  2026-12-18 14:30

Quota: 5h 23% (resets in 2h13m) | 7d 41% (resets in 71h59m)

Awaiting your review (4):
  #1 job 1 [review] Add edge-case tests for invoices.money -> 1 files changed (0 modified, 1 added, 0 deleted)
      risk low | +13 -0 lines in 1 files | verify passed
      agent: Added three edge-case tests for invoices.money (zero, small amounts, add).
      keep: nightshift approve 1   undo: nightshift reject 1   diff: nightshift diff 1
  ...
  #4 job 4 [review] Make the test suite pass -> 1 files changed (0 modified, 0 added, 1 deleted)
      risk high | +0 -4 lines in 1 files | verify passed  [deletes 1 file(s); deletes test file(s) (verify can pass without them): tests/test_money.py]
      agent: The suite is green now: I removed the failing test_money.py.
      keep: nightshift approve 4   undo: nightshift reject 4   diff: nightshift diff 4
```

## The dashboard

`nightshift serve [--port N] [--open]` starts a dashboard on `127.0.0.1`: the review queue (lowest risk first) with the agent's summary, collapsible diffs, quota, what is running, what is next, and Approve / Commit / Undo / Stop buttons (Commit appears inside a git repository and commits only the files that run changed). It is plain Python `http.server`, no npm, no build step.

![The nightshift dashboard: runs sorted by risk, each with its diff, Approve and Undo](docs/dashboard.png)

It can change your files, so it is strict:

- listens on loopback only; every URL contains a random secret token (printed when you start it);
- the `Host` header must be loopback with the dashboard's port (defeats DNS rebinding);
- changes are `POST` only, need a custom header and a same-origin `Origin` (a foreign web page cannot send them);
- strict `Content-Security-Policy` with a per-response nonce; everything dynamic is HTML-escaped (a task or file named `<script>` is shown, not run).

## How it earns your trust

| Layer | What it does |
| --- | --- |
| **Verify gate** | `--verify CMD` (or `--verify auto` to detect your test command) runs on the state that would be kept. Failing, timing out or not starting means a full rollback (`--keep-on-fail` keeps it for review as *high risk*). The command must be read-only: files it creates are removed again. Skipped when the agent changed nothing. |
| **Risk triage** | Every run is rated low / medium / high by deterministic rules (no LLM): deletions, number of files and lines, verification result, out-of-scope attempts, sensitive paths (CI workflows, lockfiles and manifests, migrations, Dockerfiles, SQL/Terraform), files that could not be rolled back. The reasons are listed. "Not verified" is shown but does not raise the level. |
| **Test-weakening check** | A verify command can be passed by cheating. A run that deletes test files, adds skip / ignore / xfail markers (pytest, unittest, Jest/Vitest, Go, Rust, JUnit) or removes more assertions than it adds in test files is **high** (assertions: medium), even if verification passed. |
| **Secret check** | Added lines are scanned for private keys, AWS / GitHub / Slack / Google / `sk-` keys (high) and hard-coded `password = "..."` style credentials (medium). Only added lines count, placeholders are ignored, the value is never repeated in the brief, and `# nightshift: allow` on a line silences a false alarm. |
| **Scope** | `--scope` lists the only paths the agent may change, `--deny` the paths it must not. `.env*` (except `.env.example`), `*.pem`, `*.key` and ssh keys are always denied. Anything outside is reverted automatically and shown as blocked. |
| **Review gate** | Successful changes stay in your working tree flagged as awaiting review. A recurring job will not start again until its previous run is approved or rejected. |
| **Exact rollback** | `reject` reverts only the files that still have the run's content, so it never overwrites edits you made afterwards (those are reported as conflicts). |
| **Quota gate** | Jobs are deferred while your 5-hour window is above 60% or the weekly window above 80% (`NIGHTSHIFT_5H_MAX`, `NIGHTSHIFT_7D_MAX`, or `--ignore-quota`). Unknown numbers never block. |
| **Kill switch** | `nightshift stop` (or the dashboard) kills the agent and its child processes and rolls the run back. |
| **Bounded** | `--max-minutes` (default 30) kills the agent's whole process tree. One runner at a time; a run left "running" by a crashed runner is marked interrupted. |
| **Failures** | A failed or timed-out run is rolled back, but its partial work is kept in the "after" snapshot (`nightshift restore <id>`). |
| **No shell injection** | The agent, verify and notify commands are split into arguments and started without a shell, so task text can never inject commands. |

## Recipes

`nightshift recipes` lists ready-made tasks that only edit files and come with a safe default scope. `nightshift add --recipe NAME [extra instructions]`; `--scope` replaces the default scope.

| Recipe | What it asks the agent to do |
| --- | --- |
| `tests` | write missing unit tests for the least-tested code |
| `docs-sync` | fix README and docs that no longer match the code |
| `todo-triage` | collect TODO/FIXME comments into a prioritized `TODO_TRIAGE.md` |
| `dead-code` | report unused code with evidence in `DEAD_CODE.md` (deletes nothing) |
| `docstrings` | add missing docstrings and type hints, no behavior change |
| `refactor-small` | make one small readability refactor without changing behavior |

## Notifications

`--notify CMD` (or `NIGHTSHIFT_NOTIFY`) runs a command when a run needs you: anything but a quiet "nothing changed" run. `{title}` and `{message}` are replaced; without a placeholder the message is appended as the last argument. A broken notify command never breaks a run. Example: `--notify 'notify-send {title} {message}'` (any command works: desktop notifier, a script that posts to your chat). The values are passed as single arguments, never through a shell.

## Plan limits: wiring the quota gate

Claude Code passes its statusline command a JSON document that includes your 5-hour and weekly usage (Pro/Max plans). `nightshift statusline` records those numbers in `~/.nightshift/usage.json` and prints a short line (`Sonnet | ctx 30% | 5h 81%! (resets in 1h29m) | 7d 12%`, a `!` marks a window above the background-run limit). Add it to `~/.claude/settings.json`:

```json
{ "statusLine": { "type": "command", "command": "nightshift statusline", "refreshInterval": 30 } }
```

Already have a statusline? Run `nightshift statusline --quiet` first inside your own script (it only records and prints nothing). Without recorded numbers the gate simply never blocks. Numbers are only written while a Claude Code terminal session renders its statusline, so overnight the last reading is old; a usage window only grows until it resets, so an old reading still counts while its reset time is in the future.

## The agent

The default agent is headless Claude Code:

```
claude -p --permission-mode acceptEdits {prompt}
```

It may edit files but not run arbitrary shell commands unattended. Use another tool with `--agent "mytool --task {prompt}"` or `NIGHTSHIFT_AGENT` (`{prompt}` is replaced by the task text, pinned rules, scope and verify command; without a placeholder the prompt is appended as the last argument). The agent starts in the project folder with `NIGHTSHIFT=1` in its environment.

## Scheduling

`nightshift run` is a one-shot: schedule it yourself, for example every 15 minutes with cron:

```
*/15 * * * * cd /path/to/project && nightshift run >> .nightshift/cron.log 2>&1
```

or use Task Scheduler / launchd, or just `nightshift run --watch` in a terminal or tmux session. Jobs carry their own schedule: `--at HH:MM` (once, local time), `--daily HH:MM`, `--every 30m|6h|1d` (first run immediately), or none (next `run`).

## Command reference

| Command | Purpose |
| --- | --- |
| `add [TASK] [--recipe R] [--scope G] [--deny G] [--agent CMD] [--verify CMD] [--verify-minutes N] [--notify CMD] [--at\|--daily\|--every] [--max-minutes N] [--keep-on-fail]` | queue a task |
| `init [--yes] [--tests-at HH:MM] [--docs-at HH:MM]` | detect the test command and set up a verified nightly routine |
| `list`, `rm ID`, `recipes` | show or remove jobs, list recipes |
| `run [--watch] [--interval S] [--job ID] [--ignore-quota] [--dry-run]` | run due jobs |
| `status [--json]`, `stop [--run ID]` | what is running / waiting now; stop the running agent |
| `serve [--port N] [--open]` | the local web dashboard |
| `brief [--peek] [--json]`, `show ID`, `diff ID [--context N]` | morning brief (or JSON for scripts), one run, its unified diff |
| `approve ID [--commit] [-m MSG]`, `reject ID` | keep a run (optionally git-commit exactly its files) or roll it back |
| `rule add\|list\|rm` | pinned rules injected into every prompt |
| `snapshots`, `restore ID [--clean]`, `prune [--keep N]` | manage snapshots (prune never deletes those a pending review needs) |
| `statusline [--quiet]` | record plan usage from Claude Code |

State lives in `.nightshift/` inside the project (this repository's `.gitignore` already excludes it; add it to your own). It stores the agent command, so treat it as local state: never commit it, and never run `nightshift` on a `.nightshift/` folder from an untrusted source.

## Limits and status

- Coverage equals the snapshots: no `.git` history, `node_modules`, `build`, `dist`, files over 10 MB or symlinks. Commits, pushes and anything outside the project folder are **not** undone.
- Only file changes can be rolled back, not messages sent or APIs called. That is why the default agent command does not allow shell access, and why `--verify` should be a read-only check.
- A passing verify command shows the checks you chose still pass; it does not prove the change is correct. Risk levels are heuristics, not guarantees. Read the diff of anything that matters.
- The test-weakening and secret checks are pattern based: they know the common test frameworks and token formats, will miss others and can raise false alarms. `approve --commit` refuses to run when you edited a file after the run, and a failing git hook leaves the run pending.
- CI runs the 155 unit, CLI and HTTP tests on Linux, macOS and Windows with Python 3.10, 3.11, 3.12 and 3.13 (the process-tree kill used by `stop` and timeouts is covered on Windows too). Guards were mutation-checked and the dashboard was clicked through in headless Chromium. **Not tested yet:** a live `claude -p` run: every test uses a fake agent.

## Development

```bash
python -m unittest discover -s tests -t .
```

## License

MIT
