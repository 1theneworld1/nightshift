import json
import os
from unittest import mock

from nightshift import detect, jobs, store
from nightshift.store import NightshiftError
from tests.test_features import FeatureCase, WRITE_NEW


class DetectTests(FeatureCase):
    def best(self):
        found = detect.best_verify(self.root)
        return found["command"] if found else None

    def test_nothing_recognisable(self):
        self.assertEqual(detect.detect(self.root), [])
        self.assertIsNone(detect.best_verify(self.root))

    def test_node_uses_the_package_manager_and_ignores_the_npm_placeholder(self):
        self.write("package.json", json.dumps({"scripts": {"test": 'echo "Error: no test specified" && exit 1'}}))
        self.assertIsNone(self.best())
        self.write("package.json", json.dumps({"scripts": {"test": "vitest run"}}))
        self.assertEqual(self.best(), "npm test")
        self.write("pnpm-lock.yaml", "")
        self.assertEqual(self.best(), "pnpm test")
        (self.root / "pnpm-lock.yaml").unlink()
        self.write("yarn.lock", "")
        self.assertEqual(self.best(), "yarn test")

    def test_broken_package_json_is_not_a_crash(self):
        self.write("package.json", "{not json")
        self.assertIsNone(self.best())
        self.write("package.json", "[]")
        self.assertIsNone(self.best())

    def test_python_prefers_pytest_when_it_is_mentioned(self):
        self.write("pyproject.toml", "[tool.pytest.ini_options]\naddopts = '-q'\n")
        self.assertEqual(self.best(), "pytest -q")

    def test_python_falls_back_to_unittest_when_tests_exist(self):
        self.write("pyproject.toml", "[project]\nname = 'x'\n")
        self.assertIsNone(self.best())  # no tests folder, nothing to run
        self.write("tests/test_a.py", "")
        self.assertRegex(self.best(), r"^python3? -m unittest discover -s tests$")
        self.write("tests/__init__.py", "")
        self.assertRegex(self.best(), r"^python3? -m unittest discover -s tests -t \.$")
        (self.root / "tests" / "__init__.py").unlink()
        (self.root / "tests" / "test_a.py").unlink()
        (self.root / "tests").rmdir()
        self.write("test_root.py", "")
        self.assertRegex(self.best(), r"^python3? -m unittest discover$")

    def test_other_ecosystems(self):
        cases = {
            "Cargo.toml": "cargo test", "go.mod": "go test ./...", "pom.xml": "mvn -q test",
            "build.gradle": "gradle test", "App.sln": "dotnet test", "Makefile": "make test",
        }
        for name, expected in cases.items():
            with self.subTest(name):
                self.write(name, "test:\n\ttrue\n" if name == "Makefile" else "")
                self.assertEqual(self.best(), expected)
                (self.root / name).unlink()

    def test_makefile_needs_a_test_target(self):
        self.write("Makefile", "build:\n\ttrue\n")
        self.assertIsNone(self.best())

    def test_gradle_wrapper_is_preferred(self):
        self.write("build.gradle.kts", "")
        self.write("gradlew", "")
        self.assertIn("gradlew", self.best())

    def test_several_ecosystems_are_all_reported_best_guess_first(self):
        self.write("package.json", json.dumps({"scripts": {"test": "jest"}}))
        self.write("Cargo.toml", "")
        self.assertEqual([f["kind"] for f in detect.detect(self.root)], ["node", "rust"])


class ScanIgnoreTests(FeatureCase):
    def test_tool_caches_and_build_targets_are_not_snapshotted(self):
        self.write(".pytest_cache/v/cache", "x")
        self.write("Cargo.toml", "")
        self.write("target/debug/app", "bin")
        self.write("sub/Cargo.toml", "")
        self.write("sub/target/x", "bin")
        files = store.scan(self.root, use_cache=False)
        self.assertEqual(sorted(files), ["Cargo.toml", "a.txt", "sub/Cargo.toml"])

    def test_a_target_folder_without_a_build_file_is_real_content(self):
        self.write("target/notes.txt", "mine")
        self.assertIn("target/notes.txt", store.scan(self.root, use_cache=False))


class InitTests(FeatureCase):
    def python_project(self):
        self.write("tests/test_ok.py", "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n")

    def test_without_yes_it_only_shows_the_plan(self):
        self.python_project()
        code, out = self.cli("init")
        self.assertEqual(code, 0)
        self.assertIn("would run: nightshift add --recipe tests --verify", out)
        self.assertIn("would run: nightshift add --recipe docs-sync --daily 04:30", out)
        self.assertIn("nightshift init --yes", out)
        self.assertEqual(jobs.list_jobs(self.root), [])

    def test_yes_queues_a_verified_tests_job_and_a_docs_job_once(self):
        self.python_project()
        code, out = self.cli("init", "--yes", "--tests-at", "02:00")
        self.assertEqual(code, 0)
        queued = jobs.list_jobs(self.root)
        by_recipe = {j["recipe"]: j for j in queued}
        self.assertEqual(set(by_recipe), {"tests", "docs-sync"})
        self.assertIn("unittest", by_recipe["tests"]["verify"])
        self.assertEqual(by_recipe["tests"]["clock"], "02:00")
        self.assertIsNone(by_recipe["docs-sync"]["verify"])
        self.assertIn("queued job #", out)
        code, out = self.cli("init", "--yes")
        self.assertEqual(len(jobs.list_jobs(self.root)), 2)
        self.assertIn("already queued", out)

    def test_without_a_test_command_only_the_docs_job_is_queued(self):
        code, out = self.cli("init", "--yes")
        self.assertIn("none detected", out)
        self.assertEqual([j["recipe"] for j in jobs.list_jobs(self.root)], ["docs-sync"])

    def test_verify_auto_is_resolved_when_the_job_is_added(self):
        self.python_project()
        code, out = self.cli("add", "--recipe", "tests", "--verify", "auto", "--agent", "unused")
        self.assertEqual(code, 0)
        self.assertIn("verify: ", out)
        self.assertRegex(jobs.list_jobs(self.root)[0]["verify"], r"unittest discover -s tests")

    def test_the_detected_command_really_works_as_a_verify_gate(self):
        import shutil
        from nightshift import runner
        from tests.test_features import agent
        self.python_project()
        command = detect.best_verify(self.root)["command"]
        if not shutil.which(command.split()[0]):
            self.skipTest(f"{command.split()[0]} is not on PATH")
        passing = self.run_job(WRITE_NEW, verify=command)
        self.assertEqual(passing["verify"]["result"], "passed")
        self.assertEqual(passing["verify"]["side_effects_reverted"], 0)  # test caches are not stray files
        self.write("tests/test_ok.py", "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(False)\n")
        jobs.add_job(self.root, "break nothing", agent=agent("import pathlib; pathlib.Path('x.txt').write_text('1')"), verify=command)
        failing = runner.run_due(self.root)[0]["run"]
        self.assertEqual(failing["status"], "failed")
        self.assertFalse((self.root / "x.txt").exists())

    def test_verify_auto_without_a_detectable_command_is_a_clear_error(self):
        import contextlib
        import io
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, _ = self.cli("add", "task", "--verify", "auto")
        self.assertEqual(code, 1)
        self.assertIn("could not detect a test command", err.getvalue())
        self.assertEqual(jobs.list_jobs(self.root), [])
