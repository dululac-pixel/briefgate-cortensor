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
    "sample": ("Complete sample brief", "sample-brief.md", "GO"),
    "cortensor": ("Cortensor Hackathon #5 (real brief)", "examples/cortensor-brief.md", "GO"),
    "full": ("Complete brief", "examples/full-brief.md", "GO"),
    "fee": ("Entry-fee brief", "examples/fee-brief.md", "KILL"),
    "kyc": ("Upfront-KYC brief", "examples/kyc-upfront-brief.md", "WATCH"),
    "nocrypto": ("No crypto rail", "examples/no-crypto-brief.md", "WATCH"),
}

ISSUE_STATUS = [
    {"ref": "#808", "state": "maintainer investigation",
     "url": "https://github.com/openminion/openminion/issues/808",
     "note": "Echo/provider findings shared; awaiting maintainer follow-up."},
    {"ref": "#1129", "state": "maintainer investigation",
     "url": "https://github.com/openminion/openminion/issues/1129",
     "note": "Tool-only prompt: embedding the raw brief broke real-model turns; evidence shared, awaiting maintainer follow-up."},
    {"ref": "#1130", "state": "maintainer investigation",
     "url": "https://github.com/openminion/openminion/issues/1130",
     "note": "Partial multi-agent run exited 0 upstream; BriefGate now keeps structured per-turn results and exits non-zero on partial runs."},
    {"ref": "multi-agent", "state": "partial (honest)", "url": "",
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
            c.execute("DELETE FROM sessions WHERE expires<=?", (int(time.time()),))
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
        if verdict in ("GO", "WATCH", "KILL"):
            sql += " AND verdict=?"; args.append(verdict)
        if q:
            sql += " AND title LIKE ? ESCAPE '\\'"
            esc = q[:80].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            args.append(f"%{esc}%")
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
    """Recent guest audits, isolated per guest cookie (in memory only).

    Titles are never shared across guests: entries are keyed by a hash of
    the random guest token, capped per guest and across guests.
    """

    def __init__(self, cap: int = 50, max_guests: int = 500):
        self._cap = cap
        self._max_guests = max_guests
        self._by_guest: dict[str, deque] = {}
        self._lock = threading.Lock()
        self._seq = 0

    @staticmethod
    def _key(guest_id: str) -> str:
        return hashlib.sha256((guest_id or "anonymous").encode()).hexdigest()

    def add(self, title: str, result: dict, guest_id: str = "anonymous") -> dict:
        with self._lock:
            self._seq += 1
            entry = {"id": self._seq,
                     "at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
                     "title": title[:120] or "Untitled brief",
                     "verdict": result["verdict"],
                     "summary": result["check_summary"]}
            key = self._key(guest_id)
            if key not in self._by_guest:
                if len(self._by_guest) >= self._max_guests:
                    self._by_guest.pop(next(iter(self._by_guest)))
                self._by_guest[key] = deque(maxlen=self._cap)
            self._by_guest[key].appendleft(entry)
            return entry

    def list(self, guest_id: str = "anonymous") -> list:
        with self._lock:
            return list(self._by_guest.get(self._key(guest_id), ()))


HISTORY = History()


def audit_payload(brief: str, title: str = "", user: dict | None = None,
                  guest_id: str = "anonymous") -> dict:
    if not isinstance(brief, str) or not brief.strip():
        raise ValueError("Paste a hackathon brief first — the text is empty.")
    if len(brief.encode("utf-8")) > MAX_INPUT_BYTES:
        raise ValueError(f"Brief is larger than the {MAX_INPUT_BYTES // 1000} KB limit.")
    if not isinstance(title, str):
        raise ValueError("Title must be text.")
    result = audit_brief(brief)
    multi = specialist_audit(brief)
    clean_title = title.strip() or _first_line(brief)
    payload = {"audit": result, "multi_agent": multi, "title": clean_title}
    entry = HISTORY.add(clean_title, result, guest_id)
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
    if result["verdict"] == "GO" and not steps:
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
    if not isinstance(payload, dict) or not isinstance(payload.get("audit"), dict):
        raise ValueError("payload with audit required")
    a = payload["audit"]
    summary = a.get("check_summary")
    if (a.get("verdict") not in ("GO", "WATCH", "KILL")
            or not isinstance(a.get("why"), str)
            or not isinstance(summary, dict)
            or not all(isinstance(summary.get(k), int) for k in ("pass", "warn", "fail"))
            or not isinstance(a.get("checks"), list)
            or not all(isinstance(c, dict) and isinstance(c.get("check"), str)
                       and c.get("status") in ("pass", "warn", "fail")
                       and isinstance(c.get("evidence", ""), str)
                       and isinstance(c.get("fix", ""), str)
                       for c in a["checks"])):
        raise ValueError("malformed audit payload")
    lines = [f"# BriefGate report — {title}", "",
             f"**Verdict: {a['verdict'].title()}** — {a['why']}",
             f"Checks: {a['check_summary']['pass']} pass · "
             f"{a['check_summary']['warn']} WARN · {a['check_summary']['fail']} FAIL", ""]
    for c in a["checks"]:
        lines.append(f"- **{c['check']}** [{c['status'].upper()}] {c.get('evidence','')}")
        if c.get("fix"):
            lines.append(f"  - Fix: {c['fix']}")
    lines += ["", "Rule-based: GO means no red flag found in this text, not a guarantee."]
    return "\n".join(lines) + "\n"


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>BriefGate — Is this brief worth building on?</title>
<meta name="description" content="Check a hackathon brief in seconds. 11 checks, quoted evidence, one clear verdict.">
<style>:root{--ink:#e8f6ff;--mut:#9fb3c8;--faint:#6b7f96;--line:rgba(0,240,255,.18);--bg:#05060f;--card:rgba(13,18,38,.72);
--gas:#00ff9d;--gasbg:rgba(0,255,157,.12);--warn:#ffd60a;--warnbg:rgba(255,214,10,.12);--fail:#ff3860;--failbg:rgba(255,56,96,.14);
--acc:#00f0ff;--acc2:#ff2ea6;--side:rgba(7,9,22,.92);--side2:rgba(0,240,255,.08);--sidetx:#9fb3c8;--radius:14px;
--shadow:0 0 0 1px rgba(0,240,255,.06),0 18px 50px rgba(0,0,0,.55),0 0 32px rgba(0,240,255,.06)}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,sans-serif;color:var(--ink);-webkit-font-smoothing:antialiased;
background:radial-gradient(900px 500px at 85% -10%,rgba(255,46,166,.22),transparent 60%),radial-gradient(1000px 600px at -10% 0%,rgba(0,240,255,.20),transparent 60%),radial-gradient(700px 500px at 50% 110%,rgba(124,58,237,.22),transparent 60%),var(--bg);background-attachment:fixed}
body::before{content:"";position:fixed;inset:0;pointer-events:none;z-index:0;
background:linear-gradient(rgba(0,240,255,.045) 1px,transparent 1px),linear-gradient(90deg,rgba(0,240,255,.045) 1px,transparent 1px);background-size:44px 44px;
mask-image:radial-gradient(ellipse at 50% 0%,#000 30%,transparent 85%)}
a{color:var(--acc);text-decoration:none}a:hover{text-decoration:underline;text-shadow:0 0 12px rgba(0,240,255,.7)}
.num{font-variant-numeric:tabular-nums;letter-spacing:-.02em}
.shell{display:flex;min-height:100vh;position:relative;z-index:1}
aside{width:224px;flex:0 0 224px;background:var(--side);backdrop-filter:blur(14px);border-right:1px solid var(--line);color:var(--sidetx);position:sticky;top:0;height:100vh;display:flex;flex-direction:column;padding:18px 12px}
.logo{display:flex;align-items:center;gap:10px;color:#fff;font-weight:700;font-size:16px;padding:4px 8px 16px;letter-spacing:.01em}
.logo .mark{width:28px;height:28px;display:grid;place-items:center;font-size:14px;font-weight:800;color:#05060f;background:linear-gradient(135deg,var(--acc),var(--acc2));clip-path:polygon(0 0,100% 0,100% 72%,72% 100%,0 100%);box-shadow:0 0 18px rgba(0,240,255,.55)}
.logo small{display:block;font-size:10.5px;font-weight:500;letter-spacing:.14em;text-transform:uppercase;color:var(--acc)}
.navlabel{font-size:10.5px;font-weight:700;letter-spacing:.16em;text-transform:uppercase;color:#54677f;padding:18px 8px 6px}
aside nav a{white-space:nowrap;display:flex;align-items:center;gap:9px;color:var(--sidetx);padding:7px 9px;border-radius:9px;font-size:13.5px;border:1px solid transparent;transition:.18s}
aside nav a:hover{background:var(--side2);color:#fff;text-decoration:none;border-color:var(--line)}
aside nav a.on{background:linear-gradient(90deg,rgba(0,240,255,.16),rgba(255,46,166,.10));color:#fff;border-color:rgba(0,240,255,.35);box-shadow:inset 2px 0 0 var(--acc),0 0 16px rgba(0,240,255,.12)}
aside nav a .ic{width:15px;text-align:center;color:var(--acc);font-size:12px}
aside nav a .cnt{white-space:nowrap;margin-left:auto;font-size:10.5px;font-family:ui-monospace,Menlo,monospace;color:var(--acc);border:1px solid rgba(0,240,255,.35);border-radius:999px;padding:0 7px;line-height:18px}
.sidefoot{margin-top:auto;border-top:1px solid var(--line);padding-top:14px}
.live{display:flex;align-items:center;gap:7px;font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:var(--gas);padding:0 8px 10px}
.dot{width:7px;height:7px;border-radius:50%;background:var(--gas);box-shadow:0 0 10px var(--gas);animation:pulse 1.8s infinite}
@keyframes pulse{50%{opacity:.35}}
.who{color:#fff;font-size:13px;padding:0 8px 8px;min-height:16px}
.sbtn{display:block;width:100%;text-align:center;border:1px solid var(--line);background:rgba(255,255,255,.03);color:var(--ink);border-radius:9px;padding:8px 10px;cursor:pointer;font:inherit;font-size:13.5px;margin-top:7px;transition:.18s}
.sbtn.primary{background:linear-gradient(90deg,var(--acc),var(--acc2));border:0;color:#05060f;font-weight:750;box-shadow:0 0 20px rgba(255,46,166,.35)}
.sbtn:hover{filter:brightness(1.15);transform:translateY(-1px)}
main{flex:1;min-width:0}
.topbar{position:sticky;top:0;z-index:20;background:rgba(5,6,15,.72);backdrop-filter:blur(16px);border-bottom:1px solid var(--line);display:flex;align-items:center;gap:24px;padding:0 34px;height:56px}
.crumb{font-size:13.5px;color:var(--mut)}.crumb b{color:#fff;font-weight:700;letter-spacing:.02em}
.tabs-top{display:flex;gap:22px;height:100%}
.tabs-top a{display:flex;align-items:center;color:var(--mut);font-size:13.5px;border-bottom:2px solid transparent;transition:.18s}
.tabs-top a.on{color:#fff;border-bottom-color:var(--acc2);font-weight:650;text-shadow:0 0 14px rgba(255,46,166,.6)}
.tabs-top a:hover{color:#fff;text-decoration:none}
.topbar .sp{flex:1}
.tbtn{border:1px solid var(--line);background:rgba(255,255,255,.04);border-radius:9px;padding:7px 14px;cursor:pointer;font:inherit;font-size:13.5px;color:var(--ink);transition:.18s}
.tbtn.primary{background:linear-gradient(90deg,var(--acc),var(--acc2));border:0;color:#05060f;font-weight:750;box-shadow:0 0 20px rgba(0,240,255,.35)}
.tbtn:hover{border-color:var(--acc);transform:translateY(-1px)}
.wrap{max-width:1180px;margin:0 auto;padding:40px 34px 80px}
.eyebrow{font-size:11px;font-weight:700;letter-spacing:.2em;text-transform:uppercase;color:var(--acc);font-family:ui-monospace,Menlo,monospace}
.eyebrow::before{content:"▸ "}
h1{font-size:44px;line-height:1.08;letter-spacing:-.03em;margin:12px 0 12px;max-width:720px;font-weight:800;color:#fff}
h1 em{font-style:normal;background:linear-gradient(90deg,var(--acc),var(--acc2));-webkit-background-clip:text;background-clip:text;color:transparent;filter:drop-shadow(0 0 18px rgba(255,46,166,.35))}
.lede{color:var(--mut);font-size:16px;max-width:640px;margin:0;line-height:1.65}.lede b{color:#fff;font-weight:650}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin:32px 0 18px}
.kpi{background:var(--card);backdrop-filter:blur(14px);border:1px solid var(--line);border-radius:var(--radius);padding:18px 20px;box-shadow:var(--shadow);position:relative;overflow:hidden;transition:.2s}
.kpi::before{content:"";position:absolute;inset:0 0 auto;height:2px;background:linear-gradient(90deg,var(--acc),var(--acc2))}
.kpi:hover{transform:translateY(-2px);border-color:rgba(0,240,255,.45)}
.kpi .l{color:var(--faint);font-size:11px;font-weight:700;letter-spacing:.14em;text-transform:uppercase}
.kpi .v{font-size:38px;font-weight:800;line-height:1.1;margin-top:12px;color:#fff;text-shadow:0 0 24px rgba(0,240,255,.45)}
.kpi .v small{font-size:20px;color:var(--acc);font-weight:700}
.kpi .d{font-size:12.5px;margin-top:7px;color:var(--mut)}
.grid{display:grid;grid-template-columns:1.05fr .95fr;gap:16px;align-items:start}
.card{background:var(--card);backdrop-filter:blur(14px);border:1px solid var(--line);border-radius:var(--radius);padding:24px;box-shadow:var(--shadow)}
.card h2{margin:0 0 4px;font-size:18px;letter-spacing:-.01em;font-weight:720;color:#fff}
.card .step{font-size:10.5px;font-weight:700;letter-spacing:.18em;text-transform:uppercase;color:var(--acc2);margin-bottom:6px;font-family:ui-monospace,Menlo,monospace}
.sub{color:var(--mut);font-size:13.5px;margin:0 0 14px;line-height:1.6}
label{font-size:12px;font-weight:650;letter-spacing:.06em;text-transform:uppercase;color:var(--faint);display:block;margin:16px 0 6px}
input,textarea,select{width:100%;border:1px solid rgba(0,240,255,.22);border-radius:10px;padding:10px 13px;font:inherit;font-size:14px;background:rgba(3,5,14,.65);color:var(--ink);transition:.18s}
input::placeholder,textarea::placeholder{color:#4d6076}
input:focus,textarea:focus,select:focus{outline:none;border-color:var(--acc);box-shadow:0 0 0 3px rgba(0,240,255,.16),0 0 20px rgba(0,240,255,.14)}
textarea{min-height:200px;resize:vertical;font-size:13px;line-height:1.6;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.samples{display:flex;gap:7px;flex-wrap:wrap;margin-top:12px}
.chip{border:1px solid var(--line);background:rgba(255,255,255,.03);border-radius:999px;padding:5px 12px;cursor:pointer;font-size:12.5px;color:var(--mut);font:inherit;transition:.18s}
.chip:hover{border-color:var(--acc2);color:#fff;box-shadow:0 0 14px rgba(255,46,166,.25)}
.cta{margin-top:18px;width:100%;background:linear-gradient(90deg,var(--acc),var(--acc2));color:#05060f;border:0;border-radius:11px;padding:13px;font-size:15px;font-weight:800;letter-spacing:.02em;cursor:pointer;font:inherit;box-shadow:0 8px 30px rgba(255,46,166,.35);transition:.18s}
.cta:hover{filter:brightness(1.1);transform:translateY(-1px)}.cta:disabled{opacity:.55;cursor:wait;transform:none}
.err{display:none;margin-top:12px;background:var(--failbg);color:#ff8fa8;border:1px solid rgba(255,56,96,.4);border-radius:10px;padding:11px 13px;font-size:13.5px}
.ok{display:none;margin-top:12px;background:var(--gasbg);color:var(--gas);border:1px solid rgba(0,255,157,.35);border-radius:10px;padding:11px 13px;font-size:13.5px}
.empty{color:var(--faint);border:1px dashed rgba(0,240,255,.3);border-radius:var(--radius);padding:52px 18px;text-align:center;font-size:14px;background:rgba(0,240,255,.03)}
.verdict{border:1px solid var(--line);border-left:3px solid var(--faint);border-radius:var(--radius);padding:20px 22px;display:none;background:rgba(3,5,14,.55)}
.verdict .row{display:flex;align-items:baseline;gap:14px;flex-wrap:wrap}
.verdict .v{font-size:46px;font-weight:850;line-height:1;letter-spacing:-.03em}
.verdict .frac{font-size:22px;font-weight:700;color:var(--mut)}
.verdict .frac small{font-size:13px;font-weight:500;color:var(--faint)}
.v-GO{border-left-color:var(--gas);box-shadow:0 0 28px rgba(0,255,157,.14)}.v-GO .v{color:var(--gas);text-shadow:0 0 26px rgba(0,255,157,.55)}
.v-WATCH{border-left-color:var(--warn);box-shadow:0 0 28px rgba(255,214,10,.12)}.v-WATCH .v{color:var(--warn);text-shadow:0 0 26px rgba(255,214,10,.5)}
.v-KILL{border-left-color:var(--fail);box-shadow:0 0 28px rgba(255,56,96,.16)}.v-KILL .v{color:var(--fail);text-shadow:0 0 26px rgba(255,56,96,.55)}
#vwhy{color:var(--mut);line-height:1.65}
.meter{height:7px;border-radius:99px;background:rgba(255,255,255,.08);overflow:hidden;display:flex;margin:18px 0 9px}
.meter i{display:block;height:100%}.m-pass{background:var(--gas);box-shadow:0 0 12px var(--gas)}.m-warn{background:var(--warn)}.m-fail{background:var(--fail)}
.facts{display:grid;grid-template-columns:1fr 1fr;gap:0;margin-top:18px;font-size:13.5px;border:1px solid var(--line);border-radius:var(--radius);overflow:hidden}
.facts div{padding:12px 15px;border-bottom:1px solid var(--line);word-wrap:break-word;background:rgba(3,5,14,.4)}
.facts div:nth-child(odd){border-right:1px solid var(--line)}
.facts b{display:block;font-size:10.5px;color:var(--acc);text-transform:uppercase;letter-spacing:.14em;margin-bottom:3px;font-weight:700}
section{margin-top:16px}
.sechead{display:flex;align-items:baseline;gap:14px;margin:38px 0 14px;flex-wrap:wrap}
.sechead h2{margin:0;font-size:22px;letter-spacing:-.02em;font-weight:780;color:#fff}
.sechead h2::before{content:"// ";color:var(--acc2);font-family:ui-monospace,Menlo,monospace;font-size:16px}
.sechead p{margin:0;color:var(--mut);font-size:13.5px;max-width:760px;line-height:1.6}
.tblwrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th{text-align:left;color:var(--acc);font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.14em;padding:10px 12px;border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:10px 12px;border-bottom:1px solid rgba(0,240,255,.08);vertical-align:top;color:var(--ink)}
tbody tr:last-child td{border-bottom:0}
tbody tr:hover td{background:rgba(0,240,255,.05)}
td .cname{font-weight:650;text-transform:capitalize;white-space:nowrap;color:#fff}
td .ev{color:var(--mut);word-wrap:break-word;min-width:220px;line-height:1.55}
td .fix{color:var(--ink);min-width:170px;line-height:1.55}
td .idx{color:var(--faint);font-family:ui-monospace,Menlo,monospace}
.pill{display:inline-block;font-size:10.5px;font-weight:750;letter-spacing:.08em;text-transform:uppercase;border-radius:999px;padding:3px 9px;white-space:nowrap;border:1px solid}
.pill.pass,.pill.GO{background:var(--gasbg);color:var(--gas);border-color:rgba(0,255,157,.45)}
.pill.warn,.pill.WATCH{background:var(--warnbg);color:var(--warn);border-color:rgba(255,214,10,.45)}
.pill.fail,.pill.KILL{background:var(--failbg);color:#ff8fa8;border-color:rgba(255,56,96,.5)}
tr.clickable{cursor:pointer}
.agents{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}
.agent{border:1px solid var(--line);border-radius:var(--radius);padding:20px;background:var(--card);backdrop-filter:blur(14px);box-shadow:var(--shadow);transition:.2s}
.agent:hover{transform:translateY(-2px);border-color:rgba(255,46,166,.45)}
.agent h3{margin:0 0 4px;font-size:15.5px;color:#fff}.agent ul{margin:12px 0 0;padding:0;list-style:none;font-size:13px;color:var(--mut)}
.agent li{display:flex;justify-content:space-between;gap:8px;padding:7px 0;border-top:1px solid rgba(0,240,255,.09);text-transform:capitalize}
.exgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(198px,1fr));gap:16px}
.ex{background:var(--card);backdrop-filter:blur(14px);border:1px solid var(--line);border-radius:var(--radius);padding:20px;cursor:pointer;text-align:left;font:inherit;color:var(--ink);box-shadow:var(--shadow);transition:.2s}
.ex:hover{border-color:rgba(0,240,255,.5);transform:translateY(-2px)}
.ex h3{margin:0 0 9px;font-size:15.5px;color:#fff}.ex p{color:var(--mut);font-size:13px;margin:11px 0 0;line-height:1.6}
.steps{display:grid;grid-template-columns:repeat(4,1fr);gap:16px}
.stepc{background:var(--card);backdrop-filter:blur(14px);border:1px solid var(--line);border-radius:var(--radius);padding:20px;box-shadow:var(--shadow)}
.stepc .n{font-size:13px;font-weight:800;color:var(--acc2);font-family:ui-monospace,Menlo,monospace;text-shadow:0 0 14px rgba(255,46,166,.6)}
.stepc h3{margin:8px 0 6px;font-size:15.5px;color:#fff}.stepc p{color:var(--mut);font-size:13.5px;margin:0;line-height:1.6}
.toolbar{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:10px}
.toolbar input{flex:1;min-width:170px}.toolbar select{width:auto}
.ghost{border:1px solid var(--line);background:rgba(255,255,255,.03);border-radius:9px;padding:8px 14px;cursor:pointer;font:inherit;font-size:13.5px;color:var(--ink);transition:.18s}
.ghost:hover{border-color:var(--acc);color:#fff}.ghost.danger{padding:4px 10px;font-size:12.5px}
.ghost.danger:hover{border-color:var(--fail);color:#ff8fa8}
.rowBtns{display:flex;gap:8px;flex-wrap:wrap;margin-top:16px}
.detailBrief{white-space:pre-wrap;background:rgba(3,5,14,.65);border:1px solid var(--line);border-radius:var(--radius);padding:15px;font-size:13px;max-height:260px;overflow:auto;line-height:1.6}
details{background:var(--card);backdrop-filter:blur(14px);border:1px solid var(--line);border-radius:var(--radius);padding:15px 19px;margin-top:10px;box-shadow:var(--shadow)}
summary{font-weight:650;cursor:pointer;font-size:14px;color:#fff}details p{color:var(--mut);font-size:14px;margin:10px 0 2px;line-height:1.65}
footer{color:var(--faint);font-size:13px;padding:26px 34px 44px;border-top:1px solid var(--line);max-width:1180px;margin:0 auto;line-height:1.65}
.modal{position:fixed;inset:0;background:rgba(2,3,10,.72);backdrop-filter:blur(8px);display:none;align-items:center;justify-content:center;padding:18px;z-index:50}
.modal.open{display:flex}.sheet{background:rgba(10,14,32,.94);border:1px solid rgba(0,240,255,.35);border-radius:16px;max-width:420px;width:100%;padding:28px;box-shadow:0 0 50px rgba(0,240,255,.18)}
.sheet h2{margin:0 0 4px;font-size:21px;letter-spacing:-.01em;color:#fff}
.tabs{display:flex;gap:8px;margin:16px 0}.tabs button{flex:1;padding:9px;border-radius:9px;border:1px solid var(--line);background:rgba(255,255,255,.03);color:var(--ink);cursor:pointer;font:inherit;font-weight:650}
.tabs button.on{background:linear-gradient(90deg,var(--acc),var(--acc2));color:#05060f;border-color:transparent}
@media(max-width:980px){.kpis{grid-template-columns:repeat(2,1fr)}.grid{grid-template-columns:1fr}.agents,.steps{grid-template-columns:1fr 1fr}.tabs-top{display:none}h1{font-size:34px}}
@media(max-width:820px){.shell{flex-direction:column}aside{width:auto;flex:none;height:auto;position:static}
 aside nav{display:flex;flex-wrap:wrap;gap:2px}.navlabel{display:none}.sidefoot{border:0;padding-top:8px}
 .wrap{padding:26px 18px 56px}.topbar{padding:0 18px}h1{font-size:30px}.agents,.steps{grid-template-columns:1fr}}
</style></head><body>
<div class="shell">
<aside>
 <div class="logo"><span class="mark">B</span><span>BriefGate<small>Brief checks</small></span></div>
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
  <div class="live"><span class="dot"></span>Live</div>
  <div class="who" id="who"></div>
  <button class="sbtn" id="loginBtn">Log in</button>
  <button class="sbtn primary" id="signupBtn">Create free account</button>
  <button class="sbtn" id="logoutBtn" style="display:none">Log out</button>
 </div>
</aside>
<main id="top">
 <div class="topbar"><span class="crumb"><b>BriefGate</b></span>
  <nav class="tabs-top"><a href="#top" class="on">Overview</a><a href="#check">Check</a><a href="#workspace">Workspace</a><a href="#examples">Examples</a></nav>
  <span class="sp"></span>
  <button class="tbtn" id="heroSample">Try sample</button>
  <button class="tbtn primary" onclick="document.getElementById('check').scrollIntoView({behavior:'smooth'})">Check a brief</button></div>
 <div class="wrap">
  <div class="eyebrow">Cortensor Hackathon #5 · OpenMinion agent workflow</div>
  <h1>Is this brief <em>worth building</em> on?</h1>
  <p class="lede">Paste a brief. Eleven checks scan the fine print and quote the evidence back — then one clear call: <b>Go</b>, <b>Watch</b>, or <b>Kill</b>.</p>

  <div class="kpis">
   <div class="kpi"><div class="l">Checks per brief</div><div class="v num">11</div><div class="d">Every claim, quoted verbatim</div></div>
   <div class="kpi"><div class="l">Agents + coordinator</div><div class="v num">3<small> + 1</small></div><div class="d">Full 11 of 11 coverage</div></div>
   <div class="kpi"><div class="l">Audits saved</div><div class="v num" id="statAudits">–</div><div class="d" id="statUsers">Saved to your workspace</div></div>
   <div class="kpi"><div class="l">Entry fee</div><div class="v num">0</div><div class="d">Free to run, no account</div></div>
  </div>

  <div class="grid" id="check">
   <div class="card"><div class="step">Step 1</div><h2>Drop the brief</h2>
    <p class="sub">Prizes, deadline, rules — the whole thing.</p>
    <label for="title">Title (optional)</label><input id="title" placeholder="e.g. Cortensor Hackathon #5">
    <label for="brief">Hackathon brief</label><textarea id="brief" placeholder="Paste the brief here…"></textarea>
    <div class="samples" id="samples"></div>
    <button class="cta" id="run">Run the scan</button>
    <div class="err" id="err"></div><div class="ok" id="savedOk"></div>
   </div>
   <div class="card"><div class="step">Step 2</div><h2>The verdict</h2>
    <p class="sub">Straight from your brief. Nothing invented.</p>
    <div class="empty" id="empty">Nothing scanned yet.<br>Load an example, or paste a brief to begin.</div>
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
   <p class="sub">The exact line from the brief — and what to confirm.</p>
   <div class="tblwrap"><table><thead><tr><th>#</th><th>Check</th><th>Status</th><th>Evidence from the brief</th><th>Fix / confirm</th></tr></thead>
   <tbody id="checks"></tbody></table></div>
  </section>

  <div class="sechead" id="agents"><h2>Multi-agent split</h2><p>Three specialists split the work, one coordinator calls it. 11 of 11, every time.</p></div>
  <div class="agents" id="agentGrid">
   <div class="agent"><h3>Prize agent</h3><p class="sub">Rail, amounts, payout terms</p></div>
   <div class="agent"><h3>Risk agent</h3><p class="sub">Entry fee, KYC timing, eligibility</p></div>
   <div class="agent"><h3>Submission agent</h3><p class="sub">Deadline, stack, items, channel, judging</p></div>
  </div>
  <p class="sub" id="coord" style="margin-top:12px">Run an audit to fill in each agent's slice.</p>

  <div class="sechead" id="examples"><h2>Examples</h2><p>Five briefs, scanned live. One real, four red-flag patterns.</p></div>
  <div class="exgrid" id="exGrid"></div>

  <div class="sechead" id="how"><h2>How it works</h2></div>
  <div class="steps">
   <div class="stepc"><div class="n">01</div><h3>Paste the brief</h3><p>From DoraHacks, Devpost, or the docs. Up to 200 KB.</p></div>
   <div class="stepc"><div class="n">02</div><h3>Eleven checks run</h3><p>Prize, deadline, fees, KYC, terms. Each one backed by a quote.</p></div>
   <div class="stepc"><div class="n">03</div><h3>Agents explain</h3><p>Agents narrate the findings. Your brief never enters a prompt.</p></div>
   <div class="stepc"><div class="n">04</div><h3>Decide &amp; save</h3><p>Go, Watch, or Kill — then saved to your workspace.</p></div>
  </div>

  <section class="card" id="workspace">
   <div class="step">Workspace</div><h2>My workspace</h2>
   <p class="sub" id="wsSub">Every scan you save, searchable and exportable.</p>
   <div class="toolbar"><input id="wsSearch" placeholder="Search saved audits…">
   <select id="wsVerdict"><option value="">All verdicts</option><option value="GO">Go</option><option value="WATCH">Watch</option><option value="KILL">Kill</option></select>
   <button class="ghost" id="wsRefresh">Refresh</button></div>
   <div class="tblwrap"><table><thead><tr><th>When</th><th>Brief</th><th>Verdict</th><th>Checks</th><th></th></tr></thead>
   <tbody id="wsBody"><tr><td colspan="5" style="color:var(--mut)">Nothing here yet.</td></tr></tbody></table></div>
   <div id="detail" style="margin-top:18px"></div>
  </section>

  <div class="grid" style="margin-top:16px">
   <section class="card" style="margin:0"><h2>Recent audits</h2>
    <p class="sub">The latest scans on this instance.</p>
    <div class="tblwrap"><table><thead><tr><th>When (UTC)</th><th>Brief</th><th>Verdict</th></tr></thead>
    <tbody id="histBody"><tr><td colspan="3" style="color:var(--mut)">Nothing audited yet.</td></tr></tbody></table></div></section>
   <section class="card" style="margin:0" id="upstream"><h2>Upstream status</h2>
    <p class="sub">Recorded 13 Dec 2026 — a dated record, not a live feed.</p>
    <div class="tblwrap"><table><thead><tr><th>Ref</th><th>State</th><th>Note</th></tr></thead><tbody id="issueBody"></tbody></table></div>
    <p class="sub" style="margin-top:12px">Source: <a href="https://github.com/dululac-pixel/briefgate-cortensor">github.com/dululac-pixel/briefgate-cortensor</a></p></section>
  </div>

  <div class="sechead"><h2>Questions</h2></div>
  <details><summary>Is it free?</summary><p>Yes. Free to run, no account to check. An account saves history.</p></details>
  <details><summary>What do the verdicts mean?</summary><p>Go: no red flag found. Watch: confirm warnings first. Kill: hard red flag, e.g. an entry fee.</p></details>
  <details><summary>Is my brief stored?</summary><p>Guest history is kept in memory for your browser only and is not shared with other guests. Saved audits stay in your workspace. The web check is deterministic code; the OpenMinion agents (CLI) only narrate tool output and never see the raw brief.</p></details>
  <details><summary>Does Go guarantee payment?</summary><p>No. It means no red flag in this text. Confirm on the official page.</p></details>
 </div>
 <footer>BriefGate · Cortensor Hackathon #5 · OpenMinion SDK. Confirm terms on the official page.</footer>
</main>
</div>

<div class="modal" id="authModal"><div class="sheet">
<h2 id="authTitle">Create free account</h2><p class="sub">Save history. Export reports.</p>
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
const LABEL={pass:"Pass",warn:"Warn",fail:"Fail"};const VWORD={GO:"Go",WATCH:"Watch",KILL:"Kill"};
let me=null,lastPayload=null,authMode="signup";
function el(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e;}
async function api(path,opts){const r=await fetch(path,opts);const d=await r.json().catch(()=>({}));
 if(!r.ok)throw new Error(d.error||("Request failed ("+r.status+")"));return d;}

const SAMPLES=[["sample","Complete sample brief","GO","Complete example: 11 pass, 0 warn, 0 fail — every check named with evidence."],
["cortensor","Cortensor Hackathon #5 (real brief)","GO","Real listing facts: staking lock and unnamed judging criteria warn honestly."],
["fee","Entry-fee brief","KILL","Charges builders to enter — hard red flag, killed on sight."],
["kyc","Upfront-KYC brief","WATCH","Identity checks for every participant before building — confirm first."],
["nocrypto","No crypto rail","WATCH","Prizes with no crypto payout rail named — watch."]];
SAMPLES.forEach(([k,label,verdict,desc])=>{
 const b=el("button","chip","Load: "+label);b.onclick=()=>loadSample(k,false);$("samples").appendChild(b);
 const card=el("button","ex");card.appendChild(el("h3",null,label));
 card.appendChild(el("span","pill "+verdict,"Expect "+({GO:"Go",WATCH:"Watch",KILL:"Kill"}[verdict])));
 card.appendChild(el("p",null,desc));card.onclick=()=>loadSample(k,true);$("exGrid").appendChild(card);});
async function loadSample(k,run){const d=await api("/api/sample?name="+k);
 $("brief").value=d.text;$("title").value=d.title;hideErr();
 if(run){$("check").scrollIntoView({behavior:"smooth"});$("run").click();}}
$("heroSample").onclick=()=>loadSample("sample",true);

function hideErr(){$("err").style.display="none";$("savedOk").style.display="none";}
function showErr(m){$("err").textContent=m;$("err").style.display="block";}

async function refreshMe(){try{const d=await api("/api/me");me=d.user;}catch(e){me=null;}
 $("who").textContent=me?("Hi, "+me.name):"";
 $("loginBtn").style.display=me?"none":"";$("signupBtn").style.display=me?"none":"";
 $("logoutBtn").style.display=me?"":"none";
 $("wsSub").textContent=me?("Saved audits for "+me.email+" — click a row to reopen the full detail.")
  :"Every scan you save, searchable and exportable.";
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
  const td=el("td");td.appendChild(el("span","pill "+h.verdict,VWORD[h.verdict]||h.verdict));tr.appendChild(td);
  tr.appendChild(el("td",null,h.summary.pass+" pass · "+h.summary.warn+" warn · "+h.summary.fail+" fail"));
  const td2=el("td");const del=el("button","ghost danger","Delete");
  del.onclick=async ev=>{ev.stopPropagation();await api("/api/audits/"+h.id,{method:"DELETE"});
   $("detail").innerHTML="";loadWorkspace();loadStats();};
  td2.appendChild(del);tr.appendChild(td2);
  tr.onclick=()=>showDetail(h.id);tb.appendChild(tr);});}
$("wsRefresh").onclick=loadWorkspace;$("wsVerdict").onchange=loadWorkspace;
let searchTimer;$("wsSearch").oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(loadWorkspace,300);};

async function showDetail(id){const d=await api("/api/audits/"+id);const box=$("detail");box.innerHTML="";
 box.appendChild(el("h3",null,"Saved audit — "+d.title));
 const p=el("p","sub",d.at+" · "+(VWORD[d.result.audit.verdict]||d.result.audit.verdict)+" — "+d.result.audit.why);box.appendChild(p);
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
  const td=el("td");td.appendChild(el("span","pill "+h.verdict,VWORD[h.verdict]||h.verdict));tr.appendChild(td);
  tb.appendChild(tr);});}
async function loadIssues(){const d=await api("/api/issues");const tb=$("issueBody");
 d.issues.forEach(i=>{const tr=el("tr");const ref=el("td");
  if(i.url){const a=el("a",null,i.ref);a.href=i.url;a.target="_blank";a.rel="noopener";ref.appendChild(a);}else ref.textContent=i.ref;
  tr.appendChild(ref);tr.appendChild(el("td",null,i.state));tr.appendChild(el("td",null,i.note));tb.appendChild(tr);});}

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
  (c.partition_complete?"yes":"NO")+" · "+c.check_summary.pass+" pass, "+c.check_summary.warn+" warn, "+c.check_summary.fail+" fail.";}

function renderResult(d,scroll){lastPayload=d;const a=d.audit;
 $("empty").style.display="none";const v=$("verdict");v.style.display="block";v.className="verdict v-"+a.verdict;
 $("vword").textContent=VWORD[a.verdict]||a.verdict;$("vwhy").textContent=a.why;
 const s=a.check_summary;
 $("vfrac").innerHTML=s.pass+'<small> / 11 checks pass</small>';
 $("mPass").style.width=(s.pass/11*100)+"%";
 $("mWarn").style.width=(s.warn/11*100)+"%";$("mFail").style.width=(s.fail/11*100)+"%";
 $("vscore").textContent=s.pass+" pass · "+s.warn+" warn · "+s.fail+" fail";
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
 }catch(e){showErr(e.message);}finally{btn.disabled=false;btn.textContent="Run the scan";}};

refreshMe();loadHistory();loadIssues();
fetch("/api/sample?name=sample").then(r=>r.json()).then(d=>{$("brief").value=d.text;$("title").value=d.title;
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
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'unsafe-inline'; "
                         "style-src 'unsafe-inline'; img-src 'self' data:; "
                         "frame-ancestors 'none'; base-uri 'none'")
        if self.headers.get("X-Forwarded-Proto") == "https":
            self.send_header("Strict-Transport-Security",
                             "max-age=31536000; includeSubDomains")
        for k, v in (extra or {}).items():
            for item in (v if isinstance(v, list) else [v]):
                self.send_header(k, item)
        self.end_headers()
        if getattr(self, "_head_only", False):
            return
        self.wfile.write(body)

    def _json(self, code: int, obj: dict, extra: dict | None = None):
        self._send(code, json.dumps(obj).encode(), "application/json", extra)

    def _cookie(self, name: str) -> str | None:
        raw = self.headers.get("Cookie") or ""
        cookie = SimpleCookie()
        try:
            cookie.load(raw)
        except Exception:
            return None
        morsel = cookie.get(name)
        return morsel.value if morsel else None

    def _token(self) -> str | None:
        return self._cookie("bg_session")

    def _guest(self) -> tuple[str, dict]:
        """Existing guest id, or a fresh one plus its Set-Cookie header."""
        gid = self._cookie("bg_guest")
        if gid and re.fullmatch(r"[A-Za-z0-9_-]{16,80}", gid):
            return gid, {}
        gid = secrets.token_urlsafe(24)
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
        return gid, {"Set-Cookie": f"bg_guest={gid}; Path=/; HttpOnly; "
                                    f"SameSite=Lax; Max-Age={SESSION_DAYS * 86400}{secure}"}

    def _user(self) -> dict | None:
        return STORE.user_for_token(self._token())

    def _session_cookie(self, token: str) -> dict:
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
        return {"Set-Cookie": f"bg_session={token}; Path=/; HttpOnly; SameSite=Lax; "
                              f"Max-Age={SESSION_DAYS * 86400}{secure}"}

    def _body_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("invalid Content-Length")
        if length < 0:
            raise ValueError("invalid Content-Length")
        if length > MAX_INPUT_BYTES + 262144:
            raise ValueError("request too large")
        data = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(data, dict):
            raise ValueError("JSON object required")
        return data

    def do_HEAD(self):
        self._head_only = True
        try:
            self.do_GET()
        finally:
            self._head_only = False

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
            gid, headers = self._guest()
            self._json(200, {"history": HISTORY.list(gid)}, headers)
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
        fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        ip = fwd if re.fullmatch(r"[0-9a-fA-F.:]{3,45}", fwd) else \
            (self.client_address[0] if self.client_address else "?")
        try:
            if path == "/api/audit":
                payload = self._body_json()
                gid, headers = self._guest()
                result = audit_payload(payload.get("brief", ""),
                                       payload.get("title", ""), self._user(),
                                       guest_id=gid)
                self._json(200, result, headers)
            elif path == "/api/report":
                payload = self._body_json()
                inner = payload.get("payload")
                title = payload.get("title", "Brief")
                if not isinstance(title, str):
                    raise ValueError("Title must be text.")
                self._json(200, {"markdown": report_markdown(title[:120], inner)})
            elif path in ("/api/auth/signup", "/api/auth/login"):
                if not _auth_allowed(ip):
                    self._json(429, {"error": "Too many attempts — wait a few minutes."})
                    return
                _auth_record(ip)
                payload = self._body_json()
                fields = {k: payload.get(k, "") for k in ("email", "name", "password")}
                if not all(isinstance(v, str) for v in fields.values()):
                    raise ValueError("Email, name and password must be text.")
                if len(fields["email"]) > 254 or len(fields["password"]) > 512:
                    raise ValueError("Email or password is too long.")
                if path.endswith("signup"):
                    user = STORE.create_user(fields["email"], fields["name"],
                                             fields["password"])
                else:
                    user = STORE.verify_user(fields["email"], fields["password"])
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
