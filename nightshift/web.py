"""A local web dashboard: the morning review queue with diffs, and one-click approve / undo / stop.

Security model (the page can change your files, so it is strict):
- it binds to 127.0.0.1 only and every URL contains a random token;
- the Host header must be loopback with our port (defeats DNS rebinding);
- changes are POST-only and need a custom header, which a foreign web page cannot send without a CORS preflight;
- a strict Content-Security-Policy with a per-response nonce, and all dynamic text is HTML-escaped.
"""
from __future__ import annotations

import html
import http.server
import json
import re
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__, diffs, jobs, quota, review, risk, runner, state, store
from .store import NightshiftError
from .util import fmt_dur, fmt_time, short

MAX_LINES_PER_FILE = 400
MAX_LINES_TOTAL = 3000
_LOOPBACK = {"127.0.0.1", "localhost"}
_ROUTE = re.compile(r"^/t/([A-Za-z0-9_-]+)(/.*)?$")

CSS = """
:root{--bg:#f5f6f8;--card:#fff;--text:#15181e;--muted:#5b6473;--line:#e2e5ea;--accent:#4f46e5;
--green:#117a3b;--green-bg:#e2f5e9;--amber:#8a5700;--amber-bg:#fff1d2;--red:#b42318;--red-bg:#fde7e4;--blue:#1d4ed8;--blue-bg:#e4ecff;
--add-bg:#e4f6ea;--del-bg:#fde8e8;--hdr:#eceff5;--code:#f0f2f6}
@media (prefers-color-scheme:dark){:root{--bg:#0e1014;--card:#161a21;--text:#e7e9ee;--muted:#98a1b0;--line:#252a34;--accent:#8e90fa;
--green:#58d08a;--green-bg:#10301e;--amber:#f0b955;--amber-bg:#352a0c;--red:#ff8b80;--red-bg:#3a1613;--blue:#8fb0ff;--blue-bg:#14224a;
--add-bg:#0f2a1a;--del-bg:#34151a;--hdr:#1c2230;--code:#1b2029}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:980px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:22px;margin:0;letter-spacing:-.2px}h1 small{font-weight:500;color:var(--muted);margin-left:8px;font-size:15px}
h2{font-size:13px;text-transform:uppercase;letter-spacing:.8px;color:var(--muted);margin:30px 0 10px}
.meta{color:var(--muted);font-size:13px}.top{display:flex;justify-content:space-between;align-items:flex-end;gap:12px;flex-wrap:wrap}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:18px 0 0}
.stat{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px}.stat b{display:block;font-size:24px;line-height:1.1}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px;margin:0 0 14px}
.row{display:flex;justify-content:space-between;gap:14px;align-items:flex-start;flex-wrap:wrap}.title{font-size:16px;min-width:0;overflow-wrap:anywhere}
.badge{display:inline-block;border-radius:999px;padding:1px 9px;font-size:12px;font-weight:600;margin-right:6px;vertical-align:1px;white-space:nowrap}
.low,.passed,.ok,.approved{background:var(--green-bg);color:var(--green)}.medium,.warn,.timeout,.stopped,.interrupted{background:var(--amber-bg);color:var(--amber)}
.high,.failed,.error,.rejected{background:var(--red-bg);color:var(--red)}.review,.info{background:var(--blue-bg);color:var(--blue)}
.says{margin:10px 0 0;color:var(--muted);font-size:13.5px;overflow-wrap:anywhere}.says strong{color:var(--text)}
.chips{margin:8px 0 0;display:flex;gap:6px;flex-wrap:wrap}.chip{background:var(--code);border-radius:8px;padding:2px 9px;font-size:12.5px;color:var(--muted)}
.chip.warn{background:var(--amber-bg);color:var(--amber)}.chip.bad{background:var(--red-bg);color:var(--red)}
button{font:inherit;font-weight:600;border:1px solid var(--line);background:var(--card);color:var(--text);border-radius:9px;padding:6px 14px;cursor:pointer}
button.go{background:var(--accent);border-color:var(--accent);color:#fff}button.bad{color:var(--red)}button:disabled{opacity:.5;cursor:wait}
details{margin-top:12px}summary{cursor:pointer;color:var(--muted);font-size:13.5px;font-weight:600}
.file{border:1px solid var(--line);border-radius:10px;margin:8px 0;overflow:hidden}
.fname{background:var(--hdr);padding:6px 12px;font:600 13px ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;overflow-wrap:anywhere}
.plus{color:var(--green)}.minus{color:var(--red)}
pre.diff{margin:0;overflow-x:auto;font:12.5px/1.45 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
pre.diff span{display:block;padding:0 12px;white-space:pre}.add{background:var(--add-bg)}.del{background:var(--del-bg)}.hunk{color:var(--blue);background:var(--hdr)}
.note{padding:8px 12px;color:var(--muted);font-size:13px}
.empty{color:var(--muted);padding:14px 0}table{width:100%;border-collapse:collapse;font-size:14px}td{padding:7px 8px;border-top:1px solid var(--line);vertical-align:top}
td.id{white-space:nowrap;color:var(--muted)}footer{margin-top:40px;color:var(--muted);font-size:12.5px}footer a{color:inherit}#toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:var(--text);color:var(--bg);padding:10px 18px;border-radius:10px;font-weight:600;opacity:0;pointer-events:none;transition:opacity .2s;max-width:90vw}#toast.show{opacity:1}#toast.err{background:var(--red);color:#fff}
.banner{background:var(--amber-bg);color:var(--amber);padding:10px 14px;border-radius:10px;margin-top:14px;display:flex;justify-content:space-between;gap:10px;align-items:center}
"""

JS = """
const base = location.pathname.replace(/\\/?$/, '/');
const toast = (msg, bad) => {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.className = 'show' + (bad ? ' err' : '');
};
async function act(path, btn) {
  btn.disabled = true;
  let res, data = {};
  try { res = await fetch(base + path, {method: 'POST', headers: {'X-Nightshift': '1'}}); data = await res.json(); }
  catch (e) { toast('Request failed: ' + e, true); btn.disabled = false; return; }
  if (!res.ok) { toast(data.error || 'Request failed', true); btn.disabled = false; return; }
  toast(data.message || 'Done');
  setTimeout(() => location.reload(), 1300);
}
document.addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-act]');
  if (!btn) return;
  const ask = btn.dataset.confirm;
  if (ask && !confirm(ask)) return;
  act(btn.dataset.act, btn);
});
setInterval(() => { if (!document.querySelector('details[open]') && !document.querySelector('#toast.show')) location.reload(); }, 20000);
"""


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def _badge(text: str, cls: str) -> str:
    return f'<span class="badge {esc(cls)}">{esc(text)}</span>'


def _diff_html(file_diffs: list[dict], budget: list[int]) -> str:
    parts = []
    for d in file_diffs:
        head = (f'<div class="fname">{_badge(d["status"], "info")}{esc(d["path"])} '
                f'<span class="plus">+{d["added"]}</span> <span class="minus">&minus;{d["removed"]}</span></div>')
        if d["note"]:
            body = f'<div class="note">{esc(d["note"])}</div>'
        else:
            body_lines = d["lines"][2:]  # skip the ---/+++ headers; the file name is shown above
            spans = []
            for ln in body_lines[:MAX_LINES_PER_FILE]:
                if budget[0] <= 0:
                    break
                budget[0] -= 1
                cls = "hunk" if ln.startswith("@@") else "add" if ln.startswith("+") else "del" if ln.startswith("-") else ""
                spans.append(f'<span class="{cls}">{esc(ln) or " "}</span>')
            hidden = len(body_lines) - len(spans)
            body = '<pre class="diff">' + "".join(spans) + "</pre>"
            if hidden > 0:
                body += f'<div class="note">&hellip; {hidden} more lines, see <code>nightshift diff</code></div>'
        parts.append(f'<div class="file">{head}{body}</div>')
    return "".join(parts)


def _review_card(root: Path, run: dict, budget: list[int], can_commit: bool = False) -> str:
    r, st, v = run.get("risk") or {}, run.get("stat") or {}, run.get("verify")
    level = r.get("level", "unknown")
    meta = []
    if st:
        meta.append(f'<span class="plus">+{st["added"]}</span> <span class="minus">&minus;{st["removed"]}</span> lines in {st["files"]} file(s)')
    if v:
        meta.append(_badge(f"verify {v['result']}", v["result"]))
    if run.get("duration"):
        meta.append(esc(fmt_dur(run["duration"])))
    chip_class = {"high": " bad", "medium": " warn"}.get(level, "")
    chips = "".join(f'<span class="chip{chip_class}">{esc(why)}</span>' for why in r.get("reasons", []))
    if run["violations"]:
        chips += f'<span class="chip warn">blocked out-of-scope: {esc(", ".join(run["violations"][:4]))}</span>'
    try:
        body = _diff_html(diffs.run_diff(root, run), budget)
    except OSError:
        body = '<div class="note">diff unavailable</div>'
    rid = int(run["id"])
    says = f'<p class="says"><strong>Agent:</strong> {esc(run["summary"])}</p>' if run.get("summary") else ""
    commit_button = f'<button data-act="commit/{rid}" data-confirm="Commit exactly the files run #{rid} changed?">Commit</button> ' if can_commit else ""
    return (
        f'<article class="card" id="run-{rid}"><div class="row">'
        f'<div class="title">{_badge(level + " risk", level)}<strong>#{rid}</strong> {esc(short(run["task"], 90))}</div>'
        f'<div><button class="go" data-act="approve/{rid}">Approve</button> {commit_button}'
        f'<button class="bad" data-act="reject/{rid}" data-confirm="Undo everything run #{rid} changed?">Undo</button></div></div>'
        f'<div class="meta">{" &middot; ".join(meta)}</div>'
        f'<div class="chips">{chips}</div>{says}'
        f'<details{" open" if st and st.get("files", 9) <= 2 and level == "low" else ""}><summary>Changes ({len(run["changes"])} file(s))</summary>{body}</details>'
        f'</article>'
    )


def render_page(root: Path, nonce: str, now: float | None = None) -> str:
    now = time.time() if now is None else now
    data = state.load(root)
    pending = sorted((r for r in data["runs"] if r["review"] == "pending"), key=lambda r: (risk.rank(r), r["id"]))
    running = [r for r in data["runs"] if r["status"] == "running"]
    active = (store.data_dir(root) / "run.lock").is_file()
    since = now - 24 * 3600
    recent = [r for r in reversed(data["runs"]) if r["review"] != "pending" and r["status"] != "running" and (r["finished"] or 0) >= since][:10]
    queue = [j for j in data["jobs"] if j["enabled"]]
    budget = [MAX_LINES_TOTAL]

    banner = ""
    if running and active:
        r = running[0]
        banner = (f'<div class="banner"><span>Running now: <strong>#{int(r["id"])}</strong> {esc(short(r["task"], 70))} '
                  f'for {esc(fmt_dur(now - r["started"]))}</span>'
                  f'<button class="bad" data-act="stop" data-confirm="Stop the agent? Its changes will be rolled back.">Stop</button></div>')

    can_commit = bool(pending) and store.git(root, "rev-parse", "--is-inside-work-tree") == "true"
    review_html = "".join(_review_card(root, r, budget, can_commit) for r in pending) or '<div class="empty">Nothing awaiting review. Sleep well.</div>'
    rows = "".join(
        f'<tr><td class="id">#{int(r["id"])}</td><td>{_badge(*([r["review"]] * 2 if r["review"] in ("approved", "rejected") else [r["status"]] * 2))}{esc(short(r["task"], 80))}'
        f'<div class="meta">{esc(r["reason"] or review.summary(r))}</div></td></tr>'
        for r in recent
    )
    recent_html = f"<table>{rows}</table>" if rows else '<div class="empty">No other runs in the last 24 hours.</div>'
    jobs_html = "".join(
        f'<tr><td class="id">#{int(j["id"])}</td><td>{esc(short(j["task"], 80))}'
        f'<div class="meta">{esc("deferred: " + j["deferred"]) if j.get("deferred") else "next " + esc(fmt_time(j["next_run"]))}</div></td></tr>'
        for j in sorted(queue, key=lambda j: (j["next_run"] or 0, j["id"]))
    )
    jobs_html = f"<table>{jobs_html}</table>" if jobs_html else '<div class="empty">No active jobs.</div>'

    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">'
        f'<title>nightshift</title><style nonce="{nonce}">{CSS}</style></head><body><main>'
        f'<div class="top"><h1>nightshift<small>morning brief</small></h1>'
        f'<div class="meta">{esc(fmt_time(now))} &middot; quota {esc(quota.quota_summary(now))}</div></div>'
        f'{banner}'
        f'<div class="stats"><div class="stat"><b>{len(pending)}</b><span class="meta">awaiting review</span></div>'
        f'<div class="stat"><b>{len(recent)}</b><span class="meta">other runs (24h)</span></div>'
        f'<div class="stat"><b>{len(queue)}</b><span class="meta">active jobs</span></div></div>'
        f'<h2>Review queue &middot; lowest risk first</h2>{review_html}'
        f'<h2>Other runs</h2><div class="card">{recent_html}</div>'
        f'<h2>Jobs</h2><div class="card">{jobs_html}</div>'
        f'<div id="toast" role="status" aria-live="polite"></div>'
        f'<footer>Local only &middot; nightshift {esc(__version__)} &middot; '
        f'<a href="">reload</a></footer></main>'
        f'<script nonce="{nonce}">{JS}</script></body></html>'
    )


def state_json(root: Path) -> dict:
    data = state.load(root)
    return {
        "pending": [{"id": r["id"], "task": r["task"], "risk": (r.get("risk") or {}).get("level"), "files": len(r["changes"])}
                    for r in sorted((r for r in data["runs"] if r["review"] == "pending"), key=lambda r: (risk.rank(r), r["id"]))],
        "running": [r["id"] for r in data["runs"] if r["status"] == "running"],
        "jobs": [j["id"] for j in data["jobs"] if j["enabled"]],
    }


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True  # an idle browser connection must never block the dashboard
    root: Path
    token: str


class _Handler(http.server.BaseHTTPRequestHandler):
    server: _Server
    server_version = "nightshift"

    def log_message(self, *args) -> None:  # keep the terminal quiet
        pass

    # -- plumbing
    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: dict) -> None:
        self._send(code, json.dumps(payload).encode(), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        host = self.headers.get("Host", "")
        name, _, port = host.rpartition(":")
        return name in _LOOPBACK and port == str(self.server.server_port)

    def _route(self) -> str | None:
        """The path below the token, or None (after answering) when the request must be refused."""
        if not self._host_ok():
            self._json(403, {"error": "forbidden host"})
            return None
        m = _ROUTE.match(urlsplit(self.path).path)
        if not m or not secrets.compare_digest(m.group(1), self.server.token):
            self._json(404, {"error": "not found"})
            return None
        return m.group(2) or "/"

    # -- GET
    def do_GET(self) -> None:
        route = self._route()
        if route is None:
            return
        root = self.server.root
        try:
            if route == "/":
                nonce = secrets.token_urlsafe(16)
                csp = (f"default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; "
                       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
                self._send(200, render_page(root, nonce).encode(), "text/html; charset=utf-8", {"Content-Security-Policy": csp})
            elif route == "/state.json":
                self._json(200, state_json(root))
            else:
                self._json(404, {"error": "not found"})
        except NightshiftError as exc:
            self._json(500, {"error": str(exc)})

    # -- POST
    def do_POST(self) -> None:
        route = self._route()
        if route is None:
            return
        if self.headers.get("X-Nightshift") != "1":
            self._json(403, {"error": "missing X-Nightshift header"})
            return
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            self._json(403, {"error": "cross-origin request refused"})
            return
        root = self.server.root
        m = re.match(r"^/(approve|reject|commit)/(\d+)$", route)
        try:
            if m and m.group(1) in ("approve", "commit"):
                run = review.approve_run(root, int(m.group(2)), commit=m.group(1) == "commit")
                note = f" and committed as {run['commit']}" if run.get("commit") else ""
                self._json(200, {"ok": True, "message": f"run #{run['id']} approved: changes kept{note}"})
            elif m:
                res = review.reject_run(root, int(m.group(2)))
                note = f" {len(res['conflicts'])} file(s) were edited since the run and were kept." if res["conflicts"] else ""
                self._json(200, {"ok": True, "message": f"run #{m.group(2)} rolled back: {len(res['reverted'])} files restored.{note}"})
            elif route == "/stop":
                ids = runner.stop(root)
                self._json(200, {"ok": True, "message": "stopping run " + ", ".join(f"#{i}" for i in ids)})
            else:
                self._json(404, {"error": "not found"})
        except NightshiftError as exc:
            self._json(400, {"error": str(exc)})


def make_server(root: Path, port: int = 0) -> tuple[_Server, str]:
    """A dashboard server bound to 127.0.0.1 (port 0 = any free port) and its secret URL token."""
    server = _Server(("127.0.0.1", port), _Handler)
    server.root = Path(root)
    server.token = secrets.token_urlsafe(24)
    return server, server.token


def url(server: _Server) -> str:
    return f"http://127.0.0.1:{server.server_port}/t/{server.token}/"
