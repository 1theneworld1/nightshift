import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from nightshift import jobs, quota, review, runner, scope, state, store, util
from nightshift.cli import main
from nightshift.store import NightshiftError
from tests.helpers import BaseTestCase


def agent(code: str) -> list[str]:
    """A fake agent: `python -c <code> <prompt>`; runs with the project as cwd."""
    return [sys.executable, "-c", code, "{prompt}"]


MODIFY = (
    "import pathlib; pathlib.Path('src').mkdir(exist_ok=True); pathlib.Path('src/new.py').write_text('x'); "
    "pathlib.Path('a.txt').write_text('changed'); pathlib.Path('gone.txt').unlink()"
)
NOOP = "pass"


class ShiftTestCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self._home = tempfile.TemporaryDirectory()
        self.home = Path(self._home.name)
        patcher = mock.patch.dict(os.environ, {"NIGHTSHIFT_HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("NIGHTSHIFT_AGENT", "NIGHTSHIFT_5H_MAX", "NIGHTSHIFT_7D_MAX"):
            os.environ.pop(name, None)
        self.write("a.txt", "orig")
        self.write("gone.txt", "bye")

    def tearDown(self):
        self._home.cleanup()
        super().tearDown()

    def run_job(self, code, **kwargs):
        job = jobs.add_job(self.root, "refactor things", agent=agent(code), **kwargs)
        results = runner.run_due(self.root)
        self.assertEqual(len(results), 1)
        return job, results[0]

    def write_usage(self, **fields):
        data = {"ts": time.time(), **fields}
        (self.home / "usage.json").write_text(json.dumps(data), encoding="utf-8")


class ParsingTests(unittest.TestCase):
    def test_parse_duration(self):
        self.assertEqual(util.parse_duration("30m"), 1800)
        self.assertEqual(util.parse_duration("6h"), 21600)
        self.assertEqual(util.parse_duration("1d"), 86400)
        for bad in ("abc", "0m", "10", "5x", ""):
            with self.assertRaises(NightshiftError):
                util.parse_duration(bad)

    def test_parse_clock(self):
        self.assertEqual(util.parse_clock("06:30"), (6, 30))
        self.assertEqual(util.parse_clock("7:05"), (7, 5))
        for bad in ("24:00", "12:60", "noon", "1230"):
            with self.assertRaises(NightshiftError):
                util.parse_clock(bad)

    def test_next_occurrence_is_always_in_the_future(self):
        now = datetime(2026, 12, 18, 10, 0).timestamp()
        self.assertEqual(util.next_occurrence(11, 30, now), datetime(2026, 12, 18, 11, 30).timestamp())
        self.assertEqual(util.next_occurrence(9, 0, now), datetime(2026, 12, 19, 9, 0).timestamp())
        self.assertEqual(util.next_occurrence(10, 0, now), datetime(2026, 12, 19, 10, 0).timestamp())

    def test_scope_and_deny_rules(self):
        allowed = scope.is_allowed
        self.assertTrue(allowed("src/a/b.py", ["src/**"], []))
        self.assertFalse(allowed("docs/x.md", ["src/**"], []))
        self.assertTrue(allowed("x/y.py", ["*.py"], []))
        self.assertFalse(allowed("x/app.py", ["app.py"], []))  # scope matches the full path, not the basename
        self.assertTrue(allowed("src/app.py", ["src"], []))  # a bare directory name covers its content
        self.assertFalse(allowed("migrations/001.sql", [], ["migrations/"]))
        self.assertFalse(allowed("db/migrations/001.sql", [], ["migrations/"]))  # deny matches at any depth
        self.assertFalse(allowed(".env", [], []))  # secrets are always denied
        self.assertFalse(allowed("config/.env.production", [], []))
        self.assertFalse(allowed("certs/server.pem", [], []))
        self.assertTrue(allowed(".env.example", [], []))
        self.assertFalse(allowed(".env", ["**"], []))


class JobTests(ShiftTestCase):
    def test_add_list_remove(self):
        job = jobs.add_job(self.root, "  fix flaky test  ", scope=["tests/**"], daily="06:30")
        self.assertEqual(job["task"], "fix flaky test")
        self.assertEqual(jobs.list_jobs(self.root)[0]["clock"], "06:30")
        self.assertIn("daily 06:30", jobs.describe_job(job))
        jobs.remove_job(self.root, job["id"])
        self.assertEqual(jobs.list_jobs(self.root), [])
        with self.assertRaises(NightshiftError):
            jobs.remove_job(self.root, job["id"])

    def test_add_job_validation(self):
        with self.assertRaises(NightshiftError):
            jobs.add_job(self.root, "   ")
        with self.assertRaises(NightshiftError):
            jobs.add_job(self.root, "x", at="06:00", daily="07:00")
        with self.assertRaises(NightshiftError):
            jobs.add_job(self.root, "x", max_minutes=0)
        with self.assertRaises(NightshiftError):
            jobs.add_job(self.root, "x", every="soon")

    def test_one_shot_job_is_done_after_it_runs(self):
        job, res = self.run_job(NOOP)
        self.assertEqual(res["run"]["status"], "ok")
        self.assertFalse(jobs.list_jobs(self.root)[0]["enabled"])
        self.assertEqual(runner.run_due(self.root), [])

    def test_recurring_job_is_rescheduled_after_the_run_finishes(self):
        job, res = self.run_job(NOOP, every="2h")
        after = jobs.list_jobs(self.root)[0]
        self.assertTrue(after["enabled"])
        self.assertAlmostEqual(after["next_run"], res["run"]["finished"] + 7200, delta=1)

    def test_future_jobs_are_not_due(self):
        jobs.add_job(self.root, "later", agent=agent(NOOP), daily="03:00", now=datetime(2026, 12, 18, 10, 0).timestamp())
        self.assertEqual(runner.run_due(self.root, now=datetime(2026, 12, 18, 12, 0).timestamp()), [])
        due = runner.run_due(self.root, now=datetime(2026, 12, 19, 3, 5).timestamp())
        self.assertEqual(due[0]["run"]["status"], "ok")

    def test_force_run_a_specific_job(self):
        job, _ = self.run_job(NOOP)
        res = runner.run_due(self.root, only=job["id"])
        self.assertEqual(res[0]["action"], "ran")
        with self.assertRaises(NightshiftError):
            runner.run_due(self.root, only=999)

    def test_corrupt_state_is_reported_not_overwritten(self):
        (self.root / ".nightshift").mkdir(parents=True)
        path = self.root / ".nightshift" / "state.json"
        path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(NightshiftError):
            jobs.add_job(self.root, "x")
        self.assertEqual(path.read_text(encoding="utf-8"), "{broken")


class RunTests(ShiftTestCase):
    def test_successful_run_is_held_for_review(self):
        _, res = self.run_job(MODIFY)
        run = res["run"]
        self.assertEqual(run["status"], "review")
        self.assertEqual(run["review"], "pending")
        self.assertEqual(store.change_counts(run["changes"]), {"modified": 1, "added": 1, "deleted": 1})
        self.assertEqual(self.read("a.txt"), "changed")  # work stays in place until you decide
        self.assertTrue(Path(run["log"]).is_file())
        self.assertIn("Awaiting your review (1)", review.brief(self.root, peek=True))

    def test_reject_restores_modified_added_and_deleted_files(self):
        _, res = self.run_job(MODIFY)
        out = review.reject_run(self.root, res["run"]["id"])
        self.assertEqual(out["conflicts"], [])
        self.assertEqual(self.read("a.txt"), "orig")
        self.assertEqual(self.read("gone.txt"), "bye")
        self.assertFalse((self.root / "src").exists())  # emptied parent folder is removed too
        self.assertEqual(review.show_run(self.root, res["run"]["id"]).count("[conflict]"), 0)

    def test_reject_never_overwrites_newer_human_edits(self):
        _, res = self.run_job(MODIFY)
        self.write("a.txt", "my own edit")
        out = review.reject_run(self.root, res["run"]["id"])
        self.assertEqual(out["conflicts"], ["a.txt"])
        self.assertEqual(self.read("a.txt"), "my own edit")
        self.assertEqual(self.read("gone.txt"), "bye")
        self.assertIn("[conflict] a.txt", review.show_run(self.root, res["run"]["id"]))

    def test_approve_keeps_changes_and_cannot_be_repeated(self):
        _, res = self.run_job(MODIFY)
        rid = res["run"]["id"]
        review.approve_run(self.root, rid)
        self.assertEqual(self.read("a.txt"), "changed")
        with self.assertRaises(NightshiftError):
            review.approve_run(self.root, rid)
        review.reject_run(self.root, rid)  # changing your mind later still works
        self.assertEqual(self.read("a.txt"), "orig")
        with self.assertRaises(NightshiftError):
            review.reject_run(self.root, rid)

    def test_out_of_scope_changes_are_reverted_automatically(self):
        code = (
            "import pathlib; pathlib.Path('src').mkdir(exist_ok=True); pathlib.Path('src/ok.py').write_text('1'); "
            "pathlib.Path('docs').mkdir(exist_ok=True); pathlib.Path('docs/bad.md').write_text('2'); "
            "pathlib.Path('a.txt').write_text('sneaky')"
        )
        _, res = self.run_job(code, scope=["src/**"])
        run = res["run"]
        self.assertEqual(run["status"], "review")
        self.assertEqual(sorted(run["violations"]), ["a.txt", "docs/bad.md"])
        self.assertEqual(list(run["changes"]), ["src/ok.py"])
        self.assertEqual(self.read("a.txt"), "orig")
        self.assertFalse((self.root / "docs" / "bad.md").exists())
        self.assertEqual(self.read("src/ok.py"), "1")
        self.assertIn("out-of-scope", review.brief(self.root, peek=True))

    def test_secret_files_are_always_protected(self):
        code = "import pathlib; pathlib.Path('.env').write_text('TOKEN=1'); pathlib.Path('keep.txt').write_text('k')"
        _, res = self.run_job(code)
        self.assertFalse((self.root / ".env").exists())
        self.assertEqual(res["run"]["violations"], [".env"])
        self.assertEqual(list(res["run"]["changes"]), ["keep.txt"])

    def test_extra_deny_globs(self):
        code = "import pathlib; pathlib.Path('schema.prisma').write_text('x')"
        _, res = self.run_job(code, deny=["*.prisma"])
        self.assertFalse((self.root / "schema.prisma").exists())
        self.assertEqual(res["run"]["status"], "ok")

    def test_failed_agent_is_rolled_back_but_its_work_is_kept_in_a_snapshot(self):
        code = "import pathlib,sys; pathlib.Path('a.txt').write_text('partial'); sys.exit(3)"
        _, res = self.run_job(code)
        run = res["run"]
        self.assertEqual((run["status"], run["exit_code"]), ("failed", 3))
        self.assertIn("code 3", run["reason"])
        self.assertIsNone(run["review"])
        self.assertEqual(self.read("a.txt"), "orig")
        post = [s for s in store.list_snapshots(self.root) if s["id"] == run["post_snapshot"]][0]
        self.assertEqual(post["files"]["a.txt"], hashlib.sha256(b"partial").hexdigest())
        store.restore_snapshot(self.root, post["id"])
        self.assertEqual(self.read("a.txt"), "partial")

    def test_keep_on_fail_leaves_partial_work_for_review(self):
        code = "import pathlib,sys; pathlib.Path('a.txt').write_text('partial'); sys.exit(1)"
        _, res = self.run_job(code, keep_on_fail=True)
        self.assertEqual(res["run"]["status"], "failed")
        self.assertEqual(res["run"]["review"], "pending")
        self.assertEqual(self.read("a.txt"), "partial")

    def test_timeout_kills_the_agent_and_rolls_back(self):
        code = "import pathlib,time; pathlib.Path('a.txt').write_text('partial'); time.sleep(60)"
        started = time.time()
        _, res = self.run_job(code, max_minutes=0.03)
        self.assertLess(time.time() - started, 30)
        self.assertEqual(res["run"]["status"], "timeout")
        self.assertEqual(self.read("a.txt"), "orig")

    def test_missing_agent_fails_the_run_without_crashing(self):
        job = jobs.add_job(self.root, "x", agent=["definitely-not-a-real-binary-xyz", "{prompt}"])
        res = runner.run_due(self.root)[0]
        self.assertEqual(res["run"]["status"], "failed")
        self.assertIn("could not be started", res["run"]["reason"])
        self.assertEqual(self.read("a.txt"), "orig")

    def test_agent_receives_task_rules_scope_and_unattended_marker(self):
        jobs.add_rule(self.root, "NEVER modify prisma/schema.prisma")
        out = self.home / "prompt.out"
        os.environ["PROMPT_OUT"] = str(out)
        self.addCleanup(os.environ.pop, "PROMPT_OUT", None)
        code = "import os,sys; open(os.environ['PROMPT_OUT'],'w').write(sys.argv[1] + '\\nNIGHTSHIFT=' + os.environ.get('NIGHTSHIFT',''))"
        self.run_job(code, scope=["src/**"])
        text = out.read_text(encoding="utf-8")
        self.assertIn("UNATTENDED", text)
        self.assertIn("refactor things", text)
        self.assertIn("NEVER modify prisma/schema.prisma", text)
        self.assertIn("src/**", text)
        self.assertTrue(text.endswith("NIGHTSHIFT=1"))

    def test_split_agent_variants(self):
        self.assertEqual(runner.split_agent(["x", "--p={prompt}"], "hi"), ["x", "--p=hi"])
        self.assertEqual(runner.split_agent(["x"], "hi"), ["x", "hi"])  # no placeholder: prompt is appended
        self.assertEqual(runner.split_agent("mytool -p {prompt}", "a b")[-1], "a b")
        with mock.patch.dict(os.environ, {"NIGHTSHIFT_AGENT": "other {prompt}"}):
            self.assertEqual(runner.split_agent(None, "hi"), ["other", "hi"])
        self.assertEqual(runner.split_agent(None, "hi")[:3], ["claude", "-p", "--permission-mode"])
        with self.assertRaises(NightshiftError):
            runner.split_agent('unbalanced "quote', "hi")


class QuotaTests(ShiftTestCase):
    def test_high_five_hour_usage_defers_the_job_even_with_an_old_reading(self):
        now = time.time()
        self.write_usage(ts=now - 3 * 3600, five_hour_pct=90, five_hour_resets_at=now + 3600, seven_day_pct=10)
        job = jobs.add_job(self.root, "x", agent=agent(NOOP))
        res = runner.run_due(self.root)[0]
        self.assertEqual(res["action"], "skipped")
        self.assertIn("5-hour quota 90%", res["reason"])
        saved = jobs.list_jobs(self.root)[0]
        self.assertTrue(saved["enabled"])
        self.assertIn("5-hour", saved["deferred"])
        self.assertEqual(_runs(self.root), [])
        self.assertIn("deferred: 5-hour", review.brief(self.root, peek=True))

    def test_weekly_limit_also_defers(self):
        now = time.time()
        self.write_usage(five_hour_pct=5, five_hour_resets_at=now + 600, seven_day_pct=85, seven_day_resets_at=now + 86400)
        jobs.add_job(self.root, "x", agent=agent(NOOP))
        self.assertIn("weekly quota 85%", runner.run_due(self.root)[0]["reason"])

    def test_a_window_that_already_reset_does_not_block(self):
        now = time.time()
        self.write_usage(ts=now - 6 * 3600, five_hour_pct=99, five_hour_resets_at=now - 60)
        jobs.add_job(self.root, "x", agent=agent(NOOP))
        self.assertEqual(runner.run_due(self.root)[0]["action"], "ran")

    def test_unknown_or_unverifiable_numbers_never_block(self):
        jobs.add_job(self.root, "no usage file", agent=agent(NOOP))
        self.assertEqual(runner.run_due(self.root)[0]["action"], "ran")
        self.write_usage(ts=time.time() - 6 * 3600, five_hour_pct=99)  # old, and no reset time: cannot tell
        jobs.add_job(self.root, "stale", agent=agent(NOOP))
        self.assertEqual(runner.run_due(self.root)[0]["action"], "ran")

    def test_fresh_reading_without_reset_time_blocks(self):
        self.write_usage(five_hour_pct=95)
        jobs.add_job(self.root, "x", agent=agent(NOOP))
        self.assertEqual(runner.run_due(self.root)[0]["action"], "skipped")

    def test_override_and_env_threshold(self):
        now = time.time()
        self.write_usage(five_hour_pct=90, five_hour_resets_at=now + 3600)
        jobs.add_job(self.root, "x", agent=agent(NOOP))
        with mock.patch.dict(os.environ, {"NIGHTSHIFT_5H_MAX": "95"}):
            self.assertIsNone(quota.quota_block())
        self.assertEqual(runner.run_due(self.root, ignore_quota=True)[0]["action"], "ran")

    def test_summary_text(self):
        self.assertIn("unknown", quota.quota_summary())
        now = time.time()
        self.write_usage(five_hour_pct=42, five_hour_resets_at=now + 3600, seven_day_pct=7, seven_day_resets_at=now + 86400)
        text = quota.quota_summary()
        self.assertIn("5h 42%", text)
        self.assertIn("7d 7%", text)


def _runs(root):
    return state.load(root)["runs"]


class SchedulerTests(ShiftTestCase):
    def test_a_recurring_job_waits_while_its_previous_run_awaits_review(self):
        job = jobs.add_job(self.root, "x", agent=agent(MODIFY.replace("pathlib.Path('gone.txt').unlink()", "pass")), every="1h")
        first = runner.run_due(self.root)[0]["run"]
        self.assertEqual(first["review"], "pending")
        later = time.time() + 2 * 3600
        res = runner.run_due(self.root, now=later)[0]
        self.assertEqual(res["action"], "skipped")
        self.assertIn(f"run #{first['id']}", res["reason"])
        review.approve_run(self.root, first["id"])
        self.assertEqual(runner.run_due(self.root, now=later)[0]["action"], "ran")

    def test_dry_run_changes_nothing(self):
        jobs.add_job(self.root, "x", agent=agent(MODIFY))
        res = runner.run_due(self.root, dry_run=True)
        self.assertEqual(res, [{"job": 1, "action": "would-run"}])
        self.assertEqual(self.read("a.txt"), "orig")
        self.assertEqual(_runs(self.root), [])
        self.assertFalse((self.root / ".nightshift" / "run.lock").exists())

    def test_lock_prevents_parallel_runners_and_is_released(self):
        jobs.add_job(self.root, "x", agent=agent(NOOP))
        lock = self.root / ".nightshift" / "run.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("{}", encoding="utf-8")
        with self.assertRaises(NightshiftError):
            runner.run_due(self.root)
        old = time.time() - 13 * 3600
        os.utime(lock, (old, old))  # stale lock is taken over
        self.assertEqual(runner.run_due(self.root)[0]["action"], "ran")
        self.assertFalse(lock.exists())

    def test_runs_left_running_by_a_dead_runner_are_marked_interrupted(self):
        jobs.add_job(self.root, "x", agent=agent(NOOP))
        state.update(self.root, lambda d: d["runs"].append({
            "id": 50, "job_id": 1, "task": "ghost", "started": 1, "finished": None, "status": "running", "exit_code": None,
            "reason": "", "pre_snapshot": None, "post_snapshot": None, "changes": {}, "violations": [], "reverted": [],
            "conflicts": [], "review": None, "log": None, "duration": 0}))
        runner.run_due(self.root)
        ghost = [r for r in _runs(self.root) if r["id"] == 50][0]
        self.assertEqual(ghost["status"], "interrupted")
        self.assertIn("NOT rolled back", ghost["reason"])

    def test_watch_runs_cycles_and_sleeps_between_them(self):
        sleeps = []
        jobs.add_job(self.root, "x", agent=agent(NOOP), every="1m")
        cycles = list(runner.watch(self.root, interval=5, max_cycles=2, sleep=sleeps.append))
        self.assertEqual(len(cycles), 2)
        self.assertEqual(cycles[0][0]["action"], "ran")
        self.assertEqual(cycles[1], [])  # the next run is a minute away
        self.assertEqual(sleeps, [5])


class BriefTests(ShiftTestCase):
    def test_brief_lists_new_runs_once_and_peek_keeps_the_marker(self):
        self.run_job(NOOP)
        text = review.brief(self.root, peek=True)
        self.assertIn("Since the last brief (1 run(s))", text)
        self.assertIsNone(state.load(self.root)["last_brief"])
        review.brief(self.root)
        self.assertTrue((self.root / ".nightshift" / "brief.md").is_file())
        self.assertIn("nothing new", review.brief(self.root, peek=True, now=time.time() + 5))

    def test_brief_shows_failures_with_the_log_path(self):
        _, res = self.run_job("import sys; print('boom'); sys.exit(2)")
        text = review.brief(self.root, peek=True)
        self.assertIn("[failed]", text)
        self.assertIn(res["run"]["log"], text)
        self.assertIn("boom", Path(res["run"]["log"]).read_text(encoding="utf-8"))



class PruneProtectionTests(ShiftTestCase):
    def test_prune_keeps_the_snapshots_a_pending_review_needs(self):
        _, res = self.run_job(MODIFY)
        run = res["run"]
        for i in range(3):
            self.write("filler.txt", str(i))
            store.take_snapshot(self.root, f"filler {i}")
        self.assertEqual(review.protected_snapshots(self.root), {run["pre_snapshot"], run["post_snapshot"]})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["--root", str(self.root), "prune", "--keep", "1"]), 0)
        ids = {s["id"] for s in store.list_snapshots(self.root)}
        self.assertTrue({run["pre_snapshot"], run["post_snapshot"]} <= ids)
        review.reject_run(self.root, run["id"])  # still possible after a prune
        self.assertEqual(self.read("a.txt"), "orig")
        self.assertEqual(review.protected_snapshots(self.root), set())  # decided runs are no longer protected

    def test_no_protection_without_shift_state(self):
        self.assertEqual(review.protected_snapshots(self.root), set())


class RevertChangesTests(BaseTestCase):
    def test_missing_blob_cancels_before_touching_anything(self):
        self.write("a.txt", "1")
        snap = store.take_snapshot(self.root)
        self.write("a.txt", "2")
        self.write("b.txt", "1")
        changes = {
            "a.txt": {"before": snap["files"]["a.txt"], "after": hashlib.sha256(b"2").hexdigest()},
            "b.txt": {"before": "0" * 64, "after": hashlib.sha256(b"1").hexdigest()},
        }
        with self.assertRaises(NightshiftError):
            store.revert_changes(self.root, changes)
        self.assertEqual(self.read("a.txt"), "2")

    def test_rejects_paths_outside_the_project(self):
        with self.assertRaises(NightshiftError):
            store.revert_changes(self.root, {"../escape.txt": {"before": None, "after": "x"}})

    def test_diff_files(self):
        diff = store.diff_files({"a": "1", "b": "2", "c": "3"}, {"a": "1", "b": "9", "d": "4"})
        self.assertEqual(diff, {"b": {"before": "2", "after": "9"}, "c": {"before": "3", "after": None}, "d": {"before": None, "after": "4"}})


class CliTests(ShiftTestCase):
    def cli(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["--root", str(self.root), *argv])
        return code, buf.getvalue()

    def test_full_cycle_through_the_cli(self):
        script = self.home / "fake_agent.py"
        script.write_text(
            "import pathlib, sys\npathlib.Path('src').mkdir(exist_ok=True)\n"
            "pathlib.Path('src/cli.py').write_text('print(1)')\npathlib.Path('stray.txt').write_text('x')\n",
            encoding="utf-8",
        )
        cmd = f'"{sys.executable}" "{script}" {{prompt}}'
        code, out = self.cli("add", "do the thing", "--agent", cmd, "--scope", "src/**")
        self.assertEqual(code, 0)
        self.assertIn("job #1 queued", out)
        self.assertIn("scope: src/**", self.cli("list")[1])
        self.assertIn("would run now", self.cli("run", "--dry-run")[1])
        code, out = self.cli("run")
        self.assertEqual(code, 0)
        self.assertIn("[review]", out)
        self.assertIn("nightshift approve 1", out)
        self.assertFalse((self.root / "stray.txt").exists())  # out of scope
        self.assertTrue((self.root / "src" / "cli.py").is_file())
        self.assertIn("Awaiting your review (1)", self.cli("brief", "--peek")[1])
        self.assertIn("[added] src/cli.py", self.cli("show", "1")[1])
        code, out = self.cli("reject", "1")
        self.assertEqual(code, 0)
        self.assertIn("1 files restored", out)
        self.assertFalse((self.root / "src").exists())
        self.assertIn("nothing due", self.cli("run")[1])

    def test_errors_exit_with_code_1(self):
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            code, _ = self.cli("approve", "42")
        self.assertEqual(code, 1)
        self.assertIn("run not found: 42", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
