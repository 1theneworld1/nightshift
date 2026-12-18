import json
import os
import shutil
import stat
import subprocess
import threading
from unittest import mock

from nightshift import diffs, jobs, leaks, review, risk, runner, state, summary, testguard, web
from nightshift.store import NightshiftError
from tests.test_features import FeatureCase, PASS, WRITE_NEW, agent


def fd(path, before, after):
    """A file diff for tests of the scanners (no run needed)."""
    status = "added" if before is None else "deleted" if after is None else "modified"
    old = (before or "").splitlines()
    new = (after or "").splitlines()
    import difflib
    lines = list(difflib.unified_diff(old, new, fromfile=f"a/{path}", tofile=f"b/{path}", n=1, lineterm=""))
    body = lines[2:]
    return {"path": path, "status": status, "lines": lines, "note": "",
            "added": sum(1 for x in body if x.startswith("+")), "removed": sum(1 for x in body if x.startswith("-"))}


# Secret-looking strings are assembled at run time so this file never contains one literally.
GITHUB = "gh" + "p_" + "a1B2c3D4e5" * 4
AWS = "AK" + "IA" + "Q7W8E9R2T4Y6U1I3"
PRIVATE_KEY = "-----BEGIN RSA " + "PRIVATE KEY-----"


class LeakTests(FeatureCase):
    def test_well_known_token_formats_are_high(self):
        d = fd("src/a.py", "x = 1\n", f"x = 1\nTOKEN = '{GITHUB}'\nkey = '{AWS}'\n")
        found = leaks.scan([d])
        self.assertEqual([(f["kind"], f["line"], f["level"]) for f in found], [("GitHub token", 2, 2), ("AWS access key", 3, 2)])
        self.assertEqual(risk.assess({"changes": {"src/a.py": {"before": None, "after": "x"}}}, {"files": 1, "added": 2, "removed": 0}, [d])["level"], "high")

    def test_private_key_blocks_are_found(self):
        found = leaks.scan([fd("deploy/key.txt", None, PRIVATE_KEY + "\nabc\n")])
        self.assertEqual(found[0]["kind"], "private key")

    def test_the_value_is_never_repeated(self):
        d = fd("src/a.py", "", f"TOKEN = '{GITHUB}'\n")
        assessed = risk.assess({"changes": {"src/a.py": {"before": None, "after": "x"}}}, {"files": 1, "added": 1, "removed": 0}, [d])
        self.assertNotIn(GITHUB, json.dumps(assessed))
        self.assertIn("GitHub token at src/a.py:1", " ".join(assessed["reasons"]))

    def test_generic_credentials_are_medium_and_placeholders_are_ignored(self):
        medium = leaks.scan([fd("c.py", "", "password = 'hunter2hunter2hunter2'\n")])
        self.assertEqual([(f["kind"], f["level"]) for f in medium], [("hard-coded credential", 1)])
        for line in (
            "password = 'your-password-here'", "api_key = '<API_KEY_GOES_HERE>'", "token = os.environ['TOKEN_VALUE_X']",
            "secret = 'xxxxxxxxxxxxxxxx'", "aws = '" + "AKIA" + "IOSFODNN7EXAMPLE'", "password = ''", "password = 'short'",
        ):
            self.assertEqual(leaks.scan([fd("c.py", "", line + "\n")]), [], line)

    def test_only_added_lines_count_and_the_allow_marker_works(self):
        before = f"TOKEN = '{GITHUB}'\nx = 1\n"
        self.assertEqual(leaks.scan([fd("a.py", before, before.replace("x = 1", "x = 2"))]), [])  # already there, not added
        self.assertEqual(leaks.scan([fd("a.py", "", f"TOKEN = '{GITHUB}'  # nightshift: allow\n")]), [])
        self.assertEqual(leaks.scan([fd("a.py", before, "x = 1\n")]), [])  # removing a secret is the opposite of a finding

    def test_binary_and_noted_files_are_skipped(self):
        d = fd("a.bin", "", f"{GITHUB}\n")
        d["note"] = "binary file added"
        self.assertEqual(leaks.scan([d]), [])

    def test_end_to_end_a_run_that_adds_a_secret_is_high_risk(self):
        code = f"import pathlib; pathlib.Path('src').mkdir(exist_ok=True); pathlib.Path('src/cfg.py').write_text(\"TOKEN = '\" + 'gh' + \"p_{GITHUB[4:]}'\\n\")"
        run = self.run_job(code, verify=PASS)
        self.assertEqual(run["risk"]["level"], "high")
        self.assertIn("possible secret", " ".join(run["risk"]["reasons"]))
        self.assertNotIn(GITHUB, review.brief(self.root, peek=True))


class WeakenedTestTests(FeatureCase):
    def test_deleting_a_test_file_is_high(self):
        d = fd("tests/test_a.py", "def test_x():\n    assert f() == 1\n", None)
        self.assertEqual(testguard.scan([d])["deleted"], ["tests/test_a.py"])
        assessed = risk.assess({"changes": {"tests/test_a.py": {"before": "x", "after": None}}}, {"files": 1, "added": 0, "removed": 2}, [d])
        self.assertEqual(assessed["level"], "high")
        self.assertIn("deletes test file(s)", " ".join(assessed["reasons"]))

    def test_added_skip_markers_are_high_for_every_ecosystem(self):
        cases = {
            "tests/test_a.py": "@pytest.mark.skip(reason='later')\ndef test_x():\n    pass\n",
            "tests/test_b.py": "@unittest.skip('later')\ndef test_x(self):\n    pass\n",
            "web/app.test.ts": "it.skip('works', () => {})\n",
            "web/app.spec.js": "xit('works', () => {})\n",
            "pkg/x_test.go": "func TestX(t *testing.T) {\n\tt.Skip(\"later\")\n}\n",
            "tests/t.rs": "#[ignore]\nfn it_works() {}\n",
        }
        for path, text in cases.items():
            with self.subTest(path):
                self.assertEqual(list(testguard.scan([fd(path, "", text)])["skips"]), [path])

    def test_removing_assertions_is_medium_but_moving_or_adding_them_is_fine(self):
        before = "def test_x():\n    assert a()\n    assert b()\n    assert c()\n"
        weak = testguard.scan([fd("tests/test_a.py", before, "def test_x():\n    assert a()\n")])
        self.assertEqual(weak["assertions"], {"tests/test_a.py": 2})
        self.assertEqual(testguard.scan([fd("tests/test_a.py", before, before + "    assert d()\n")])["assertions"], {})
        moved = "def test_x():\n    assert a()\n    assert c()\n    assert b()\n"
        self.assertEqual(testguard.scan([fd("tests/test_a.py", before, moved)])["assertions"], {})
        self.assertEqual(testguard.scan([fd("tests/test_a.py", before, before.replace("assert b()", "assert b() == 2"))])["assertions"], {})

    def test_only_test_files_are_judged(self):
        self.assertEqual(testguard.scan([fd("src/app.py", "assert x\nassert y\nassert z\n", "")]), {"deleted": [], "skips": {}, "assertions": {}})
        self.assertEqual(testguard.scan([fd("src/app.py", "x", None)])["deleted"], [])
        for path in ("tests/a.py", "test/a.py", "a/test_b.py", "a/b_test.go", "a/b.spec.ts", "a/__tests__/b.js"):
            self.assertTrue(testguard.is_test_path(path), path)
        for path in ("src/contest.py", "latest/a.py", "src/attest.py"):
            self.assertFalse(testguard.is_test_path(path), path)

    def test_verification_cannot_be_passed_by_deleting_the_tests(self):
        self.write("tests/test_a.py", "def test_x():\n    assert False\n")
        run = self.run_job("import pathlib; pathlib.Path('tests/test_a.py').unlink()", verify=PASS)
        self.assertEqual(run["verify"]["result"], "passed")  # the gate alone is fooled...
        self.assertEqual(run["risk"]["level"], "high")        # ...the review is not
        self.assertIn("deletes test file(s)", " ".join(run["risk"]["reasons"]))
        self.assertEqual(review.brief(self.root, peek=True).count("risk high"), 1)

    def test_a_run_that_only_adds_tests_stays_low(self):
        run = self.run_job("import pathlib; pathlib.Path('tests').mkdir(); pathlib.Path('tests/test_n.py').write_text('def test_n():\\n    assert 1\\n')", verify=PASS)
        self.assertEqual(run["risk"]["level"], "low")


class SummaryTests(FeatureCase):
    def test_summarize(self):
        self.assertEqual(summary.summarize(""), "")
        self.assertEqual(summary.summarize("\n\n  \n"), "")
        text = "working...\nstep 2\n\n\x1b[32mAdded tests for\ncalc.py\x1b[0m and fixed a typo.\r\n"
        self.assertEqual(summary.summarize(text), "Added tests for calc.py and fixed a typo.")
        long = summary.summarize("x " * 1000, limit=50)
        self.assertEqual(len(long), 50)
        self.assertTrue(long.endswith("…"))

    def test_the_summary_is_recorded_and_shown(self):
        code = "import pathlib; pathlib.Path('n.txt').write_text('1'); print('thinking'); print(); print('I added n.txt with a <b>note</b>.')"
        run = self.run_job(code)
        self.assertEqual(run["summary"], "I added n.txt with a <b>note</b>.")
        self.assertIn("agent: I added n.txt", review.brief(self.root, peek=True))
        self.assertIn("agent says: I added n.txt", review.show_run(self.root, run["id"]))

    def test_the_dashboard_shows_the_summary_escaped(self):
        server, token = web.make_server(self.root, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.run_job("import pathlib; pathlib.Path('n.txt').write_text('1'); print('done <script>alert(1)</script>')")
        page = web.render_page(self.root, "nonce")
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertNotIn("<script>alert(1)", page)


class JsonTests(FeatureCase):
    def test_brief_json(self):
        risky = self.run_job("import pathlib; pathlib.Path('package.json').write_text('{}')")
        calm = self.run_job(WRITE_NEW, verify=PASS)
        code, out = self.cli("brief", "--json", "--peek")
        data = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual([r["id"] for r in data["pending"]], [calm["id"], risky["id"]])  # low risk first
        first = data["pending"][0]
        self.assertEqual(first["risk"]["level"], "low")
        self.assertEqual(first["files"], ["src/new.py"])
        self.assertEqual(first["verify"]["result"], "passed")
        self.assertEqual(data["jobs"], [])  # one-shot jobs are finished
        self.assertIn("quota", data)

    def test_the_since_last_brief_marker_moves_unless_peeking(self):
        run = self.run_job(WRITE_NEW)
        review.approve_run(self.root, run["id"])
        self.assertEqual(len(json.loads(self.cli("brief", "--json", "--peek")[1])["recent"]), 1)
        self.assertEqual(len(json.loads(self.cli("brief", "--json", "--peek")[1])["recent"]), 1)
        self.assertEqual(len(json.loads(self.cli("brief", "--json")[1])["recent"]), 1)
        self.assertEqual(json.loads(self.cli("brief", "--json")[1])["recent"], [])

    def test_status_json(self):
        jobs.add_job(self.root, "later", agent=agent(WRITE_NEW), daily="03:00")
        data = json.loads(self.cli("status", "--json")[1])
        self.assertEqual(data["running"], [])
        self.assertFalse(data["runner_active"])
        self.assertEqual(data["pending"], 0)
        self.assertEqual(data["jobs"][0]["task"], "later")


def remove_git_dir(root):
    """Delete .git; on Windows its object files are read-only and rmtree needs them writable first."""
    for base, _, files in os.walk(root / ".git"):
        for name in files:  # files only: clearing a directory's execute bit would make it untraversable on Linux
            os.chmod(os.path.join(base, name), stat.S_IWRITE | stat.S_IREAD)
    shutil.rmtree(root / ".git")


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout.strip()


class CommitTests(FeatureCase):
    def setUp(self):
        super().setUp()
        git(self.root, "init", "-q")
        for key, value in (("user.name", "Test"), ("user.email", "test@example.com"), ("commit.gpgsign", "false")):
            git(self.root, "config", key, value)
        git(self.root, "add", "a.txt")
        git(self.root, "commit", "-q", "-m", "initial")

    def test_approve_commit_commits_exactly_the_runs_files(self):
        self.write("unrelated.txt", "staged by the user\n")
        git(self.root, "add", "unrelated.txt")
        code = "import pathlib; pathlib.Path('a.txt').write_text('changed\\n'); pathlib.Path('src').mkdir(); pathlib.Path('src/new.py').write_text('print(1)\\n'); print('Updated a.txt and added src/new.py.')"
        run = self.run_job(code)
        code, out = self.cli("approve", str(run["id"]), "--commit")
        self.assertEqual(code, 0)
        self.assertIn("committed as", out)
        self.assertEqual(sorted(git(self.root, "show", "--name-only", "--format=", "HEAD").splitlines()), ["a.txt", "src/new.py"])
        message = git(self.root, "log", "-1", "--format=%B")
        self.assertTrue(message.startswith("nightshift: improve things"))
        self.assertIn(f"Run #{run['id']}", message)
        self.assertIn("Agent summary: Updated a.txt and added src/new.py.", message)
        self.assertIn("unrelated.txt", git(self.root, "diff", "--cached", "--name-only"))  # still staged, not committed
        stored = state.load(self.root)["runs"][0]
        self.assertEqual((stored["review"], stored["commit"]), ("approved", git(self.root, "rev-parse", "--short", "HEAD")))

    def test_deletions_are_committed_and_a_custom_message_is_used(self):
        run = self.run_job("import pathlib; pathlib.Path('a.txt').unlink()")
        self.cli("approve", str(run["id"]), "--commit", "-m", "remove a.txt")
        self.assertEqual(git(self.root, "log", "-1", "--format=%s"), "remove a.txt")
        self.assertEqual(git(self.root, "show", "--name-status", "--format=", "HEAD"), "D\ta.txt")

    def test_it_refuses_when_the_files_were_edited_since_the_run(self):
        run = self.run_job("import pathlib; pathlib.Path('a.txt').write_text('agent\\n')")
        self.write("a.txt", "my own edit\n")
        with self.assertRaisesRegex(NightshiftError, "edited since the run: a.txt"):
            review.approve_run(self.root, run["id"], commit=True)
        self.assertEqual(state.load(self.root)["runs"][0]["review"], "pending")
        self.assertEqual(git(self.root, "log", "--oneline").count("\n"), 0)  # still only the initial commit

    def test_a_failing_commit_does_not_approve_the_run(self):
        run = self.run_job("import pathlib; pathlib.Path('a.txt').write_text('agent\\n')")
        hook = self.root / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho blocked by hook >&2\nexit 1\n")
        hook.chmod(0o755)
        if os.name == "nt":
            self.skipTest("shell hooks are not portable here")
        with self.assertRaisesRegex(NightshiftError, "git commit failed"):
            review.approve_run(self.root, run["id"], commit=True)
        self.assertEqual(state.load(self.root)["runs"][0]["review"], "pending")

    def test_not_a_git_repository(self):
        run = self.run_job("import pathlib; pathlib.Path('a.txt').write_text('agent\\n')")
        remove_git_dir(self.root)
        with self.assertRaises(NightshiftError):
            review.approve_run(self.root, run["id"], commit=True)
        self.assertEqual(state.load(self.root)["runs"][0]["review"], "pending")

    def test_the_dashboard_offers_and_performs_a_commit(self):
        run = self.run_job("import pathlib; pathlib.Path('a.txt').write_text('agent\\n')")
        page = web.render_page(self.root, "n")
        self.assertIn(f'data-act="commit/{run["id"]}"', page)
        import http.client
        server, token = web.make_server(self.root, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        conn.request("POST", f"/t/{token}/commit/{run['id']}", headers={"Host": f"127.0.0.1:{server.server_port}", "X-Nightshift": "1"})
        res = conn.getresponse()
        body = json.loads(res.read())
        self.assertEqual(res.status, 200)
        self.assertIn("committed as", body["message"])
        self.assertEqual(git(self.root, "log", "-1", "--format=%s").split(":")[0], "nightshift")

    def test_no_commit_button_outside_git(self):
        self.run_job("import pathlib; pathlib.Path('a.txt').write_text('agent\\n')")
        remove_git_dir(self.root)
        self.assertNotIn("data-act=\"commit/", web.render_page(self.root, "n"))
