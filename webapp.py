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
:root{--ink:#17171c;--mut:#6b6f76;--faint:#9a9ea6;--line:#e6e6ea;--bg:#fafafa;--card:#fff;
--gas:#0a7d4f;--gasbg:#e7f6ee;--warn:#96600a;--warnbg:#fdf3dc;--fail:#c02b1d;--failbg:#fdecea;
--acc:#4f46e5;--acc2:#4338ca;--side:#101014;--side2:#1a1a21;--sidetx:#c9c9d1;--radius:12px}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,Helvetica,Arial,sans-serif;color:var(--ink);background:var(--bg);-webkit-font-smoothing:antialiased}
a{color:var(--acc);text-decoration:none}a:hover{text-decoration:underline}
.num{font-variant-numeric:tabular-nums;letter-spacing:-.02em}
/* ---------- app shell ---------- */
.shell{display:flex;min-height:100vh}
aside{width:248px;flex:0 0 248px;background:var(--side);color:var(--sidetx);position:sticky;top:0;height:100vh;display:flex;flex-direction:column;padding:18px 14px}
.logo{display:flex;align-items:center;gap:10px;color:#fff;font-weight:700;font-size:17px;letter-spacing:-.01em;padding:2px 8px 16px}
.logo .mark{width:28px;height:28px;border-radius:8px;background:linear-gradient(135deg,#6366f1,#22c55e);display:grid;place-items:center;font-size:15px;font-weight:800;color:#fff}
.logo small{display:block;font-size:11px;font-weight:500;color:#8b8b96;letter-spacing:.02em}
.navlabel{font-size:11px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:#74747f;padding:14px 8px 6px}
aside nav a{display:flex;align-items:center;gap:10px;color:var(--sidetx);padding:7px 8px;border-radius:8px;font-size:14px}
aside nav a:hover{background:var(--side2);color:#fff;text-decoration:none}
aside nav a.on{background:#23232c;color:#fff}
aside nav a .ic{width:16px;text-align:center;color:#8b8b96;font-size:13px}
aside nav a .cnt{margin-left:auto;font-size:11.5px;background:#26262f;color:#a7a7b3;border-radius:999px;padding:1px 8px}
.sidefoot{margin-top:auto;border-top:1px solid #23232c;padding-top:14px}
.live{display:flex;align-items:center;gap:8px;font-size:12.5px;color:#a7a7b3;padding:0 8px 12px}
.dot{width:8px;height:8px;border-radius:50%;background:#22c55e;box-shadow:0 0 0 3px rgba(34,197,94,.18)}
.who{color:#fff;font-size:13.5px;padding:0 8px 10px;min-height:18px}
.sbtn{display:block;width:100%;text-align:center;border:1px solid #2e2e38;background:transparent;color:#e8e8ee;border-radius:9px;padding:9px 12px;cursor:pointer;font:inherit;font-size:14px;margin-top:8px}
.sbtn.primary{background:#fff;border-color:#fff;color:#101014;font-weight:650}
.sbtn:hover{filter:brightness(1.15)}
main{flex:1;min-width:0}
.topbar{position:sticky;top:0;z-index:20;background:rgba(250,250,250,.88);backdrop-filter:blur(8px);border-bottom:1px solid var(--line);display:flex;align-items:center;gap:14px;padding:12px 32px}
.crumb{font-size:13.5px;color:var(--mut)}.crumb b{color:var(--ink);font-weight:650}
.topbar .sp{flex:1}
.tbtn{border:1px solid var(--line);background:#fff;border-radius:9px;padding:8px 14px;cursor:pointer;font:inherit;font-size:14px;color:var(--ink)}
.tbtn.primary{background:var(--acc);border-color:var(--acc);color:#fff;font-weight:650}
.tbtn:hover{border-color:#c9c9d1}.tbtn.primary:hover{background:var(--acc2)}
.wrap{max-width:1180px;margin:0 auto;padding:30px 32px 70px}
/* ---------- hero / KPI ---------- */
.eyebrow{font-size:12px;font-weight:700;letter-spacing:.09em;text-transform:uppercase;color:var(--acc)}
h1{font-size:34px;line-height:1.15;letter-spacing:-.025em;margin:8px 0 10px;max-width:720px}
.lede{color:var(--mut);font-size:16px;max-width:760px;margin:0}
.lede b{color:var(--ink)}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin:26px 0 22px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:18px 20px}
.kpi .v{font-size:40px;font-weight:750;line-height:1.05}
.kpi .v small{font-size:20px;color:var(--faint);font-weight:650}
.kpi .l{color:var(--mut);font-size:13px;margin-top:5px}
.kpi .d{font-size:12.5px;margin-top:8px;color:var(--gas);font-weight:600}
/* ---------- cards / audit ---------- */
.grid{display:grid;grid-template-columns:1.05fr .95fr;gap:16px;align-items:start}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:22px}
.card h2{margin:0 0 4px;font-size:16.5px;letter-spacing:-.01em}
.card .step{font-size:11.5px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:var(--faint)}
.sub{color:var(--mut);font-size:13.5px;margin:0 0 14px}
label{font-size:12.5px;font-weight:600;color:var(--mut);display:block;margin:14px 0 5px}
input,textarea,select{width:100%;border:1px solid var(--line);border-radius:9px;padding:10px 12px;font:inherit;font-size:14.5px;background:#fff;color:var(--ink)}
input:focus,textarea:focus,select:focus{outline:2px solid rgba(79,70,229,.35);border-color:var(--acc)}
textarea{min-height:210px;resize:vertical;font-size:13.5px;line-height:1.5}
.samples{display:flex;gap:7px;flex-wrap:wrap;margin-top:12px}
.chip{border:1px solid var(--line);background:#fff;border-radius:999px;padding:5px 12px;cursor:pointer;font-size:12.5px;color:var(--mut);font:inherit}
.chip:hover{border-color:var(--acc);color:var(--acc)}
.cta{margin-top:16px;width:100%;background:var(--acc);color:#fff;border:0;border-radius:10px;padding:13px;font-size:15px;font-weight:700;cursor:pointer;font:inherit}
.cta:hover{background:var(--acc2)}.cta:disabled{opacity:.55;cursor:wait}
.err{display:none;margin-top:12px;background:var(--failbg);color:var(--fail);border-radius:9px;padding:10px 12px;font-size:13.5px}
.ok{display:none;margin-top:12px;background:var(--gasbg);color:var(--gas);border-radius:9px;padding:10px 12px;font-size:13.5px}
.empty{color:var(--mut);border:1.5px dashed var(--line);border-radius:11px;padding:44px 18px;text-align:center;font-size:14px}
.verdict{border-radius:11px;padding:20px 22px;display:none}
.verdict .row{display:flex;align-items:baseline;gap:16px;flex-wrap:wrap}
.verdict .v{font-size:52px;font-weight:800;line-height:1;letter-spacing:-.03em}
.verdict .frac{font-size:30px;font-weight:750;opacity:.85}
.verdict .frac small{font-size:15px;font-weight:600;opacity:.7}
.v-GAS{background:var(--gasbg);color:var(--gas)}.v-PANTAU{background:var(--warnbg);color:var(--warn)}.v-BUNUH{background:var(--failbg);color:var(--fail)}
.meter{height:9px;border-radius:6px;background:rgba(0,0,0,.08);overflow:hidden;display:flex;margin:16px 0 8px}
.meter i{display:block;height:100%}.m-pass{background:var(--gas)}.m-warn{background:#e0a400}.m-fail{background:var(--fail)}
.facts{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:16px;font-size:13.5px}
.facts div{border:1px solid var(--line);border-radius:10px;padding:11px 13px;word-wrap:break-word}
.facts b{display:block;font-size:11px;color:var(--faint);text-transform:uppercase;letter-spacing:.06em;margin-bottom:3px}
section{margin-top:16px}
.sechead{display:flex;align-items:baseline;gap:12px;margin:26px 0 12px}
.sechead h2{margin:0;font-size:19px;letter-spacing:-.015em}
.sechead p{margin:0;color:var(--mut);font-size:13.5px}
/* ---------- tables ---------- */
.tblwrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th{text-align:left;color:var(--faint);font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.07em;padding:10px 12px;border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:11px 12px;border-bottom:1px solid #efeff2;vertical-align:top}
tbody tr:last-child td{border-bottom:0}
tbody tr:hover td{background:#fafaff}
td .cname{font-weight:650;text-transform:capitalize;white-space:nowrap}
td .ev{color:var(--mut);word-wrap:break-word;min-width:220px}
td .fix{color:var(--ink);min-width:170px}
td .idx{color:var(--faint)}
.pill{display:inline-block;font-size:11px;font-weight:750;letter-spacing:.05em;border-radius:999px;padding:2.5px 9px;white-space:nowrap}
.pill.pass,.pill.GAS{background:var(--gasbg);color:var(--gas)}
.pill.warn,.pill.PANTAU{background:var(--warnbg);color:var(--warn)}
.pill.fail,.pill.BUNUH{background:var(--failbg);color:var(--fail)}
tr.clickable{cursor:pointer}
/* ---------- agents / examples / steps ---------- */
.agents{display:grid;grid-template-columns:repeat(3,1fr);gap:14px}
.agent{border:1px solid var(--line);border-radius:var(--radius);padding:18px;background:#fff}
.agent h3{margin:0 0 3px;font-size:15px}.agent ul{margin:12px 0 0;padding:0;list-style:none;font-size:13px;color:var(--mut)}
.agent li{display:flex;justify-content:space-between;gap:8px;padding:6px 0;border-top:1px solid #efeff2;text-transform:capitalize}
.exgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(198px,1fr));gap:14px}
.ex{background:#fff;border:1px solid var(--line);border-radius:var(--radius);padding:18px;cursor:pointer;text-align:left;font:inherit;color:var(--ink)}
.ex:hover{border-color:#c7c7f5;box-shadow:0 6px 20px rgba(23,23,28,.06)}
.ex h3{margin:0 0 8px;font-size:15px}.ex p{color:var(--mut);font-size:13px;margin:10px 0 0}
.steps{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}
.stepc{background:#fff;border:1px solid var(--line);border-radius:var(--radius);padding:18px}
.stepc .n{font-size:12px;font-weight:800;color:var(--acc)}
.stepc h3{margin:7px 0 5px;font-size:15px}.stepc p{color:var(--mut);font-size:13.5px;margin:0}
.toolbar{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:8px}
.toolbar input{flex:1;min-width:170px}.toolbar select{width:auto}
.ghost{border:1px solid var(--line);background:#fff;border-radius:9px;padding:8px 14px;cursor:pointer;font:inherit;font-size:13.5px;color:var(--ink)}
.ghost:hover{border-color:var(--acc);color:var(--acc)}.ghost.danger{padding:5px 11px;font-size:12.5px}
.ghost.danger:hover{border-color:var(--fail);color:var(--fail)}
.rowBtns{display:flex;gap:9px;flex-wrap:wrap;margin-top:16px}
.detailBrief{white-space:pre-wrap;background:#fafafa;border:1px solid var(--line);border-radius:10px;padding:14px;font-size:13px;max-height:260px;overflow:auto}
details{background:#fff;border:1px solid var(--line);border-radius:11px;padding:15px 18px;margin-top:10px}
summary{font-weight:650;cursor:pointer;font-size:14.5px}details p{color:var(--mut);font-size:14px;margin:10px 0 2px}
footer{color:var(--mut);font-size:13px;padding:26px 32px 40px;border-top:1px solid var(--line);max-width:1180px;margin:0 auto}
.modal{position:fixed;inset:0;background:rgba(16,16,20,.5);display:none;align-items:center;justify-content:center;padding:18px;z-index:50}
.modal.open{display:flex}.sheet{background:#fff;border-radius:16px;max-width:420px;width:100%;padding:26px;box-shadow:0 24px 60px rgba(0,0,0,.25)}
.sheet h2{margin:0 0 4px;font-size:20px;letter-spacing:-.01em}
.tabs{display:flex;gap:8px;margin:16px 0}.tabs button{flex:1;padding:9px;border-radius:9px;border:1px solid var(--line);background:#fff;cursor:pointer;font:inherit;font-weight:650}
.tabs button.on{background:var(--ink);color:#fff;border-color:var(--ink)}
@media(max-width:980px){.kpis{grid-template-columns:repeat(2,1fr)}.grid{grid-template-columns:1fr}.agents,.steps{grid-template-columns:1fr 1fr}}
@media(max-width:820px){.shell{flex-direction:column}aside{width:auto;flex:none;height:auto;position:static}
 aside nav{display:flex;flex-wrap:wrap;gap:2px}.navlabel{display:none}.sidefoot{border:0;padding-top:8px}
 .wrap{padding:22px 18px 56px}.topbar{padding:11px 18px}h1{font-size:27px}.agents,.steps{grid-template-columns:1fr}}
</style></head><body>
<div class="shell">
<aside>
 <div class="logo"><span class="mark">B</span><span>BriefGate<small>Hackathon brief auditor</small></span></div>
 <div class="navlabel">Audit</div>
 <nav>
  <a href="#top" class="on"><span class="ic">◈</span>Overview</a>
  <a href="#check"><span class="ic">✓</span>Check a brief<span class="cnt">11 checks</span></a>
  <a href="#checksCard"><span class="ic">☰</span>Checks detail</a>
  <a href="#agents"><span class="ic">⬡</span>Multi-agent split<span class="cnt">3 + 1</span></a>
 </nav>
 <div class="navlabel">Workspace</div>
 <nav>
  <a href="#workspace"><span class="ic">▤</span>My workspace</a>
  <a href="#examples"><span class="ic">▶</span>Real examples<span class="cnt">5</span></a>
  <a href="#how"><span class="ic">?</span>How it works</a>
  <a href="#upstream"><span class="ic">↗</span>Upstream status</a>
 </nav>
 <div class="sidefoot">
  <div class="live"><span class="dot"></span>Service live · deterministic engine</div>
  <div class="who" id="who"></div>
  <button class="sbtn" id="loginBtn">Log in</button>
  <button class="sbtn primary" id="signupBtn">Create free account</button>
  <button class="sbtn" id="logoutBtn" style="display:none">Log out</button>
 </div>
</aside>
<main id="top">
 <div class="topbar"><span class="crumb">BriefGate&nbsp;/&nbsp;<b>Overview</b></span><span class="sp"></span>
  <button class="tbtn" id="heroSample">Try the Cortensor sample</button>
  <button class="tbtn primary" onclick="document.getElementById('check').scrollIntoView({behavior:'smooth'})">Check a brief — free</button></div>
 <div class="wrap">
  <div class="eyebrow">Cortensor Hackathon #5 · OpenMinion agents</div>
  <h1>Don't build for weeks on a brief that was never going to pay.</h1>
  <p class="lede">Paste any hackathon brief. BriefGate runs <b>eleven deterministic checks</b> — prize rail, amounts, payout terms, entry fee, KYC timing, eligibility, deadline, required stack, submission items, channel, judging criteria — with three specialist agents, and gives one verdict: <b>GAS</b> go, <b>PANTAU</b> watch, <b>BUNUH</b> kill. Every check quotes its evidence from your text.</p>

  <div class="kpis">
   <div class="kpi"><div class="v num">11</div><div class="l">Deterministic checks per brief</div><div class="d">Evidence quoted, never invented</div></div>
   <div class="kpi"><div class="v num">3<small> + 1</small></div><div class="l">Specialist agents + coordinator</div><div class="d">11/11 coverage verified</div></div>
   <div class="kpi"><div class="v num" id="statAudits">–</div><div class="l">Saved audits on this service</div><div class="d" id="statUsers">Free accounts, saved history</div></div>
   <div class="kpi"><div class="v num">0</div><div class="l">Entry fee, ever</div><div class="d">Guests can audit without an account</div></div>
  </div>

  <div class="grid" id="check">
   <div class="card"><div class="step">Step 1</div><h2>Paste the brief</h2>
    <p class="sub">Copy the full listing text — prizes, deadline, rules, submission requirements. Works as guest; log in to save it to your workspace.</p>
    <label for="title">Title (optional)</label><input id="title" placeholder="e.g. Cortensor Hackathon #5">
    <label for="brief">Hackathon brief</label><textarea id="brief" placeholder="Paste the brief here…"></textarea>
    <div class="samples" id="samples"></div>
    <button class="cta" id="run">Run the 11 checks</button>
    <div class="err" id="err"></div><div class="ok" id="savedOk"></div>
   </div>
   <div class="card"><div class="step">Step 2</div><h2>Verdict &amp; next steps</h2>
    <p class="sub">Evidence is quoted from the brief you pasted — nothing is invented. Deterministic code decides; agents explain tool output only.</p>
    <div class="empty" id="empty">No audit yet.<br>Load a real example below or paste your own brief, then run the checks.</div>
    <div class="verdict" id="verdict"><div class="row"><div class="v" id="vword"></div><div class="frac num" id="vfrac"></div></div>
     <div id="vwhy" style="margin-top:8px;font-size:14.5px"></div>
     <div class="meter"><i class="m-pass" id="mPass"></i><i class="m-warn" id="mWarn"></i><i class="m-fail" id="mFail"></i></div>
     <div id="vscore" style="font-weight:650;font-size:14px"></div></div>
    <div class="facts" id="facts" style="display:none"></div>
    <div id="warnings" style="margin-top:14px;font-size:13.5px;color:var(--warn)"></div>
    <div id="nextSteps" style="margin-top:14px"></div>
    <div class="rowBtns" id="exportBtns" style="display:none">
     <button class="ghost" id="copyReport">Copy report (Markdown)</button>
     <button class="ghost" id="dlJson">Download JSON</button></div>
   </div>
  </div>

  <section class="card" id="checksCard" style="display:none">
   <div class="step">Detail</div><h2>The eleven checks</h2>
   <p class="sub">GAS = pass · WARN = confirm before building · FAIL = red flag. Evidence is copied from the brief; the fix says what to confirm.</p>
   <div class="tblwrap"><table><thead><tr><th>#</th><th>Check</th><th>Status</th><th>Evidence from the brief</th><th>Fix / confirm</th></tr></thead>
   <tbody id="checks"></tbody></table></div>
  </section>

  <div class="sechead" id="agents"><h2>Multi-agent split</h2><p>Three OpenMinion specialists, disjoint slices; a coordinator merges and verifies 11/11 exactly once.</p></div>
  <div class="agents" id="agentGrid">
   <div class="agent"><h3>Prize agent</h3><p class="sub">Rail, amounts, payout terms</p></div>
   <div class="agent"><h3>Risk agent</h3><p class="sub">Entry fee, KYC timing, eligibility</p></div>
   <div class="agent"><h3>Submission agent</h3><p class="sub">Deadline, stack, items, channel, judging</p></div>
  </div>
  <p class="sub" id="coord" style="margin-top:12px">Run an audit to fill in each agent's slice.</p>

  <div class="sechead" id="examples"><h2>Real examples — click to run</h2><p>Five briefs with known outcomes, audited live by the same engine. No canned results.</p></div>
  <div class="exgrid" id="exGrid"></div>

  <div class="sechead" id="how"><h2>How it works</h2></div>
  <div class="steps">
   <div class="stepc"><div class="n">01</div><h3>Paste the brief</h3><p>The full listing text from DoraHacks, Devpost, a docs page — anywhere. Up to 200 KB.</p></div>
   <div class="stepc"><div class="n">02</div><h3>Eleven checks run</h3><p>Deterministic rules extract prize rail, amounts, deadline, fee, KYC timing and more, quoting evidence for each.</p></div>
   <div class="stepc"><div class="n">03</div><h3>Agents explain</h3><p>Three specialist agents narrate their slice from tool output only. The brief itself never enters a model prompt.</p></div>
   <div class="stepc"><div class="n">04</div><h3>Decide &amp; save</h3><p>GAS, PANTAU or BUNUH with next steps. With a free account the audit is saved to your workspace history.</p></div>
  </div>

  <section class="card" id="workspace">
   <div class="step">Workspace</div><h2>My workspace</h2>
   <p class="sub" id="wsSub">Log in to save audits and reopen them later. Guest audits show in the instance list below.</p>
   <div class="toolbar"><input id="wsSearch" placeholder="Search saved audits…">
   <select id="wsVerdict"><option value="">All verdicts</option><option>GAS</option><option>PANTAU</option><option>BUNUH</option></select>
   <button class="ghost" id="wsRefresh">Refresh</button></div>
   <div class="tblwrap"><table><thead><tr><th>When</th><th>Brief</th><th>Verdict</th><th>Checks</th><th></th></tr></thead>
   <tbody id="wsBody"><tr><td colspan="5" style="color:var(--mut)">Nothing here yet.</td></tr></tbody></table></div>
   <div id="detail" style="margin-top:18px"></div>
  </section>

  <div class="grid" style="margin-top:16px">
   <section class="card" style="margin:0"><h2>Recent audits on this instance</h2>
    <p class="sub">Latest checks run here, guests included (in memory, cleared on restart).</p>
    <div class="tblwrap"><table><thead><tr><th>When (UTC)</th><th>Brief</th><th>Verdict</th></tr></thead>
    <tbody id="histBody"><tr><td colspan="3" style="color:var(--mut)">Nothing audited yet.</td></tr></tbody></table></div></section>
   <section class="card" style="margin:0" id="upstream"><h2>Upstream status</h2>
    <p class="sub">Recorded 13 Dec 2026 — this service holds no GitHub credential, so this is a dated record, not a live feed.</p>
    <div class="tblwrap"><table><thead><tr><th>Ref</th><th>State</th><th>Note</th></tr></thead><tbody id="issueBody"></tbody></table></div>
    <p class="sub" style="margin-top:12px">Source: <a href="https://github.com/dululac-pixel/briefgate-cortensor">github.com/dululac-pixel/briefgate-cortensor</a></p></section>
  </div>

  <div class="sechead"><h2>Questions</h2></div>
  <details><summary>Is BriefGate free? Do I need an account?</summary><p>Free, and no account needed to run checks. A free account saves your audits to a workspace history you can search, reopen and export.</p></details>
  <details><summary>What do GAS, PANTAU and BUNUH mean?</summary><p>GAS = go, no red flag found in the text. PANTAU = watch, confirm the warnings first. BUNUH = kill, a hard red flag such as an entry fee was found.</p></details>
  <details><summary>Is my brief text stored or sent to a model?</summary><p>Guest audits are not saved beyond the instance's recent list. Saved audits live in your workspace. The deterministic engine reads the text; agents only see tool output, never the raw brief in a prompt.</p></details>
  <details><summary>Does GAS guarantee the hackathon pays?</summary><p>No. GAS means no red flag was found in this text. Always confirm deadline, payout rail and KYC timing on the official page before building.</p></details>
 </div>
 <footer>BriefGate — built for Cortensor Hackathon #5 with the OpenMinion 0.1 Python SDK. Rule-based verdicts with quoted evidence; confirm on the official page before you build.</footer>
</main>
</div>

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
async function loadStats(){try{const d=await api("/api/stats");$("statAudits").textContent=d.saved_audits;
 $("statUsers").textContent=d.users+" free account"+(d.users===1?"":"s")+" on this service";}catch(e){}}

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
  const ul=el("ul");s.checks.forEach(c=>{const li=el("li");
   li.appendChild(el("span",null,c.check.replaceAll("_"," ")));
   li.appendChild(el("span","pill "+c.status,LABEL[c.status]));ul.appendChild(li);});
  card.appendChild(ul);g.appendChild(card);});
 const c=multi.coordinator;
 $("coord").textContent="Coordinator: "+c.checks_covered+"/11 checks covered · partition complete: "+
  (c.partition_complete?"yes":"NO")+" · "+c.check_summary.pass+" GAS, "+c.check_summary.warn+" WARN, "+c.check_summary.fail+" FAIL.";}

function renderResult(d,scroll){lastPayload=d;const a=d.audit;
 $("empty").style.display="none";const v=$("verdict");v.style.display="block";v.className="verdict v-"+a.verdict;
 $("vword").textContent=a.verdict;$("vwhy").textContent=a.why;
 const s=a.check_summary;
 $("vfrac").innerHTML=s.pass+'<small> / 11 checks pass</small>';
 $("mPass").style.width=(s.pass/11*100)+"%";
 $("mWarn").style.width=(s.warn/11*100)+"%";$("mFail").style.width=(s.fail/11*100)+"%";
 $("vscore").textContent=s.pass+" GAS · "+s.warn+" WARN · "+s.fail+" FAIL";
 const f=$("facts");f.style.display="grid";f.innerHTML="";
 [["Prize rails",a.prize_rails_named.join(", ")||"none named"],["Amounts",a.amounts_named.join(", ")||"none named"],
  ["Deadline",a.deadline_lines[0]||"not found"],["Submission items",a.submission_items_named.join(", ")||"none named"]]
  .forEach(([k,val])=>{const div=el("div");div.appendChild(el("b",null,k));div.appendChild(el("span",null,val));f.appendChild(div);});
 const w=$("warnings");w.innerHTML="";a.warnings.forEach(x=>w.appendChild(el("div",null,"⚠ "+x)));
 const ns=$("nextSteps");ns.innerHTML="";
 if(d.next_steps&&d.next_steps.length){ns.appendChild(el("b",null,"Next steps"));
  const ul=el("ul");ul.style.cssText="margin:8px 0 0;padding-left:18px;font-size:14px";
  d.next_steps.forEach(x=>ul.appendChild(el("li",null,x.fix)));ns.appendChild(ul);}
 $("exportBtns").style.display="flex";
 const tb=$("checks");tb.innerHTML="";
 a.checks.forEach((c,i)=>{const tr=el("tr");
  tr.appendChild(el("td","idx num",String(i+1)));
  const tdName=el("td");tdName.appendChild(el("span","cname",c.check.replaceAll("_"," ")));tr.appendChild(tdName);
  const tdPill=el("td");tdPill.appendChild(el("span","pill "+c.status,LABEL[c.status]));tr.appendChild(tdPill);
  const tdEv=el("td");tdEv.appendChild(el("div","ev",c.evidence||"No evidence in brief."));tr.appendChild(tdEv);
  tr.appendChild(el("td","fix",c.fix||"—"));tb.appendChild(tr);});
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
