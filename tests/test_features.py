import contextlib
import io
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

from nightshift import diffs, jobs, notify, recipes, review, risk, runner, state, store
from nightshift.cli import main
from nightshift.store import NightshiftError
from tests.helpers import BaseTestCase


def py(code: str, *extra) -> list[str]:
    return [sys.executable, "-c", code, *extra]


def agent(code: str) -> list[str]:
    return py(code, "{prompt}")


WRITE_NEW = "import pathlib; pathlib.Path('src').mkdir(exist_ok=True); pathlib.Path('src/new.py').write_text('print(1)\\n')"
PASS = py("import sys; sys.exit(0)")
FAIL = py("import sys; print('3 tests failed'); sys.exit(1)")


class FeatureCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self._home = tempfile.TemporaryDirectory()
        patcher = mock.patch.dict(os.environ, {"NIGHTSHIFT_HOME": self._home.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._home.cleanup)
        for name in ("NIGHTSHIFT_AGENT", "NIGHTSHIFT_NOTIFY", "NIGHTSHIFT_5H_MAX", "NIGHTSHIFT_7D_MAX"):
            os.environ.pop(name, None)
        self.write("a.txt", "orig\n")

    def run_job(self, code, **kwargs):
        jobs.add_job(self.root, "improve things", agent=agent(code), **kwargs)
        return runner.run_due(self.root)[0]["run"]

    def cli(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["--root", str(self.root), *argv])
        return code, buf.getvalue()


class DiffTests(FeatureCase):
    def test_modified_added_and_deleted_files(self):
        self.write("gone.txt", "bye\n")
        code = "import pathlib; pathlib.Path('a.txt').write_text('orig\\nmore\\n'); pathlib.Path('new.txt').write_text('hi\\n'); pathlib.Path('gone.txt').unlink()"
        run = self.run_job(code)
        by = {d["path"]: d for d in diffs.run_diff(self.root, run)}
        self.assertEqual((by["a.txt"]["status"], by["a.txt"]["added"], by["a.txt"]["removed"]), ("modified", 1, 0))
        self.assertIn("+more", by["a.txt"]["lines"])
        self.assertIn("--- /dev/null", by["new.txt"]["lines"])
        self.assertEqual((by["gone.txt"]["status"], by["gone.txt"]["removed"]), ("deleted", 1))
        self.assertIn("+++ /dev/null", by["gone.txt"]["lines"])
        self.assertEqual(diffs.stat(list(by.values())), {"files": 3, "added": 2, "removed": 1, "binary": 0})

    def test_binary_large_and_pruned_files_are_summarized(self):
        run = self.run_job("import pathlib; pathlib.Path('b.bin').write_bytes(b'\\0\\1\\2'); pathlib.Path('big.txt').write_text('x' * 400000)")
        by = {d["path"]: d for d in diffs.run_diff(self.root, run)}
        self.assertIn("binary file added", by["b.bin"]["note"])
        self.assertIn("too large", by["big.txt"]["note"])
        for blob in (self.root / ".nightshift" / "blobs").iterdir():
            blob.unlink()
        self.assertIn("no longer available", diffs.run_diff(self.root, run)[0]["note"])

    def test_diff_command_prints_a_unified_diff(self):
        run = self.run_job(WRITE_NEW)
        code, out = self.cli("diff", str(run["id"]))
        self.assertEqual(code, 0)
        self.assertIn("+++ b/src/new.py", out)
        self.assertIn("+print(1)", out)

    def test_diff_of_a_run_without_changes_is_an_error(self):
        run = self.run_job("pass")
        with self.assertRaises(NightshiftError):
            review.diff_text(self.root, run["id"])


class RiskTests(FeatureCase):
    def base_run(self, **overrides):
        run = {"changes": {"src/a.py": {"before": "x", "after": "y"}}, "violations": [], "conflicts": [], "verify": {"result": "passed"}}
        run.update(overrides)
        return run

    def stat(self, files=1, added=10, removed=2):
        return {"files": files, "added": added, "removed": removed, "binary": 0}

    def test_small_verified_change_is_low(self):
        self.assertEqual(risk.assess(self.base_run(), self.stat()), {"level": "low", "reasons": []})

    def test_unverified_is_explained_but_does_not_raise_the_level(self):
        res = risk.assess(self.base_run(verify=None), self.stat())
        self.assertEqual(res, {"level": "low", "reasons": ["not verified"]})

    def test_signals_raise_the_level(self):
        deletes = {f"f{i}": {"before": "x", "after": None} for i in range(5)}
        cases = [
            (self.base_run(violations=["x", "y"]), self.stat(), "medium", "out-of-scope"),
            (self.base_run(changes=deletes), self.stat(5), "high", "deletes 5"),
            (self.base_run(), self.stat(files=25), "medium", "25 files"),
            (self.base_run(), self.stat(files=60), "high", "60 files"),
            (self.base_run(), self.stat(added=300, removed=150), "medium", "450 lines"),
            (self.base_run(), self.stat(added=1500, removed=100), "high", "1600 lines"),
            (self.base_run(verify={"result": "failed"}), self.stat(), "high", "verification failed"),
            (self.base_run(conflicts=["a"]), self.stat(), "medium", "could not be rolled back"),
            (self.base_run(changes={".github/workflows/ci.yml": {"before": None, "after": "y"}}), self.stat(), "medium", "ci.yml"),
        ]
        for run, stat, level, text in cases:
            res = risk.assess(run, stat)
            self.assertEqual(res["level"], level, text)
            self.assertTrue(any(text in r for r in res["reasons"]), (text, res))

    def test_sensitive_paths(self):
        for rel in ("package.json", "sub/Dockerfile", "db/migrations/001.py", "requirements-dev.txt", "schema.sql", ".github/workflows/x.yml", "poetry.lock"):
            self.assertTrue(risk.is_sensitive(rel), rel)
        for rel in ("src/app.py", "README.md", "docs/migrations_guide.md", "tests/test_dockerfile_parser.py"):
            self.assertFalse(risk.is_sensitive(rel), rel)

    def test_runs_record_their_risk_and_the_brief_lists_low_risk_first(self):
        risky = self.run_job("import pathlib; pathlib.Path('package.json').write_text('{}')")
        calm = self.run_job(WRITE_NEW)
        self.assertEqual(risky["risk"]["level"], "medium")
        self.assertEqual(calm["risk"]["level"], "low")
        text = review.brief(self.root, peek=True)
        self.assertLess(text.index(f"#{calm['id']} job"), text.index(f"#{risky['id']} job"))
        self.assertIn("risk low | +1 -0 lines in 1 files", text)
        self.assertIn("touches package.json", text)
        self.assertEqual(risk.rank({}), 3)


class VerifyTests(FeatureCase):
    def test_passing_verification_is_recorded(self):
        run = self.run_job(WRITE_NEW, verify=PASS)
        self.assertEqual(run["status"], "review")
        self.assertEqual(run["verify"]["result"], "passed")
        self.assertEqual(run["risk"]["level"], "low")
        self.assertNotIn("not verified", run["risk"]["reasons"])
        self.assertTrue(Path(run["verify"]["log"]).is_file())
        self.assertTrue((self.root / "src" / "new.py").exists())

    def test_failing_verification_rolls_everything_back(self):
        run = self.run_job(WRITE_NEW + "; pathlib.Path('a.txt').write_text('broken')", verify=FAIL)
        self.assertEqual(run["status"], "failed")
        self.assertIn("verification failed (exit 1)", run["reason"])
        self.assertIsNone(run["review"])
        self.assertEqual(self.read("a.txt"), "orig\n")
        self.assertFalse((self.root / "src").exists())
        self.assertIn("3 tests failed", Path(run["verify"]["log"]).read_text(encoding="utf-8"))
        self.assertIn(run["post_snapshot"], [s["id"] for s in store.list_snapshots(self.root)])  # the work is not lost

    def test_keep_on_fail_leaves_a_failed_run_for_review_as_high_risk(self):
        run = self.run_job(WRITE_NEW, verify=FAIL, keep_on_fail=True)
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["review"], "pending")
        self.assertEqual(run["risk"]["level"], "high")
        self.assertTrue((self.root / "src" / "new.py").exists())

    def test_a_verify_command_that_cannot_start_is_high_risk_when_kept(self):
        run = self.run_job(WRITE_NEW, verify=["definitely-not-a-real-command-xyz"], keep_on_fail=True)
        self.assertEqual(run["verify"]["result"], "error")
        self.assertEqual(run["risk"]["level"], "high")
        self.assertIn("verification error", run["risk"]["reasons"])

    def test_files_created_by_the_verify_command_are_removed(self):
        stray = py("import pathlib; pathlib.Path('.pytest_cache_stub').write_text('x'); pathlib.Path('a.txt').write_text('formatted')")
        run = self.run_job(WRITE_NEW, verify=stray)
        self.assertEqual(run["verify"]["result"], "passed")
        self.assertEqual(run["verify"]["side_effects_reverted"], 2)
        self.assertFalse((self.root / ".pytest_cache_stub").exists())
        self.assertEqual(self.read("a.txt"), "orig\n")
        self.assertEqual(list(run["changes"]), ["src/new.py"])
        self.assertIn("2 stray files removed", review.risk_line(run))

    def test_a_missing_verify_command_counts_as_failure(self):
        run = self.run_job(WRITE_NEW, verify=["definitely-not-a-real-binary-xyz"])
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["verify"]["result"], "error")
        self.assertFalse((self.root / "src").exists())

    def test_verify_timeout_rolls_back(self):
        run = self.run_job(WRITE_NEW, verify=py("import time; time.sleep(60)"), verify_minutes=0.03)
        self.assertEqual(run["verify"]["result"], "timeout")
        self.assertEqual(run["status"], "failed")
        self.assertFalse((self.root / "src").exists())

    def test_verify_is_skipped_when_nothing_changed(self):
        run = self.run_job("pass", verify=FAIL)
        self.assertEqual(run["status"], "ok")
        self.assertIsNone(run["verify"])

    def test_the_agent_is_told_about_the_verify_command(self):
        job = jobs.add_job(self.root, "x", verify="pytest -q")
        self.assertIn("must pass", runner.build_prompt(self.root, job))
        self.assertIn("pytest -q", runner.build_prompt(self.root, job))
        self.assertIn("verify: pytest -q", jobs.describe_job(job))

    def test_verify_options_are_validated(self):
        with self.assertRaises(NightshiftError):
            jobs.add_job(self.root, "x", verify_minutes=0)


class NotifyTests(FeatureCase):
    def hook(self, out: Path) -> list[str]:
        return py("import sys; open(sys.argv[1], 'a').write(sys.argv[2] + ' | ' + sys.argv[3] + '\\n')", str(out), "{title}", "{message}")

    def test_notification_carries_status_risk_and_verify(self):
        out = Path(self._home.name) / "notes.txt"
        run = self.run_job(WRITE_NEW, notify=self.hook(out), verify=PASS)
        self.assertEqual(run["notified"], "ok")
        text = out.read_text(encoding="utf-8")
        self.assertIn(f"nightshift: run #{run['id']} review", text)
        self.assertIn("1 files changed, risk low, verify passed", text)

    def test_quiet_runs_are_not_announced_and_failures_are(self):
        out = Path(self._home.name) / "notes.txt"
        quiet = self.run_job("pass", notify=self.hook(out))
        self.assertIsNone(quiet["notified"])
        self.assertFalse(out.exists())
        failed = self.run_job("import sys; sys.exit(4)", notify=self.hook(out))
        self.assertEqual(failed["notified"], "ok")
        self.assertIn("agent exited with code 4", out.read_text(encoding="utf-8"))

    def test_environment_default_and_append_without_placeholder(self):
        out = Path(self._home.name) / "env.txt"
        os.environ["NIGHTSHIFT_NOTIFY"] = f'{sys.executable} -c "import sys; open(sys.argv[1], \'w\').write(sys.argv[2])" {out}'
        run = self.run_job(WRITE_NEW)
        self.assertEqual(run["notified"], "ok")
        self.assertIn("improve things", out.read_text(encoding="utf-8"))

    def test_a_broken_notify_command_never_breaks_the_run(self):
        run = self.run_job(WRITE_NEW, notify=["definitely-not-a-real-binary-xyz", "{message}"])
        self.assertEqual(run["status"], "review")
        self.assertIn("failed", run["notified"])
        run = self.run_job(WRITE_NEW.replace("new.py", "new2.py"), notify=py("import sys; sys.exit(3)"))
        self.assertEqual(run["notified"], "exit 3")
        self.assertIn("invalid notify command", notify.send(self.root, {"notify": 'unbalanced "quote'}, {"status": "review"}))


class RecipeTests(FeatureCase):
    def test_recipes_are_well_formed(self):
        self.assertGreaterEqual(len(recipes.names()), 6)
        for name in recipes.names():
            r = recipes.get(name)
            self.assertTrue(r["summary"] and len(r["task"]) > 100, name)
            self.assertIsInstance(r["scope"], list)
        with self.assertRaises(NightshiftError):
            recipes.get("nope")
        self.assertIn("Extra instructions from the user: focus on api/", recipes.compose_task("tests", " focus on api/ "))
        self.assertNotIn("Extra instructions", recipes.compose_task("tests"))

    def test_add_from_recipe_uses_its_default_scope_and_extra_instructions(self):
        code, out = self.cli("add", "--recipe", "todo-triage", "only look at src/")
        self.assertEqual(code, 0)
        job = jobs.list_jobs(self.root)[0]
        self.assertEqual(job["scope"], ["TODO_TRIAGE.md"])
        self.assertEqual(job["recipe"], "todo-triage")
        self.assertIn("only look at src/", job["task"])
        self.assertIn("recipe: todo-triage", out)

    def test_an_explicit_scope_replaces_the_recipe_scope(self):
        self.cli("add", "--recipe", "docs-sync", "--scope", "docs/**")
        self.assertEqual(jobs.list_jobs(self.root)[0]["scope"], ["docs/**"])

    def test_add_needs_a_task_or_a_known_recipe(self):
        for argv in (("add",), ("add", "--recipe", "nope")):
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                self.assertEqual(self.cli(*argv)[0], 1)
        self.assertIn("unknown recipe", buf.getvalue())

    def test_recipes_command_lists_everything(self):
        code, out = self.cli("recipes")
        self.assertEqual(code, 0)
        for name in recipes.names():
            self.assertIn(name, out)

    def test_recipe_run_end_to_end_stays_inside_its_scope(self):
        jobs.add_job(self.root, recipes.compose_task("todo-triage"), scope=recipes.get("todo-triage")["scope"],
                     agent=agent("import pathlib; pathlib.Path('TODO_TRIAGE.md').write_text('# todo'); pathlib.Path('src.py').write_text('oops')"))
        run = runner.run_due(self.root)[0]["run"]
        self.assertEqual(list(run["changes"]), ["TODO_TRIAGE.md"])
        self.assertEqual(run["violations"], ["src.py"])
        self.assertFalse((self.root / "src.py").exists())


class StopAndStatusTests(FeatureCase):
    def test_stop_kills_the_agent_and_rolls_the_run_back(self):
        code = "import pathlib,time; pathlib.Path('a.txt').write_text('partial'); time.sleep(60)"
        jobs.add_job(self.root, "slow", agent=agent(code), max_minutes=5)
        box = {}
        worker = threading.Thread(target=lambda: box.update(results=runner.run_due(self.root)))
        worker.start()
        deadline = time.time() + 30
        while time.time() < deadline:
            runs = state.load(self.root)["runs"]
            if runs and runs[0].get("pid") and self.read("a.txt") == "partial":
                break
            time.sleep(0.05)
        self.assertIn("Running now:", review.status_text(self.root))
        self.assertIn("stop it with: nightshift stop", review.status_text(self.root))
        started = time.time()
        stopped = runner.stop(self.root)
        worker.join(30)
        self.assertFalse(worker.is_alive())
        self.assertLess(time.time() - started, 25)
        run = box["results"][0]["run"]
        self.assertEqual(stopped, [run["id"]])
        self.assertEqual(run["status"], "stopped")
        self.assertIn("stopped by the user", run["reason"])
        self.assertEqual(self.read("a.txt"), "orig\n")
        self.assertFalse(runner.stop_flag(self.root, run["id"]).exists())
        self.assertIn("Running now: nothing", review.status_text(self.root))

    def test_stop_refuses_when_nothing_runs_or_the_marker_is_stale(self):
        with self.assertRaises(NightshiftError):
            runner.stop(self.root)
        jobs.add_job(self.root, "x", agent=agent("pass"))
        state.update(self.root, lambda d: d["runs"].append({
            "id": 7, "job_id": 1, "task": "ghost", "started": time.time() - 60, "finished": None, "status": "running", "pid": 99999999,
            "reason": "", "changes": {}, "review": None}))
        with self.assertRaises(NightshiftError) as ctx:
            runner.stop(self.root)
        self.assertIn("no active runner", str(ctx.exception))
        with self.assertRaises(NightshiftError):
            runner.stop(self.root, run_id=3)
        self.assertIn("stale", review.status_text(self.root))

    def test_status_shows_pending_reviews_and_upcoming_jobs(self):
        self.run_job(WRITE_NEW)
        jobs.add_job(self.root, "later", agent=agent("pass"), daily="03:30")
        text = review.status_text(self.root)
        self.assertIn("Running now: nothing", text)
        self.assertIn("Awaiting review: 1", text)
        self.assertIn("job #2 next", text)
        code, out = self.cli("status")
        self.assertEqual(code, 0)
        self.assertIn("NIGHTSHIFT STATUS", out)

    def test_stop_command_reports_errors(self):
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            self.assertEqual(self.cli("stop")[0], 1)
        self.assertIn("no running run to stop", buf.getvalue())
