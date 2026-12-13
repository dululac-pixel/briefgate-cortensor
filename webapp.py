#!/usr/bin/env python3
"""BriefGate — a real hackathon-brief checking service.

Stdlib only. Deterministic verdicts come from briefgate.py
(audit_brief / specialist_audit); this module never invents a verdict.

Service features: landing page, free accounts (PBKDF2-hashed passwords,
hashed session tokens), per-user saved audit history in SQLite with full
detail view, real sample briefs, JSON/Markdown export.
Run:  python3 webapp.py            # PORT env, default 8000
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from briefgate import MAX_INPUT_BYTES, audit_brief, specialist_audit

ROOT = Path(__file__).resolve().parent
SAMPLES = {
    "cortensor": ("Cortensor Hackathon #5 (sample)", "sample-brief.md", "GAS"),
    "full": ("Complete brief", "examples/full-brief.md", "GAS"),
    "fee": ("Entry-fee brief", "examples/fee-brief.md", "BUNUH"),
    "kyc": ("Upfront-KYC brief", "examples/kyc-upfront-brief.md", "PANTAU"),
    "nocrypto": ("No crypto rail", "examples/no-crypto-brief.md", "PANTAU"),
}

ISSUE_STATUS = [
    {"ref": "#1129", "state": "reply posted",
     "note": "Maintainer feedback applied: structured per-turn results are kept and partial multi-agent runs exit non-zero."},
    {"ref": "#1130", "state": "reply posted",
     "note": "Tool-only prompt behaviour clarified with the maintainer; deterministic verdict stays the source of truth."},
    {"ref": "multi-agent", "state": "partial (honest)",
     "note": "Real-model run: prize + risk specialists narrated correctly; submission agent and coordinator did not complete cleanly. The deterministic 3-specialist split is fully tested offline."},
]

SESSION_DAYS = 30
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _db_path() -> str:
    env = os.environ.get("BRIEFGATE_DB")
    if env:
        return env
    local = ROOT / "briefgate.db"
    try:
        local.touch(exist_ok=True)
        return str(local)
    except OSError:
        return "/tmp/briefgate.db"


class Store:
    """SQLite store: users, sessions, saved audits. Thread-safe."""

    def __init__(self, path: str | None = None):
        self.path = path or _db_path()
        self._lock = threading.Lock()
        self._init()

    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self):
        with self._lock, self._conn() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS users(
              id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL,
              name TEXT NOT NULL, pw_hash TEXT NOT NULL, created INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(
              token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL,
              expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS audits(
              id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
              title TEXT NOT NULL, brief TEXT NOT NULL, verdict TEXT NOT NULL,
              summary TEXT NOT NULL, result TEXT NOT NULL, created INTEGER NOT NULL);
            """)

    @staticmethod
    def _hash_pw(password: str, salt: bytes | None = None) -> str:
        salt = salt or secrets.token_bytes(16)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
        return salt.hex() + "$" + dk.hex()

    def create_user(self, email: str, name: str, password: str) -> dict:
        email = email.strip().lower()
        if not EMAIL_RE.match(email):
            raise ValueError("Enter a valid email address.")
        if len(password) < 8:
            raise ValueError("Password must be at least 8 characters.")
        name = (name or email.split("@")[0]).strip()[:60]
        with self._lock, self._conn() as c:
            try:
                cur = c.execute(
                    "INSERT INTO users(email,name,pw_hash,created) VALUES(?,?,?,?)",
                    (email, name, self._hash_pw(password), int(time.time())))
            except sqlite3.IntegrityError:
                raise ValueError("An account with that email already exists — log in instead.")
            return {"id": cur.lastrowid, "email": email, "name": name}

    def verify_user(self, email: str, password: str) -> dict | None:
        with self._lock, self._conn() as c:
            row = c.execute("SELECT * FROM users WHERE email=?",
                            (email.strip().lower(),)).fetchone()
        if not row:
            self._hash_pw(password)  # blunt timing difference
            return None
        salt_hex, _ = row["pw_hash"].split("$", 1)
        candidate = self._hash_pw(password, bytes.fromhex(salt_hex))
        if not hmac.compare_digest(candidate, row["pw_hash"]):
            return None
        return {"id": row["id"], "email": row["email"], "name": row["name"]}

    def create_session(self, user_id: int) -> str:
        token = secrets.token_urlsafe(32)
        th = hashlib.sha256(token.encode()).hexdigest()
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO sessions VALUES(?,?,?)",
                      (th, user_id, int(time.time()) + SESSION_DAYS * 86400))
        return token

    def user_for_token(self, token: str | None) -> dict | None:
        if not token:
            return None
        th = hashlib.sha256(token.encode()).hexdigest()
        with self._lock, self._conn() as c:
            row = c.execute(
                "SELECT u.id,u.email,u.name FROM sessions s JOIN users u ON u.id=s.user_id "
                "WHERE s.token_hash=? AND s.expires>?", (th, int(time.time()))).fetchone()
        return dict(row) if row else None

    def delete_session(self, token: str | None):
        if token:
            th = hashlib.sha256(token.encode()).hexdigest()
            with self._lock, self._conn() as c:
                c.execute("DELETE FROM sessions WHERE token_hash=?", (th,))

    def save_audit(self, user_id: int, title: str, brief: str, payload: dict) -> dict:
        created = int(time.time())
        with self._lock, self._conn() as c:
            cur = c.execute(
                "INSERT INTO audits(user_id,title,brief,verdict,summary,result,created) "
                "VALUES(?,?,?,?,?,?,?)",
                (user_id, title[:120], brief, payload["audit"]["verdict"],
                 json.dumps(payload["audit"]["check_summary"]),
                 json.dumps(payload), created))
            aid = cur.lastrowid
        return {"id": aid, "at": _fmt_ts(created), "title": title[:120],
                "verdict": payload["audit"]["verdict"],
                "summary": payload["audit"]["check_summary"]}

    def list_audits(self, user_id: int, verdict: str = "", q: str = "") -> list:
        sql = "SELECT id,title,verdict,summary,created FROM audits WHERE user_id=?"
        args: list = [user_id]
        if verdict in ("GAS", "PANTAU", "BUNUH"):
            sql += " AND verdict=?"; args.append(verdict)
        if q:
            sql += " AND title LIKE ?"; args.append(f"%{q[:80]}%")
        sql += " ORDER BY id DESC LIMIT 100"
        with self._lock, self._conn() as c:
            rows = c.execute(sql, args).fetchall()
        return [{"id": r["id"], "at": _fmt_ts(r["created"]), "title": r["title"],
                 "verdict": r["verdict"], "summary": json.loads(r["summary"])}
                for r in rows]

    def get_audit(self, user_id: int, audit_id: int) -> dict | None:
        with self._lock, self._conn() as c:
            row = c.execute("SELECT * FROM audits WHERE id=? AND user_id=?",
                            (audit_id, user_id)).fetchone()
        if not row:
            return None
        return {"id": row["id"], "at": _fmt_ts(row["created"]), "title": row["title"],
                "brief": row["brief"], "result": json.loads(row["result"])}

    def delete_audit(self, user_id: int, audit_id: int) -> bool:
        with self._lock, self._conn() as c:
            cur = c.execute("DELETE FROM audits WHERE id=? AND user_id=?",
                            (audit_id, user_id))
            return cur.rowcount > 0

    def stats(self) -> dict:
        with self._lock, self._conn() as c:
            users = c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
            audits = c.execute("SELECT COUNT(*) n FROM audits").fetchone()["n"]
        return {"users": users, "saved_audits": audits}


def _fmt_ts(ts: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts))


STORE = Store()


class History:
    """Recent guest audits on this instance (in memory)."""

    def __init__(self, cap: int = 50):
        self._items: deque = deque(maxlen=cap)
        self._lock = threading.Lock()
        self._seq = 0

    def add(self, title: str, result: dict) -> dict:
        with self._lock:
            self._seq += 1
            entry = {"id": self._seq,
                     "at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
                     "title": title[:120] or "Untitled brief",
                     "verdict": result["verdict"],
                     "summary": result["check_summary"]}
            self._items.appendleft(entry)
            return entry

    def list(self) -> list:
        with self._lock:
            return list(self._items)


HISTORY = History()


def audit_payload(brief: str, title: str = "", user: dict | None = None) -> dict:
    if not isinstance(brief, str) or not brief.strip():
        raise ValueError("Paste a hackathon brief first — the text is empty.")
    if len(brief.encode("utf-8")) > MAX_INPUT_BYTES:
        raise ValueError(f"Brief is larger than the {MAX_INPUT_BYTES // 1000} KB limit.")
    result = audit_brief(brief)
    multi = specialist_audit(brief)
    clean_title = title.strip() or _first_line(brief)
    payload = {"audit": result, "multi_agent": multi, "title": clean_title}
    entry = HISTORY.add(clean_title, result)
    payload["history_entry"] = entry
    payload["saved"] = None
    if user:
        payload["saved"] = STORE.save_audit(user["id"], clean_title, brief, payload)
    payload["next_steps"] = _next_steps(result)
    return payload


def _next_steps(result: dict) -> list:
    steps = []
    for c in result["checks"]:
        if c["status"] in ("warn", "fail") and c.get("fix"):
            steps.append({"check": c["check"], "status": c["status"], "fix": c["fix"]})
    if result["verdict"] == "GAS" and not steps:
        steps.append({"check": "all", "status": "pass",
                      "fix": "No red flags in this text — confirm deadline and payout on the official page, then build."})
    return steps


def _first_line(brief: str) -> str:
    for line in brief.splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line
    return "Untitled brief"


def sample_text(key: str) -> str:
    if key not in SAMPLES:
        raise KeyError(key)
    return (ROOT / SAMPLES[key][1]).read_text(encoding="utf-8")


def report_markdown(title: str, payload: dict) -> str:
    a = payload["audit"]
    lines = [f"# BriefGate report — {title}", "",
             f"**Verdict: {a['verdict']}** — {a['why']}",
             f"Checks: {a['check_summary']['pass']} GAS · "
             f"{a['check_summary']['warn']} WARN · {a['check_summary']['fail']} FAIL", ""]
    for c in a["checks"]:
        lines.append(f"- **{c['check']}** [{c['status'].upper()}] {c.get('evidence','')}")
        if c.get("fix"):
            lines.append(f"  - Fix: {c['fix']}")
    lines += ["", "Rule-based: GAS means no red flag found in this text, not a guarantee."]
    return "\n".join(lines) + "\n"


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>BriefGate — check a hackathon brief before you build</title>
<meta name="description" content="Paste a hackathon brief. Eleven deterministic checks, three specialist agents, one verdict: GAS, PANTAU or BUNUH. Free account, saved history.">
<style>
:root{--ink:#101c33;--mut:#5b6b82;--line:#dbe3ee;--bg:#f3f6fb;--card:#fff;--gas:#0a7d4f;--gasbg:#e6f6ee;--warn:#9a6200;--warnbg:#fff3d6;--fail:#b42318;--failbg:#fdecea;--acc:#2456d6;--navy:#0b1730}
*{box-sizing:border-box}body{margin:0;font:16px/1.55 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:var(--ink);background:var(--bg)}
a{color:var(--acc)} .wrap{max-width:1140px;margin:0 auto;padding:0 20px}
header{background:linear-gradient(160deg,#0b1730,#14305e);color:#fff}
nav{display:flex;align-items:center;gap:16px;padding:16px 0;flex-wrap:wrap}
.logo{font-weight:850;font-size:23px}.logo span{color:#7db4ff}
nav a{color:#cfe0ff;text-decoration:none;font-size:14.5px}nav .sp{flex:1}
.btn{border:1px solid #3a5c94;background:transparent;color:#e6efff;border-radius:10px;padding:8px 16px;cursor:pointer;font:inherit;font-size:14.5px}
.btn.primary{background:#2f6bf0;border-color:#2f6bf0;color:#fff;font-weight:700}
.btn:hover{filter:brightness(1.12)} .who{color:#cfe0ff;font-size:14px}
.hero{display:grid;grid-template-columns:1.15fr .85fr;gap:34px;padding:44px 0 54px;align-items:center}
@media(max-width:880px){.hero{grid-template-columns:1fr}}
.hero h1{font-size:42px;line-height:1.12;margin:0 0 14px}.hero p{color:#c9dbfb;font-size:17.5px;margin:0 0 22px}
.hero .ctaRow{display:flex;gap:12px;flex-wrap:wrap}.big{padding:14px 26px;font-size:16.5px;border-radius:12px}
.stats{display:flex;gap:26px;margin-top:30px;flex-wrap:wrap}.stats b{font-size:24px;display:block}.stats span{color:#9db9e8;font-size:13px}
.mock{background:#fff;color:var(--ink);border-radius:16px;padding:20px;box-shadow:0 18px 44px rgba(0,0,0,.35)}
.mock .v{font-size:34px;font-weight:850;color:var(--gas)} .mock .bar{height:10px;border-radius:6px;background:linear-gradient(90deg,var(--gas) 72%,#e0a400 72% 100%);margin:12px 0}
.mock li{font-size:14px;color:var(--mut);margin:5px 0}.mock ul{padding-left:18px;margin:8px 0}
main{padding:30px 0 64px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:20px}
@media(max-width:880px){.grid{grid-template-columns:1fr}.hero h1{font-size:32px}}
.card{background:var(--card);border:1px solid var(--line);border-radius:15px;padding:22px;box-shadow:0 1px 3px rgba(16,28,51,.06)}
.card h2{margin:0 0 6px;font-size:20px}.sub{color:var(--mut);font-size:14px;margin:0 0 14px}
label{font-size:13px;font-weight:650;color:var(--mut);display:block;margin:12px 0 5px}
input,textarea,select{width:100%;border:1px solid var(--line);border-radius:10px;padding:11px 12px;font:inherit;background:#fbfcfe}
textarea{min-height:220px;resize:vertical;font-size:14px}
.samples{display:flex;gap:7px;flex-wrap:wrap;margin-top:10px}
.chip{border:1px solid var(--line);background:#fff;border-radius:999px;padding:6px 12px;cursor:pointer;font-size:13px;color:var(--ink)}
.chip:hover{border-color:var(--acc);color:var(--acc)}
.cta{margin-top:16px;width:100%;background:var(--acc);color:#fff;border:0;border-radius:11px;padding:14px;font-size:16px;font-weight:750;cursor:pointer}
.cta:disabled{opacity:.55;cursor:wait}
.err{display:none;margin-top:12px;background:var(--failbg);color:var(--fail);border-radius:10px;padding:10px 12px;font-size:14px}
.ok{display:none;margin-top:12px;background:var(--gasbg);color:var(--gas);border-radius:10px;padding:10px 12px;font-size:14px}
.verdict{border-radius:13px;padding:20px;display:none}.verdict .v{font-size:44px;font-weight:850;line-height:1}
.v-GAS{background:var(--gasbg);color:var(--gas)}.v-PANTAU{background:var(--warnbg);color:var(--warn)}.v-BUNUH{background:var(--failbg);color:var(--fail)}
.meter{height:12px;border-radius:7px;background:#e6ecf5;overflow:hidden;display:flex;margin:14px 0 4px}
.meter i{display:block;height:100%}.m-pass{background:var(--gas)}.m-warn{background:#e0a400}.m-fail{background:var(--fail)}
.facts{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:14px;font-size:14px}
.facts div{background:#f7f9fc;border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.facts b{display:block;font-size:11.5px;color:var(--mut);text-transform:uppercase;letter-spacing:.05em}
.empty{color:var(--mut);border:1.5px dashed var(--line);border-radius:12px;padding:36px 18px;text-align:center}
section{margin-top:22px}.checks{display:grid;grid-template-columns:repeat(auto-fill,minmax(315px,1fr));gap:12px}
.check{border:1px solid var(--line);border-left:5px solid var(--line);border-radius:11px;padding:13px 15px;background:#fff}
.check.pass{border-left-color:var(--gas)}.check.warn{border-left-color:#e0a400}.check.fail{border-left-color:var(--fail)}
.check .top{display:flex;justify-content:space-between;gap:8px;align-items:center}
.check .name{font-weight:700;font-size:15px;text-transform:capitalize}
.pill{font-size:11px;font-weight:800;letter-spacing:.06em;border-radius:999px;padding:3px 9px;white-space:nowrap}
.pill.pass{background:var(--gasbg);color:var(--gas)}.pill.warn{background:var(--warnbg);color:var(--warn)}.pill.fail{background:var(--failbg);color:var(--fail)}
.pill.GAS{background:var(--gasbg);color:var(--gas)}.pill.PANTAU{background:var(--warnbg);color:var(--warn)}.pill.BUNUH{background:var(--failbg);color:var(--fail)}
.ev{color:var(--mut);font-size:13.5px;margin-top:7px;word-wrap:break-word}.fix{font-size:13.5px;margin-top:6px}
.agents{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}
.agent{border:1px solid var(--line);border-radius:11px;padding:15px;background:#fbfcfe}
.agent h3{margin:0 0 6px;font-size:15px}.agent ul{margin:9px 0 0;padding-left:17px;font-size:13.5px;color:var(--mut)}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:9px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--mut);font-size:12px;text-transform:uppercase;letter-spacing:.05em}
tr.clickable{cursor:pointer}tr.clickable:hover td{background:#f2f6fd}
.steps{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:16px}
.step{background:#fff;border:1px solid var(--line);border-radius:14px;padding:20px}.step .n{font-size:13px;font-weight:800;color:var(--acc)}
.step h3{margin:6px 0}.step p{color:var(--mut);font-size:14.5px;margin:0}
.exgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px}
.ex{background:#fff;border:1px solid var(--line);border-radius:14px;padding:18px;cursor:pointer;text-align:left;font:inherit}
.ex:hover{border-color:var(--acc);box-shadow:0 4px 16px rgba(36,86,214,.12)}
.ex h3{margin:0 0 6px;font-size:16px}.ex p{color:var(--mut);font-size:13.5px;margin:8px 0 0}
.toolbar{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:12px}.toolbar input{flex:1;min-width:160px}.toolbar select{width:auto}
.modal{position:fixed;inset:0;background:rgba(8,16,34,.55);display:none;align-items:center;justify-content:center;padding:18px;z-index:50}
.modal.open{display:flex}.sheet{background:#fff;border-radius:16px;max-width:420px;width:100%;padding:26px}
.sheet h2{margin:0 0 4px}.tabs{display:flex;gap:8px;margin:16px 0}.tabs button{flex:1;padding:10px;border-radius:10px;border:1px solid var(--line);background:#fff;cursor:pointer;font:inherit;font-weight:650}
.tabs button.on{background:var(--acc);color:#fff;border-color:var(--acc)}
.detailBrief{white-space:pre-wrap;background:#f7f9fc;border:1px solid var(--line);border-radius:11px;padding:14px;font-size:13.5px;max-height:260px;overflow:auto}
.rowBtns{display:flex;gap:9px;flex-wrap:wrap;margin-top:14px}
.ghost{border:1px solid var(--line);background:#fff;border-radius:10px;padding:9px 15px;cursor:pointer;font:inherit;font-size:14px}
.ghost:hover{border-color:var(--acc);color:var(--acc)}.ghost.danger:hover{border-color:var(--fail);color:var(--fail)}
footer{color:var(--mut);font-size:13.5px;padding:28px 0 44px;border-top:1px solid var(--line);background:#fff}
details{background:#fff;border:1px solid var(--line);border-radius:12px;padding:14px 18px;margin-top:10px}
summary{font-weight:700;cursor:pointer}details p{color:var(--mut);font-size:14.5px}
</style></head><body>
<header><div class="wrap">
<nav><div class="logo">Brief<span>Gate</span></div>
<a href="#check">Check a brief</a><a href="#examples">Examples</a><a href="#how">How it works</a><a href="#workspace">My workspace</a>
<span class="sp"></span><span class="who" id="who"></span>
<button class="btn" id="loginBtn">Log in</button>
<button class="btn primary" id="signupBtn">Create free account</button>
<button class="btn" id="logoutBtn" style="display:none">Log out</button></nav>
<div class="hero"><div>
<h1>Don't build for weeks on a brief that was never going to pay.</h1>
<p>Paste any hackathon brief. BriefGate runs <b>eleven deterministic checks</b> — prize rail, amounts, payout terms, entry fee, KYC timing, eligibility, deadline, required stack, submission items, channel, judging criteria — with three specialist agents, and gives one verdict: <b>GAS</b> go, <b>PANTAU</b> watch, <b>BUNUH</b> kill. Every check quotes its evidence from your text.</p>
<div class="ctaRow"><button class="btn primary big" onclick="document.getElementById('check').scrollIntoView({behavior:'smooth'})">Check a brief — free</button>
<button class="btn big" id="heroSample">Try the Cortensor sample</button></div>
<div class="stats"><div><b>11</b><span>checks per brief</span></div>
<div><b>3 + 1</b><span>specialist agents + coordinator</span></div>
<div><b id="statAudits">–</b><span>saved audits on this service</span></div>
<div><b>0</b><span>entry fee, ever</span></div></div>
</div>
<div class="mock"><div style="color:var(--mut);font-size:13px;font-weight:700">LIVE EXAMPLE · CORTENSOR HACKATHON #5</div>
<div class="v">GAS</div><div class="bar"></div>
<div style="font-size:14px">8 GAS · 3 WARN · 0 FAIL — prize rail $COR named, amounts listed, deadline stated.</div>
<ul><li>✓ Prize rail, amounts, payout terms found in text</li>
<li>⚠ Identity check possible at prize distribution — confirm timing</li>
<li>✓ Submission items + judging criteria named</li></ul>
<div style="font-size:13px;color:var(--mut)">Deterministic code decides. Agents explain tool output only — brief text never enters the model prompt.</div>
</div></div></div></header>

<main class="wrap">
<div class="grid" id="check">
 <div class="card"><h2>1 · Paste the brief</h2>
  <p class="sub">Copy the full listing text — prizes, deadline, rules, submission requirements. Works as guest; log in to save it to your workspace.</p>
  <label for="title">Title (optional)</label><input id="title" placeholder="e.g. Cortensor Hackathon #5">
  <label for="brief">Hackathon brief</label><textarea id="brief" placeholder="Paste the brief here…"></textarea>
  <div class="samples" id="samples"></div>
  <button class="cta" id="run">Run the 11 checks</button>
  <div class="err" id="err"></div><div class="ok" id="savedOk"></div>
 </div>
 <div class="card"><h2>2 · Verdict &amp; next steps</h2>
  <p class="sub">Evidence is quoted from the brief you pasted — nothing is invented.</p>
  <div class="empty" id="empty">No audit yet.<br>Load a real example below or paste your own brief, then run the checks.</div>
  <div class="verdict" id="verdict"><div class="v" id="vword"></div><div id="vwhy" style="margin-top:6px"></div>
   <div class="meter"><i class="m-pass" id="mPass"></i><i class="m-warn" id="mWarn"></i><i class="m-fail" id="mFail"></i></div>
   <div id="vscore" style="font-weight:650;font-size:14.5px"></div></div>
  <div class="facts" id="facts" style="display:none"></div>
  <div id="warnings" style="margin-top:12px;font-size:14px"></div>
  <div id="nextSteps" style="margin-top:14px"></div>
  <div class="rowBtns" id="exportBtns" style="display:none">
   <button class="ghost" id="copyReport">Copy report (Markdown)</button>
   <button class="ghost" id="dlJson">Download JSON</button></div>
 </div>
</div>

<section class="card" id="checksCard" style="display:none"><h2>The eleven checks in detail</h2>
<p class="sub">GAS = pass · WARN = confirm before building · FAIL = red flag. Each card shows the evidence and the fix.</p>
<div class="checks" id="checks"></div></section>

<section class="card" id="agents"><h2>Multi-agent split</h2>
<p class="sub">Three OpenMinion specialist agents each own a disjoint slice of the eleven checks; a coordinator merges them and verifies 11/11 coverage exactly once.</p>
<div class="agents" id="agentGrid"><div class="agent"><h3>Prize agent</h3><p class="sub">Rail, amounts, payout terms</p></div>
<div class="agent"><h3>Risk agent</h3><p class="sub">Entry fee, KYC timing, eligibility</p></div>
<div class="agent"><h3>Submission agent</h3><p class="sub">Deadline, stack, items, channel, judging</p></div></div>
<p class="sub" id="coord" style="margin-top:12px">Run an audit to fill in each agent's slice.</p></section>

<section id="examples"><h2 style="margin:6px 0 4px">Real examples — click to run</h2>
<p class="sub">Five briefs with known outcomes, audited live by the same engine. No canned results.</p>
<div class="exgrid" id="exGrid"></div></section>

<section id="how"><h2 style="margin:6px 0 14px">How it works</h2><div class="steps">
<div class="step"><div class="n">STEP 1</div><h3>Paste the brief</h3><p>The full listing text from DoraHacks, Devpost, a docs page — anywhere. Up to 200 KB.</p></div>
<div class="step"><div class="n">STEP 2</div><h3>Eleven checks run</h3><p>Deterministic rules extract prize rail, amounts, deadline, fee, KYC timing and more, quoting evidence for each.</p></div>
<div class="step"><div class="n">STEP 3</div><h3>Agents explain</h3><p>Three specialist agents narrate their slice from tool output only. The brief itself never enters a model prompt.</p></div>
<div class="step"><div class="n">STEP 4</div><h3>Decide &amp; save</h3><p>GAS, PANTAU or BUNUH with next steps. With a free account the audit is saved to your workspace history.</p></div>
</div></section>

<section class="card" id="workspace"><h2>My workspace</h2>
<p class="sub" id="wsSub">Log in to save audits and reopen them later. Guest audits show in the instance list below.</p>
<div class="toolbar"><input id="wsSearch" placeholder="Search saved audits…">
<select id="wsVerdict"><option value="">All verdicts</option><option>GAS</option><option>PANTAU</option><option>BUNUH</option></select>
<button class="ghost" id="wsRefresh">Refresh</button></div>
<table><thead><tr><th>When</th><th>Brief</th><th>Verdict</th><th>Checks</th><th></th></tr></thead>
<tbody id="wsBody"><tr><td colspan="5" style="color:var(--mut)">Nothing here yet.</td></tr></tbody></table>
<div id="detail" style="margin-top:18px"></div></section>

<div class="grid" style="margin-top:22px">
 <section class="card" style="margin:0"><h2>Recent audits on this instance</h2>
  <p class="sub">Latest checks run here, guests included (in memory, cleared on restart).</p>
  <table><thead><tr><th>When (UTC)</th><th>Brief</th><th>Verdict</th></tr></thead>
  <tbody id="histBody"><tr><td colspan="3" style="color:var(--mut)">Nothing audited yet.</td></tr></tbody></table></section>
 <section class="card" style="margin:0"><h2>Upstream status</h2>
  <p class="sub">Recorded 13 Dec 2026 — this service holds no GitHub credential, so this is a dated record, not a live feed.</p>
  <table><thead><tr><th>Ref</th><th>State</th><th>Note</th></tr></thead><tbody id="issueBody"></tbody></table>
  <p class="sub" style="margin-top:12px">Source: <a href="https://github.com/dululac-pixel/briefgate-cortensor">github.com/dululac-pixel/briefgate-cortensor</a></p></section>
</div>

<section><h2 style="margin:6px 0 4px">Questions</h2>
<details><summary>Is BriefGate free? Do I need an account?</summary><p>Free, and no account needed to run checks. A free account saves your audits to a workspace history you can search, reopen and export.</p></details>
<details><summary>What do GAS, PANTAU and BUNUH mean?</summary><p>GAS = go, no red flag found in the text. PANTAU = watch, confirm the warnings first. BUNUH = kill, a hard red flag such as an entry fee was found.</p></details>
<details><summary>Is my brief text stored or sent to a model?</summary><p>Guest audits are not saved beyond the instance's recent list. Saved audits live in your workspace. The deterministic engine reads the text; agents only see tool output, never the raw brief in a prompt.</p></details>
<details><summary>Does GAS guarantee the hackathon pays?</summary><p>No. GAS means no red flag was found in this text. Always confirm deadline, payout rail and KYC timing on the official page before building.</p></details>
</section>
</main>
<footer><div class="wrap">BriefGate — built for Cortensor Hackathon #5 with the OpenMinion 0.1 Python SDK. Rule-based verdicts with quoted evidence; confirm on the official page before you build.</div></footer>

<div class="modal" id="authModal"><div class="sheet">
<h2 id="authTitle">Create free account</h2><p class="sub">Save audits, reopen history, export reports.</p>
<div class="tabs"><button id="tabSignup" class="on">Sign up</button><button id="tabLogin">Log in</button></div>
<label for="authName" id="nameLabel">Name</label><input id="authName" autocomplete="name" placeholder="Your name">
<label for="authEmail">Email</label><input id="authEmail" type="email" autocomplete="email" placeholder="you@example.com">
<label for="authPw">Password</label><input id="authPw" type="password" autocomplete="current-password" placeholder="At least 8 characters">
<div class="err" id="authErr"></div>
<button class="cta" id="authGo">Create account</button>
<button class="ghost" id="authClose" style="width:100%;margin-top:10px">Cancel</button>
</div></div>

<script>
const $=id=>document.getElementById(id);
const LABEL={pass:"GAS ✓",warn:"WARN",fail:"FAIL"};
let me=null,lastPayload=null,authMode="signup";
function el(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e;}
async function api(path,opts){const r=await fetch(path,opts);const d=await r.json().catch(()=>({}));
 if(!r.ok)throw new Error(d.error||("Request failed ("+r.status+")"));return d;}

const SAMPLES=[["cortensor","Cortensor Hackathon #5","GAS","Real sample from the official listing: $COR rail, amounts, deadline, submission items."],
["full","Complete brief","GAS","Everything named: crypto rail, amounts, deadline, judging criteria."],
["fee","Entry-fee brief","BUNUH","Charges builders to enter — hard red flag, killed on sight."],
["kyc","Upfront-KYC brief","PANTAU","Identity checks for every participant before building — confirm first."],
["nocrypto","No crypto rail","PANTAU","Prizes with no crypto payout rail named — watch."]];
SAMPLES.forEach(([k,label,verdict,desc])=>{
 const b=el("button","chip","Load: "+label);b.onclick=()=>loadSample(k,false);$("samples").appendChild(b);
 const card=el("button","ex");card.appendChild(el("h3",null,label));
 card.appendChild(el("span","pill "+verdict,"Expect "+verdict));
 card.appendChild(el("p",null,desc));card.onclick=()=>loadSample(k,true);$("exGrid").appendChild(card);});
async function loadSample(k,run){const d=await api("/api/sample?name="+k);
 $("brief").value=d.text;$("title").value=d.title;hideErr();
 if(run){$("check").scrollIntoView({behavior:"smooth"});$("run").click();}}
$("heroSample").onclick=()=>loadSample("cortensor",true);

function hideErr(){$("err").style.display="none";$("savedOk").style.display="none";}
function showErr(m){$("err").textContent=m;$("err").style.display="block";}

async function refreshMe(){try{const d=await api("/api/me");me=d.user;}catch(e){me=null;}
 $("who").textContent=me?("Hi, "+me.name):"";
 $("loginBtn").style.display=me?"none":"";$("signupBtn").style.display=me?"none":"";
 $("logoutBtn").style.display=me?"":"none";
 $("wsSub").textContent=me?("Saved audits for "+me.email+" — click a row to reopen the full detail.")
  :"Log in to save audits and reopen them later. Guest audits show in the instance list below.";
 loadWorkspace();loadStats();}
async function loadStats(){try{const d=await api("/api/stats");$("statAudits").textContent=d.saved_audits;}catch(e){}}

function openAuth(mode){authMode=mode;$("authModal").classList.add("open");syncAuth();}
function syncAuth(){const s=authMode==="signup";
 $("tabSignup").classList.toggle("on",s);$("tabLogin").classList.toggle("on",!s);
 $("authTitle").textContent=s?"Create free account":"Welcome back";
 $("authGo").textContent=s?"Create account":"Log in";
 $("nameLabel").style.display=s?"":"none";$("authName").style.display=s?"":"none";
 $("authErr").style.display="none";}
$("loginBtn").onclick=()=>openAuth("login");$("signupBtn").onclick=()=>openAuth("signup");
$("tabSignup").onclick=()=>{authMode="signup";syncAuth();};
$("tabLogin").onclick=()=>{authMode="login";syncAuth();};
$("authClose").onclick=()=>$("authModal").classList.remove("open");
$("authModal").addEventListener("click",e=>{if(e.target.id==="authModal")$("authModal").classList.remove("open");});
$("authGo").onclick=async()=>{const btn=$("authGo");btn.disabled=true;
 try{await api("/api/auth/"+authMode,{method:"POST",headers:{"Content-Type":"application/json"},
   body:JSON.stringify({name:$("authName").value,email:$("authEmail").value,password:$("authPw").value})});
  $("authModal").classList.remove("open");$("authPw").value="";await refreshMe();
 }catch(e){$("authErr").textContent=e.message;$("authErr").style.display="block";}
 finally{btn.disabled=false;}};
$("logoutBtn").onclick=async()=>{await api("/api/auth/logout",{method:"POST"});me=null;$("detail").innerHTML="";refreshMe();};

async function loadWorkspace(){const tb=$("wsBody");tb.innerHTML="";
 if(!me){tb.innerHTML='<tr><td colspan="5" style="color:var(--mut)">Log in to see your saved audits.</td></tr>';return;}
 const q=encodeURIComponent($("wsSearch").value),v=$("wsVerdict").value;
 const d=await api("/api/audits?q="+q+"&verdict="+v);
 if(!d.audits.length){tb.innerHTML='<tr><td colspan="5" style="color:var(--mut)">No saved audits yet — run a check above.</td></tr>';return;}
 d.audits.forEach(h=>{const tr=el("tr","clickable");
  tr.appendChild(el("td",null,h.at));tr.appendChild(el("td",null,h.title));
  const td=el("td");td.appendChild(el("span","pill "+h.verdict,h.verdict));tr.appendChild(td);
  tr.appendChild(el("td",null,h.summary.pass+" GAS · "+h.summary.warn+" WARN · "+h.summary.fail+" FAIL"));
  const td2=el("td");const del=el("button","ghost danger","Delete");
  del.onclick=async ev=>{ev.stopPropagation();await api("/api/audits/"+h.id,{method:"DELETE"});
   $("detail").innerHTML="";loadWorkspace();loadStats();};
  td2.appendChild(del);tr.appendChild(td2);
  tr.onclick=()=>showDetail(h.id);tb.appendChild(tr);});}
$("wsRefresh").onclick=loadWorkspace;$("wsVerdict").onchange=loadWorkspace;
let searchTimer;$("wsSearch").oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(loadWorkspace,300);};

async function showDetail(id){const d=await api("/api/audits/"+id);const box=$("detail");box.innerHTML="";
 box.appendChild(el("h3",null,"Saved audit — "+d.title));
 const p=el("p","sub",d.at+" · verdict "+d.result.audit.verdict+" — "+d.result.audit.why);box.appendChild(p);
 renderResult(d.result,false);
 box.appendChild(el("label",null,"Original brief text"));
 const pre=el("div","detailBrief",d.brief);box.appendChild(pre);
 const row=el("div","rowBtns");
 const dl=el("button","ghost","Download report (Markdown)");
 dl.onclick=()=>download(d.title+".md",d.report_markdown,"text/markdown");row.appendChild(dl);
 box.appendChild(row);box.scrollIntoView({behavior:"smooth"});}

async function loadHistory(){const d=await api("/api/history");const tb=$("histBody");tb.innerHTML="";
 if(!d.history.length){tb.innerHTML='<tr><td colspan="3" style="color:var(--mut)">Nothing audited yet.</td></tr>';return;}
 d.history.slice(0,12).forEach(h=>{const tr=el("tr");
  tr.appendChild(el("td",null,h.at));tr.appendChild(el("td",null,h.title));
  const td=el("td");td.appendChild(el("span","pill "+h.verdict,h.verdict));tr.appendChild(td);
  tb.appendChild(tr);});}
async function loadIssues(){const d=await api("/api/issues");const tb=$("issueBody");
 d.issues.forEach(i=>{const tr=el("tr");[i.ref,i.state,i.note].forEach(t=>tr.appendChild(el("td",null,t)));tb.appendChild(tr);});}

function renderAgents(multi){const g=$("agentGrid");g.innerHTML="";
 const names={prize_agent:"Prize agent — rail, amounts, payout",risk_agent:"Risk agent — fee, KYC, eligibility",
  submission_agent:"Submission agent — deadline, stack, items, channel, judging"};
 Object.entries(multi.specialists).forEach(([name,s])=>{const card=el("div","agent");
  card.appendChild(el("h3",null,names[name]||name));
  card.appendChild(el("span","pill "+s.worst_status,LABEL[s.worst_status]));
  const ul=el("ul");s.checks.forEach(c=>ul.appendChild(el("li",null,c.check.replaceAll("_"," ")+" — "+LABEL[c.status])));
  card.appendChild(ul);g.appendChild(card);});
 const c=multi.coordinator;
 $("coord").textContent="Coordinator: "+c.checks_covered+"/11 checks covered · partition complete: "+
  (c.partition_complete?"yes":"NO")+" · "+c.check_summary.pass+" GAS, "+c.check_summary.warn+" WARN, "+c.check_summary.fail+" FAIL.";}

function renderResult(d,scroll){lastPayload=d;const a=d.audit;
 $("empty").style.display="none";const v=$("verdict");v.style.display="block";v.className="verdict v-"+a.verdict;
 $("vword").textContent=a.verdict;$("vwhy").textContent=a.why;
 const s=a.check_summary;$("mPass").style.width=(s.pass/11*100)+"%";
 $("mWarn").style.width=(s.warn/11*100)+"%";$("mFail").style.width=(s.fail/11*100)+"%";
 $("vscore").textContent=s.pass+" GAS · "+s.warn+" WARN · "+s.fail+" FAIL  (11 checks)";
 const f=$("facts");f.style.display="grid";f.innerHTML="";
 [["Prize rails",a.prize_rails_named.join(", ")||"none named"],["Amounts",a.amounts_named.join(", ")||"none named"],
  ["Deadline",a.deadline_lines[0]||"not found"],["Submission items",a.submission_items_named.join(", ")||"none named"]]
  .forEach(([k,val])=>{const div=el("div");div.appendChild(el("b",null,k));div.appendChild(el("span",null,val));f.appendChild(div);});
 const w=$("warnings");w.innerHTML="";a.warnings.forEach(x=>w.appendChild(el("div",null,"⚠ "+x)));
 const ns=$("nextSteps");ns.innerHTML="";
 if(d.next_steps&&d.next_steps.length){ns.appendChild(el("b",null,"Next steps"));
  const ul=el("ul");ul.style.cssText="margin:8px 0 0;padding-left:18px;font-size:14.5px";
  d.next_steps.forEach(x=>ul.appendChild(el("li",null,x.fix)));ns.appendChild(ul);}
 $("exportBtns").style.display="flex";
 const grid=$("checks");grid.innerHTML="";
 a.checks.forEach(c=>{const card=el("div","check "+c.status);const top=el("div","top");
  top.appendChild(el("span","name",c.check.replaceAll("_"," ")));
  top.appendChild(el("span","pill "+c.status,LABEL[c.status]));card.appendChild(top);
  card.appendChild(el("div","ev",c.evidence||"No evidence in brief."));
  if(c.fix)card.appendChild(el("div","fix","Fix: "+c.fix));grid.appendChild(card);});
 $("checksCard").style.display="block";renderAgents(d.multi_agent);
 if(scroll&&new URLSearchParams(location.search).get("demo")!=="1")
  $("checksCard").scrollIntoView({behavior:"smooth",block:"start"});}

function download(name,text,type){const a=document.createElement("a");
 a.href=URL.createObjectURL(new Blob([text],{type}));a.download=name;a.click();URL.revokeObjectURL(a.href);}
$("dlJson").onclick=()=>{if(lastPayload)download("briefgate-audit.json",JSON.stringify(lastPayload,null,2),"application/json");};
$("copyReport").onclick=async()=>{if(!lastPayload)return;
 const d=await api("/api/report",{method:"POST",headers:{"Content-Type":"application/json"},
  body:JSON.stringify({title:lastPayload.title||"Brief",payload:lastPayload})});
 await navigator.clipboard.writeText(d.markdown);$("copyReport").textContent="Copied ✓";
 setTimeout(()=>$("copyReport").textContent="Copy report (Markdown)",2000);};

$("run").onclick=async()=>{hideErr();const btn=$("run");btn.disabled=true;btn.textContent="Checking…";
 try{const d=await api("/api/audit",{method:"POST",headers:{"Content-Type":"application/json"},
   body:JSON.stringify({brief:$("brief").value,title:$("title").value})});
  renderResult(d,true);loadHistory();
  if(d.saved){$("savedOk").textContent="Saved to your workspace ✓";$("savedOk").style.display="block";
   loadWorkspace();loadStats();}
  else if(!me){$("savedOk").textContent="Guest audit — create a free account to save it to your workspace.";
   $("savedOk").style.display="block";}
 }catch(e){showErr(e.message);}finally{btn.disabled=false;btn.textContent="Run the 11 checks";}};

refreshMe();loadHistory();loadIssues();
fetch("/api/sample?name=cortensor").then(r=>r.json()).then(d=>{$("brief").value=d.text;$("title").value=d.title;
 if(new URLSearchParams(location.search).get("demo")==="1")$("run").click();});
</script></body></html>
"""


# Simple per-IP auth attempt limiter (in memory).
_AUTH_TRIES: dict = {}
_AUTH_LOCK = threading.Lock()


def _auth_allowed(ip: str) -> bool:
    now = time.time()
    with _AUTH_LOCK:
        tries = [t for t in _AUTH_TRIES.get(ip, []) if now - t < 600]
        _AUTH_TRIES[ip] = tries
        return len(tries) < 20


def _auth_record(ip: str):
    with _AUTH_LOCK:
        _AUTH_TRIES.setdefault(ip, []).append(time.time())


class Handler(BaseHTTPRequestHandler):
    server_version = "BriefGate/2.0"

    def log_message(self, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict, extra: dict | None = None):
        self._send(code, json.dumps(obj).encode(), "application/json", extra)

    def _token(self) -> str | None:
        raw = self.headers.get("Cookie") or ""
        cookie = SimpleCookie()
        try:
            cookie.load(raw)
        except Exception:
            return None
        morsel = cookie.get("bg_session")
        return morsel.value if morsel else None

    def _user(self) -> dict | None:
        return STORE.user_for_token(self._token())

    def _session_cookie(self, token: str) -> dict:
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
        return {"Set-Cookie": f"bg_session={token}; Path=/; HttpOnly; SameSite=Lax; "
                              f"Max-Age={SESSION_DAYS * 86400}{secure}"}

    def _body_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_INPUT_BYTES + 262144:
            raise ValueError("request too large")
        return json.loads(self.rfile.read(length) or b"{}")

    def do_GET(self):
        url = urlparse(self.path)
        path, qs = url.path, parse_qs(url.query)
        if path == "/":
            self._send(200, PAGE.encode(), "text/html; charset=utf-8")
        elif path == "/healthz":
            self._json(200, {"status": "ok", "service": "briefgate", "checks": 11})
        elif path == "/api/me":
            self._json(200, {"user": self._user()})
        elif path == "/api/stats":
            self._json(200, STORE.stats())
        elif path == "/api/history":
            self._json(200, {"history": HISTORY.list()})
        elif path == "/api/issues":
            self._json(200, {"issues": ISSUE_STATUS, "recorded": "2026-12-13"})
        elif path == "/api/sample":
            key = qs.get("name", [""])[0]
            try:
                self._json(200, {"title": SAMPLES[key][0], "text": sample_text(key),
                                 "expected_verdict": SAMPLES[key][2]})
            except KeyError:
                self._json(404, {"error": "unknown sample"})
        elif path == "/api/audits":
            user = self._user()
            if not user:
                self._json(401, {"error": "log in first"})
                return
            self._json(200, {"audits": STORE.list_audits(
                user["id"], qs.get("verdict", [""])[0], qs.get("q", [""])[0])})
        elif path.startswith("/api/audits/"):
            user = self._user()
            if not user:
                self._json(401, {"error": "log in first"})
                return
            try:
                audit_id = int(path.rsplit("/", 1)[1])
            except ValueError:
                self._json(404, {"error": "not found"})
                return
            detail = STORE.get_audit(user["id"], audit_id)
            if not detail:
                self._json(404, {"error": "audit not found"})
                return
            detail["report_markdown"] = report_markdown(detail["title"], detail["result"])
            self._json(200, detail)
        else:
            self._json(404, {"error": "not found"})

    def do_DELETE(self):
        path = urlparse(self.path).path
        user = self._user()
        if not user:
            self._json(401, {"error": "log in first"})
            return
        if path.startswith("/api/audits/"):
            try:
                audit_id = int(path.rsplit("/", 1)[1])
            except ValueError:
                self._json(404, {"error": "not found"})
                return
            if STORE.delete_audit(user["id"], audit_id):
                self._json(200, {"deleted": audit_id})
            else:
                self._json(404, {"error": "audit not found"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        ip = self.client_address[0] if self.client_address else "?"
        try:
            if path == "/api/audit":
                payload = self._body_json()
                result = audit_payload(payload.get("brief", ""),
                                       payload.get("title", ""), self._user())
                self._json(200, result)
            elif path == "/api/report":
                payload = self._body_json()
                inner = payload.get("payload") or {}
                if "audit" not in inner:
                    raise ValueError("payload with audit required")
                self._json(200, {"markdown": report_markdown(
                    str(payload.get("title", "Brief"))[:120], inner)})
            elif path in ("/api/auth/signup", "/api/auth/login"):
                if not _auth_allowed(ip):
                    self._json(429, {"error": "Too many attempts — wait a few minutes."})
                    return
                _auth_record(ip)
                payload = self._body_json()
                if path.endswith("signup"):
                    user = STORE.create_user(str(payload.get("email", "")),
                                             str(payload.get("name", "")),
                                             str(payload.get("password", "")))
                else:
                    user = STORE.verify_user(str(payload.get("email", "")),
                                             str(payload.get("password", "")))
                    if not user:
                        self._json(401, {"error": "Email or password is wrong."})
                        return
                token = STORE.create_session(user["id"])
                self._json(200, {"user": user}, self._session_cookie(token))
            elif path == "/api/auth/logout":
                STORE.delete_session(self._token())
                self._json(200, {"ok": True},
                           {"Set-Cookie": "bg_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"})
            else:
                self._json(404, {"error": "not found"})
        except (ValueError, json.JSONDecodeError) as exc:
            self._json(400, {"error": str(exc)})


def main():
    port = int(os.environ.get("PORT", "8000"))
    host = os.environ.get("HOST", "0.0.0.0")
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"BriefGate service on http://{host}:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
