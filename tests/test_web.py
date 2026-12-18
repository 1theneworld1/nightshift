import contextlib
import http.client
import io
import json
import os
import re
import threading
import time
from unittest import mock

from nightshift import diffs, jobs, review, runner, state, web
from nightshift.cli import main
from tests.helpers import BaseTestCase
from tests.test_features import FeatureCase, WRITE_NEW, agent

EVIL_TASK = "<img src=x onerror=alert(1)>"
# Windows forbids "<" in file names, so there the name only carries characters that need escaping too.
EVIL_NAME = "x&b'.txt" if os.name == "nt" else "x<b>.txt"
EVIL_NAME_ESCAPED = "x&amp;b&#x27;.txt" if os.name == "nt" else "x&lt;b&gt;.txt"
EVIL_FILE = f"import pathlib; pathlib.Path({EVIL_NAME!r}).write_text('<script>alert(\"pwn\")</script>\\n')"


class WebCase(FeatureCase):
    def setUp(self):
        super().setUp()
        self.server, self.token = web.make_server(self.root, 0)
        self.port = self.server.server_port
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, headers=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = {"Host": host or f"127.0.0.1:{self.port}", **(headers or {})}
        conn.request(method, path, headers=hdrs)
        res = conn.getresponse()
        body = res.read()
        conn.close()
        return res, body

    def base(self):
        return f"/t/{self.token}"

    def post(self, route, **kw):
        return self.request("POST", f"{self.base()}{route}", headers={"X-Nightshift": "1"}, **kw)

    @staticmethod
    def forbidden_attributes(page):
        from html.parser import HTMLParser

        found = []

        class Scan(HTMLParser):
            def handle_starttag(self, tag, attrs):
                found.extend((tag, k) for k, _ in attrs if k == "style" or k.startswith("on"))

        Scan().feed(page)
        return found

    def page(self):
        res, body = self.request("GET", f"{self.base()}/")
        self.assertEqual(res.status, 200)
        return body.decode()


class AccessControlTests(WebCase):
    def test_binds_to_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertIn(f"127.0.0.1:{self.port}/t/{self.token}/", web.url(self.server))

    def test_the_token_is_required(self):
        for path in ("/", "/t/wrong/", "/t/", f"/x/{self.token}/", f"/t/{self.token}x/"):
            res, _ = self.request("GET", path)
            self.assertEqual(res.status, 404, path)
        res, _ = self.request("GET", f"{self.base()}/")
        self.assertEqual(res.status, 200)
        res, _ = self.request("GET", self.base())  # no trailing slash is fine
        self.assertEqual(res.status, 200)

    def test_foreign_host_headers_are_refused_even_with_the_token(self):
        for host in ("evil.example", f"evil.example:{self.port}", "127.0.0.1", "127.0.0.1:1", f"localhost.evil.example:{self.port}", ""):
            res, _ = self.request("GET", f"{self.base()}/", host=host or "x")
            self.assertEqual(res.status, 403, host)
        res, _ = self.request("GET", f"{self.base()}/", host=f"localhost:{self.port}")
        self.assertEqual(res.status, 200)

    def test_changes_need_post_and_the_custom_header(self):
        self.run_job(WRITE_NEW)
        res, _ = self.request("GET", f"{self.base()}/approve/1")
        self.assertEqual(res.status, 404)
        res, body = self.request("POST", f"{self.base()}/approve/1")
        self.assertEqual(res.status, 403)
        self.assertIn("X-Nightshift", json.loads(body)["error"])
        self.assertEqual(state.load(self.root)["runs"][0]["review"], "pending")

    def test_cross_origin_posts_are_refused(self):
        self.run_job(WRITE_NEW)
        res, _ = self.request("POST", f"{self.base()}/approve/1", headers={"X-Nightshift": "1", "Origin": "https://evil.example"})
        self.assertEqual(res.status, 403)
        self.assertEqual(state.load(self.root)["runs"][0]["review"], "pending")
        res, _ = self.request("POST", f"{self.base()}/approve/1",
                              headers={"X-Nightshift": "1", "Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(res.status, 200)

    def test_security_headers(self):
        res, body = self.request("GET", f"{self.base()}/")
        csp = res.getheader("Content-Security-Policy")
        nonce = re.search(r"script-src 'nonce-([^']+)'", csp).group(1)
        self.assertIn("default-src 'none'", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn(f'nonce="{nonce}"', body.decode())
        self.assertEqual(res.getheader("X-Content-Type-Options"), "nosniff")
        self.assertEqual(res.getheader("Cache-Control"), "no-store")
        _, body2 = self.request("GET", f"{self.base()}/")
        self.assertNotIn(f'nonce="{nonce}"', body2.decode())  # a fresh nonce for every response


class PageTests(WebCase):
    def test_empty_queue(self):
        page = self.page()
        self.assertIn("Nothing awaiting review", page)
        self.assertIn("No active jobs", page)

    def test_everything_dynamic_is_escaped(self):
        jobs.add_job(self.root, EVIL_TASK, agent=agent(EVIL_FILE))
        run = runner.run_due(self.root)[0]["run"]
        self.assertEqual(run["status"], "review")
        page = self.page()
        self.assertNotIn(EVIL_TASK, page)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", page)
        self.assertNotIn("<script>alert", page)
        self.assertIn("&lt;script&gt;alert(&quot;pwn&quot;)&lt;/script&gt;", page)
        self.assertIn(EVIL_NAME_ESCAPED, page)
        self.assertEqual(len(re.findall(r"<script", page)), 1)  # only our own nonce'd script
        self.assertEqual(self.forbidden_attributes(page), [])  # the CSP forbids inline styles and event handlers

    def test_feedback_uses_an_inline_toast_not_blocking_alerts(self):
        page = self.page()
        self.assertIn('id="toast"', page)
        self.assertNotIn("alert(", page)

    def test_queue_is_sorted_by_risk_and_shows_the_diff(self):
        risky = self.run_job("import pathlib; pathlib.Path('package.json').write_text('{}')")
        calm = self.run_job(WRITE_NEW)
        page = self.page()
        self.assertLess(page.index(f'id="run-{calm["id"]}"'), page.index(f'id="run-{risky["id"]}"'))
        self.assertIn("low risk", page)
        self.assertIn("medium risk", page)
        self.assertIn("touches package.json", page)
        self.assertIn('<span class="add">+print(1)</span>', page)
        self.assertIn("src/new.py", page)

    def test_diff_lines_that_look_like_headers_are_still_shown_and_counted(self):
        self.write("doc.md", "---\ntitle: x\n---\nbody\n")
        run = self.run_job("import pathlib; pathlib.Path('doc.md').write_text('title: x\\nbody\\n')")
        d = diffs.run_diff(self.root, run)[0]
        self.assertEqual((d["added"], d["removed"]), (0, 2))
        page = self.page()
        self.assertEqual(page.count('<span class="del">----</span>'), 2)
        self.assertIn("&minus;2", page)

    def test_long_diffs_are_truncated_with_a_pointer_to_the_cli(self):
        code = "import pathlib; pathlib.Path('big.txt').write_text(''.join(f'line {i}\\n' for i in range(1000)))"
        self.run_job(code)
        page = self.page()
        self.assertEqual(page.count('<span class="hunk">'), 1)
        self.assertEqual(page.count('<span class="add">'), web.MAX_LINES_PER_FILE - 1)  # one of the shown lines is the @@ header
        self.assertIn("601 more lines, see", page)

    def test_state_json(self):
        run = self.run_job(WRITE_NEW)
        res, body = self.request("GET", f"{self.base()}/state.json")
        data = json.loads(body)
        self.assertEqual(res.status, 200)
        self.assertEqual(data["pending"], [{"id": run["id"], "task": "improve things", "risk": "low", "files": 1}])
        self.assertEqual(data["running"], [])


class ActionTests(WebCase):
    def test_approve_keeps_the_changes(self):
        run = self.run_job(WRITE_NEW)
        res, body = self.post(f"/approve/{run['id']}")
        self.assertEqual(res.status, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.assertEqual(state.load(self.root)["runs"][0]["review"], "approved")
        self.assertIn("[approved]", review.run_line(state.load(self.root)["runs"][0]))
        self.assertTrue((self.root / "src" / "new.py").exists())
        page = self.page()
        self.assertIn("Nothing awaiting review", page)
        self.assertIn('<span class="badge approved">approved</span>improve things', page)  # reviewed runs show their review state

    def test_undo_rolls_back_and_never_overwrites_newer_edits(self):
        run = self.run_job("import pathlib; pathlib.Path('a.txt').write_text('agent'); pathlib.Path('b.txt').write_text('new')")
        (self.root / "a.txt").write_text("human edit\n")
        res, body = self.post(f"/reject/{run['id']}")
        self.assertEqual(res.status, 200)
        self.assertIn("kept", json.loads(body)["message"])
        self.assertFalse((self.root / "b.txt").exists())
        self.assertEqual(self.read("a.txt"), "human edit\n")
        self.assertEqual(state.load(self.root)["runs"][0]["review"], "rejected")

    def test_errors_are_reported_as_json(self):
        for route in ("/approve/99", "/reject/99", "/stop"):
            res, body = self.post(route)
            self.assertEqual(res.status, 400, route)
            self.assertTrue(json.loads(body)["error"])
        res, _ = self.post("/approve/abc")
        self.assertEqual(res.status, 404)
        run = self.run_job(WRITE_NEW)
        self.post(f"/approve/{run['id']}")
        res, body = self.post(f"/approve/{run['id']}")
        self.assertEqual(res.status, 400)
        self.assertIn("nothing awaiting review", json.loads(body)["error"])

    def test_stop_kills_a_running_agent_from_the_dashboard(self):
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
        page = self.page()
        self.assertIn("Running now", page)
        self.assertIn('data-act="stop"', page)
        res, body = self.post("/stop")
        self.assertEqual(res.status, 200)
        self.assertIn("stopping run", json.loads(body)["message"])
        worker.join(30)
        self.assertFalse(worker.is_alive())
        self.assertEqual(box["results"][0]["run"]["status"], "stopped")
        self.assertEqual(self.read("a.txt"), "orig\n")


class ServeCommandTests(BaseTestCase):
    def test_serve_prints_a_local_link_and_exits_cleanly_on_ctrl_c(self):
        buf = io.StringIO()
        with mock.patch.object(web._Server, "serve_forever", side_effect=KeyboardInterrupt), contextlib.redirect_stdout(buf):
            code = main(["--root", str(self.root), "serve", "--port", "0"])
        self.assertEqual(code, 0)
        self.assertRegex(buf.getvalue(), r"http://127\.0\.0\.1:\d+/t/[A-Za-z0-9_-]{20,}/")

    def test_open_uses_the_browser(self):
        with mock.patch.object(web._Server, "serve_forever", side_effect=KeyboardInterrupt), \
                mock.patch("webbrowser.open") as opened, contextlib.redirect_stdout(io.StringIO()):
            main(["--root", str(self.root), "serve", "--open"])
        self.assertRegex(opened.call_args[0][0], r"^http://127\.0\.0\.1:\d+/t/")
