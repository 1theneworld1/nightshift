import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import time
from unittest import mock

from nightshift import jobs, quota, runner, store
from nightshift.cli import main
from nightshift.store import NightshiftError
from tests.helpers import BaseTestCase


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class SnapshotTests(BaseTestCase):
    def test_scan_skips_ignored_folders_symlinks_and_huge_files(self):
        self.write("src/a.py", "1")
        self.write("node_modules/x.js", "2")
        self.write(".nightshift/leftover", "3")
        self.write(".git/config", "4")
        (self.root / "big.bin").write_bytes(b"0" * (store.MAX_FILE_BYTES + 1))
        try:
            (self.root / "link.py").symlink_to(self.root / "src" / "a.py")
        except (OSError, NotImplementedError):
            pass
        self.assertEqual(sorted(store.scan(self.root)), ["src/a.py"])

    def test_hash_cache_never_hides_a_content_change_with_the_same_size(self):
        self.write("a.txt", "1111")
        store.ensure_layout(self.root)
        first = store.scan(self.root)["a.txt"]
        self.write("a.txt", "2222")
        os.utime(self.root / "a.txt", (time.time() + 5, time.time() + 5))
        self.assertNotEqual(store.scan(self.root)["a.txt"], first)

    def test_restore_brings_back_overwritten_and_deleted_files(self):
        self.write("src/app.py", "print('ok')\n")
        self.write("notes.txt", "important\n")
        snap = store.take_snapshot(self.root, "baseline")
        self.write("src/app.py", "rm -rf everything\n")
        (self.root / "notes.txt").unlink()
        res = store.restore_snapshot(self.root, snap["id"])
        self.assertEqual(self.read("src/app.py"), "print('ok')\n")
        self.assertEqual(self.read("notes.txt"), "important\n")
        self.assertEqual(sorted(res["restored"]), ["notes.txt", "src/app.py"])

    def test_restore_can_itself_be_undone_through_its_safety_snapshot(self):
        self.write("a.txt", "keep-me")
        snap = store.take_snapshot(self.root)
        self.write("a.txt", "changed")
        res = store.restore_snapshot(self.root, snap["id"])
        self.assertEqual(self.read("a.txt"), "keep-me")
        store.restore_snapshot(self.root, res["safety_snapshot"])
        self.assertEqual(self.read("a.txt"), "changed")

    def test_new_files_are_reported_and_only_deleted_with_clean(self):
        self.write("a.txt", "1")
        snap = store.take_snapshot(self.root)
        self.write("later/new.txt", "new")
        res = store.restore_snapshot(self.root, snap["id"])
        self.assertEqual(res["new_since_snapshot"], ["later/new.txt"])
        self.assertTrue((self.root / "later" / "new.txt").exists())
        res = store.restore_snapshot(self.root, snap["id"], clean=True)
        self.assertEqual(res["cleaned"], ["later/new.txt"])
        self.assertFalse((self.root / "later").exists())

    def test_restore_refuses_unknown_snapshots_missing_blobs_and_escaping_paths(self):
        with self.assertRaises(NightshiftError):
            store.restore_snapshot(self.root, "nope")
        self.write("a.txt", "1")
        snap = store.take_snapshot(self.root)
        (self.root / ".nightshift" / "blobs" / snap["files"]["a.txt"]).unlink()
        with self.assertRaises(NightshiftError):
            store.restore_snapshot(self.root, snap["id"])
        evil = {"id": "evil", "created": time.time(), "label": "", "files": {"../escape.txt": sha("x")}}
        (self.root / ".nightshift" / "snapshots" / "evil.json").write_text(json.dumps(evil), encoding="utf-8")
        (self.root / ".nightshift" / "blobs" / sha("x")).write_text("x", encoding="utf-8")
        with self.assertRaises(NightshiftError):
            store.restore_snapshot(self.root, "evil")

    def test_prune_keeps_newest_and_protected_snapshots(self):
        ids = []
        for i in range(5):
            self.write("a.txt", f"v{i}")
            ids.append(store.take_snapshot(self.root, f"s{i}")["id"])
        res = store.prune_snapshots(self.root, keep=2, protect={ids[0]})
        kept = {s["id"] for s in store.list_snapshots(self.root)}
        self.assertEqual(kept, {ids[0], ids[3], ids[4]})
        self.assertEqual(res["removed_snapshots"], 2)
        self.assertTrue((self.root / ".nightshift" / "blobs" / sha("v0")).exists())  # needed by the protected one
        self.assertFalse((self.root / ".nightshift" / "blobs" / sha("v1")).exists())
        with self.assertRaises(NightshiftError):
            store.prune_snapshots(self.root, keep=0)

    def test_find_root_uses_the_nearest_parent_with_a_data_folder(self):
        (self.root / ".nightshift").mkdir()
        deep = self.root / "a" / "b"
        deep.mkdir(parents=True)
        self.assertEqual(store.find_root(deep), self.root)


class QuotaRecordingTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self._home = tempfile.TemporaryDirectory()
        patcher = mock.patch.dict(os.environ, {"NIGHTSHIFT_HOME": self._home.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._home.cleanup)
        for name in ("NIGHTSHIFT_5H_MAX", "NIGHTSHIFT_7D_MAX"):
            os.environ.pop(name, None)

    PAYLOAD = {
        "session_id": "s1",
        "model": {"display_name": "Sonnet"},
        "context_window": {"used_percentage": 41},
        "rate_limits": {
            "five_hour": {"used_percentage": 72, "resets_at": time.time() + 4000},
            "seven_day": {"used_percentage": 10, "resets_at": time.time() + 90000},
        },
    }

    def test_statusline_records_numbers_that_the_gate_then_uses(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(quota.statusline(json.dumps(self.PAYLOAD)), 0)
        line = out.getvalue().strip()
        self.assertIn("Sonnet", line)
        self.assertIn("ctx 41%", line)
        self.assertIn("5h 72%!", line)  # above the 60% background-run limit
        self.assertIn("7d 10%", line)
        self.assertNotIn("7d 10%!", line)
        self.assertIn("5-hour quota 72%", quota.quota_block())
        with mock.patch.dict(os.environ, {"NIGHTSHIFT_5H_MAX": "90"}):
            self.assertIsNone(quota.quota_block())

    def test_quiet_mode_records_without_printing(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            quota.statusline(json.dumps(self.PAYLOAD), quiet=True)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(quota.read_json(quota.usage_file(), {})["five_hour_pct"], 72)

    def test_garbage_input_never_crashes(self):
        for raw in ("", "not json", "[1,2]", "null"):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(quota.statusline(raw), 0)

    def test_stdin_entry_point(self):
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(json.dumps(self.PAYLOAD))), contextlib.redirect_stdout(out):
            self.assertEqual(main(["statusline"]), 0)
        self.assertIn("5h 72%!", out.getvalue())


class CliExtrasTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self._home = tempfile.TemporaryDirectory()
        patcher = mock.patch.dict(os.environ, {"NIGHTSHIFT_HOME": self._home.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._home.cleanup)

    def cli(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["--root", str(self.root), *argv])
        return code, buf.getvalue()

    def test_rules_are_listed_removed_and_injected_into_the_prompt(self):
        self.assertIn("no rules", self.cli("rule", "list")[1])
        self.assertIn("rule 1 added", self.cli("rule", "add", "NEVER touch schema.prisma")[1])
        self.assertIn("1. NEVER touch schema.prisma", self.cli("rule", "list")[1])
        job = jobs.add_job(self.root, "x")
        self.assertIn("NEVER touch schema.prisma", runner.build_prompt(self.root, job))
        self.assertIn("removed: NEVER touch schema.prisma", self.cli("rule", "rm", "1")[1])
        self.assertNotIn("PINNED RULES", runner.build_prompt(self.root, job))
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            self.assertEqual(self.cli("rule", "rm", "9")[0], 1)
        self.assertIn("invalid rule number", buf.getvalue())

    def test_failed_work_can_be_brought_back_with_restore(self):
        self.write("a.txt", "orig")
        code = "import pathlib,sys; pathlib.Path('a.txt').write_text('partial'); sys.exit(1)"
        jobs.add_job(self.root, "x", agent=[sys.executable, "-c", code, "{prompt}"])
        run = runner.run_due(self.root)[0]["run"]
        self.assertEqual(self.read("a.txt"), "orig")
        self.assertIn(run["post_snapshot"], self.cli("snapshots")[1])
        code, out = self.cli("restore", run["post_snapshot"])
        self.assertEqual(code, 0)
        self.assertIn("safety snapshot before restore", out)
        self.assertEqual(self.read("a.txt"), "partial")

    def test_empty_queue_messages_and_version(self):
        self.assertIn("no jobs", self.cli("list")[1])
        self.assertIn("nothing due", self.cli("run")[1])
        self.assertIn("no snapshots", self.cli("snapshots")[1])
        with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()):
            main(["--version"])
