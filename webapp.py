#!/usr/bin/env python3
"""BriefGate web service — a real, usable hackathon-brief checker.

Stdlib only. The deterministic logic is imported from briefgate.py
(audit_brief / specialist_audit); this module never invents a verdict.
Run:  python3 webapp.py            # PORT env, default 8000
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from briefgate import MAX_INPUT_BYTES, audit_brief, specialist_audit

ROOT = Path(__file__).resolve().parent
SAMPLES = {
    "cortensor": ("Cortensor Hackathon #5 (sample)", "sample-brief.md"),
    "full": ("Complete brief — expect GAS", "examples/full-brief.md"),
    "fee": ("Entry-fee brief — expect BUNUH", "examples/fee-brief.md"),
    "kyc": ("Upfront-KYC brief — expect PANTAU", "examples/kyc-upfront-brief.md"),
    "nocrypto": ("No crypto rail — expect PANTAU", "examples/no-crypto-brief.md"),
}

# Recorded upstream status (13 Dec 2026). Static on purpose: the web
# service has no GitHub credential and must not fabricate live status.
ISSUE_STATUS = [
    {"ref": "#1129", "state": "reply posted",
     "note": "Maintainer feedback applied: structured per-turn results are kept and partial multi-agent runs exit non-zero."},
    {"ref": "#1130", "state": "reply posted",
     "note": "Tool-only prompt behaviour clarified with the maintainer; deterministic verdict stays the source of truth."},
    {"ref": "multi-agent", "state": "partial (honest)",
     "note": "Real-model run: prize + risk specialists narrated correctly; submission agent and coordinator did not complete cleanly. The deterministic 3-specialist split below is fully tested offline."},
]


class History:
    """In-memory audit history for this instance (lost on restart)."""

    def __init__(self, cap: int = 50):
        self._items: deque = deque(maxlen=cap)
        self._lock = threading.Lock()
        self._seq = 0

    def add(self, title: str, result: dict) -> dict:
        with self._lock:
            self._seq += 1
            entry = {
                "id": self._seq,
                "at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
                "title": title[:120] or "Untitled brief",
                "verdict": result["verdict"],
                "summary": result["check_summary"],
            }
            self._items.appendleft(entry)
            return entry

    def list(self) -> list:
        with self._lock:
            return list(self._items)


HISTORY = History()


def audit_payload(brief: str, title: str = "") -> dict:
    """Run the real BriefGate logic; raise ValueError on bad input."""
    if not isinstance(brief, str) or not brief.strip():
        raise ValueError("Paste a hackathon brief first — the text is empty.")
    if len(brief.encode("utf-8")) > MAX_INPUT_BYTES:
        raise ValueError(f"Brief is larger than the {MAX_INPUT_BYTES // 1000} KB limit.")
    result = audit_brief(brief)
    multi = specialist_audit(brief)
    entry = HISTORY.add(title.strip() or _first_line(brief), result)
    return {"audit": result, "multi_agent": multi, "history_entry": entry}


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


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>BriefGate — check a hackathon brief before you build</title>
<style>
:root{--ink:#14213d;--mut:#5b6b82;--line:#dbe3ee;--bg:#f4f7fb;--card:#fff;
--gas:#0a7d4f;--gasbg:#e6f6ee;--warn:#9a6200;--warnbg:#fff3d6;--fail:#b42318;--failbg:#fdecea;--acc:#2456d6}
*{box-sizing:border-box}body{margin:0;font:16px/1.55 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:var(--ink);background:var(--bg)}
header{background:#0e1a33;color:#fff} .wrap{max-width:1120px;margin:0 auto;padding:0 20px}
nav{display:flex;align-items:center;gap:14px;padding:16px 0} .logo{font-weight:800;font-size:22px;letter-spacing:.2px}
.logo span{color:#7db4ff} nav a{color:#cfe0ff;text-decoration:none;font-size:14px} nav a:first-of-type{margin-left:auto}
.hero{padding:34px 0 40px}.hero h1{font-size:38px;line-height:1.15;margin:0 0 10px;max-width:760px}
.hero p{color:#cfe0ff;max-width:720px;margin:0}.badges{margin-top:16px;display:flex;gap:8px;flex-wrap:wrap}
.badge{border:1px solid #35507e;border-radius:999px;padding:4px 12px;font-size:13px;color:#dbe9ff}
main{padding:26px 0 60px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:20px}
@media(max-width:860px){.grid{grid-template-columns:1fr}.hero h1{font-size:30px}}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px;box-shadow:0 1px 3px rgba(20,33,61,.06)}
.card h2{margin:0 0 6px;font-size:19px}.sub{color:var(--mut);font-size:14px;margin:0 0 14px}
label{font-size:13px;font-weight:600;color:var(--mut);display:block;margin:12px 0 5px}
input,textarea{width:100%;border:1px solid var(--line);border-radius:10px;padding:11px 12px;font:inherit;background:#fbfcfe}
textarea{min-height:230px;resize:vertical;font-size:14px}
.samples{display:flex;gap:7px;flex-wrap:wrap;margin-top:10px}
.samples button,.ghost{border:1px solid var(--line);background:#fff;border-radius:999px;padding:6px 12px;cursor:pointer;font-size:13px;color:var(--ink)}
.samples button:hover,.ghost:hover{border-color:var(--acc);color:var(--acc)}
.cta{margin-top:16px;width:100%;background:var(--acc);color:#fff;border:0;border-radius:11px;padding:14px;font-size:16px;font-weight:700;cursor:pointer}
.cta:disabled{opacity:.55;cursor:wait}.err{display:none;margin-top:12px;background:var(--failbg);color:var(--fail);border-radius:10px;padding:10px 12px;font-size:14px}
.verdict{border-radius:12px;padding:18px;text-align:left;display:none}
.verdict .v{font-size:40px;font-weight:850;line-height:1}.verdict .why{margin-top:6px;font-size:15px}
.v-GAS{background:var(--gasbg);color:var(--gas)} .v-PANTAU{background:var(--warnbg);color:var(--warn)} .v-BUNUH{background:var(--failbg);color:var(--fail)}
.facts{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:14px;font-size:14px}
.facts div{background:#f7f9fc;border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.facts b{display:block;font-size:12px;color:var(--mut);text-transform:uppercase;letter-spacing:.05em}
.empty{color:var(--mut);border:1.5px dashed var(--line);border-radius:12px;padding:34px 18px;text-align:center}
section{margin-top:22px}.checks{display:grid;grid-template-columns:repeat(auto-fill,minmax(315px,1fr));gap:12px}
.check{border:1px solid var(--line);border-left:5px solid var(--line);border-radius:11px;padding:13px 15px;background:#fff}
.check.pass{border-left-color:var(--gas)} .check.warn{border-left-color:#e0a400} .check.fail{border-left-color:var(--fail)}
.check .top{display:flex;justify-content:space-between;gap:8px;align-items:center}
.check .name{font-weight:700;font-size:15px}.pill{font-size:11px;font-weight:800;letter-spacing:.06em;border-radius:999px;padding:3px 9px}
.pill.pass{background:var(--gasbg);color:var(--gas)} .pill.warn{background:var(--warnbg);color:var(--warn)} .pill.fail{background:var(--failbg);color:var(--fail)}
.ev{color:var(--mut);font-size:13.5px;margin-top:7px;word-wrap:break-word}.fix{font-size:13.5px;margin-top:6px}
.agents{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}
.agent{border:1px solid var(--line);border-radius:11px;padding:14px;background:#fbfcfe}
.agent h3{margin:0 0 4px;font-size:15px}.agent ul{margin:8px 0 0;padding-left:17px;font-size:13.5px;color:var(--mut)}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:9px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--mut);font-size:12px;text-transform:uppercase;letter-spacing:.05em}
footer{color:var(--mut);font-size:13px;padding:26px 0 40px;border-top:1px solid var(--line)}
.score{font-size:15px;margin-top:10px;font-weight:600}
</style></head><body>
<header><div class="wrap">
<nav><div class="logo">Brief<span>Gate</span></div>
<a href="#check">Check a brief</a><a href="#agents">Multi-agent</a><a href="#history">History</a><a href="#status">Upstream status</a></nav>
<div class="hero"><h1>Check a hackathon brief before you spend weeks building.</h1>
<p>Paste the brief. BriefGate runs eleven deterministic checks — prize rail, amounts, payout terms, entry fee, KYC timing, eligibility, deadline, required stack, submission items, channel and judging criteria — and gives one verdict: <b>GAS</b> (go), <b>PANTAU</b> (watch) or <b>BUNUH</b> (kill), each check backed by evidence quoted from your text.</p>
<div class="badges"><span class="badge">11 checks</span><span class="badge">3 specialist agents + coordinator</span><span class="badge">No sign-up</span><span class="badge">Your text is audited, not stored beyond this instance's history list</span></div>
</div></div></header>

<main class="wrap">
<div class="grid" id="check">
 <div class="card"><h2>1 · Paste the brief</h2>
  <p class="sub">Copy the full hackathon listing text — prizes, deadline, rules, submission requirements.</p>
  <label for="title">Title (optional)</label>
  <input id="title" placeholder="e.g. Cortensor Hackathon #5">
  <label for="brief">Hackathon brief</label>
  <textarea id="brief" placeholder="Paste the brief here…"></textarea>
  <div class="samples" id="samples"></div>
  <button class="cta" id="run">Run the 11 checks</button>
  <div class="err" id="err"></div>
 </div>
 <div class="card"><h2>2 · Verdict</h2>
  <p class="sub">Deterministic code decides; the agents only explain tool output.</p>
  <div class="empty" id="empty">No audit yet.<br>Load a sample brief or paste your own, then run the checks.</div>
  <div class="verdict" id="verdict"><div class="v" id="vword"></div><div class="why" id="vwhy"></div>
   <div class="score" id="vscore"></div></div>
  <div class="facts" id="facts" style="display:none"></div>
  <div id="warnings" style="margin-top:12px;font-size:14px"></div>
 </div>
</div>

<section class="card" id="checksCard" style="display:none"><h2>The eleven checks</h2>
<p class="sub">GAS = pass · WARN = confirm before building · FAIL = red flag. Evidence is quoted from the brief you pasted.</p>
<div class="checks" id="checks"></div></section>

<section class="card" id="agents"><h2>Multi-agent split</h2>
<p class="sub">Three OpenMinion specialist agents each own a disjoint slice of the eleven checks; a coordinator merges them and verifies 11/11 coverage. Run an audit to fill this in.</p>
<div class="agents" id="agentGrid"></div>
<p class="sub" id="coord" style="margin-top:12px"></p></section>

<div class="grid" style="margin-top:22px">
 <section class="card" id="history" style="margin:0"><h2>History on this instance</h2>
  <p class="sub">Most recent audits run here (in memory; cleared when the instance restarts).</p>
  <table><thead><tr><th>When (UTC)</th><th>Brief</th><th>Verdict</th><th>Checks</th></tr></thead>
  <tbody id="histBody"><tr><td colspan="4" style="color:var(--mut)">Nothing audited yet.</td></tr></tbody></table></section>
 <section class="card" id="status" style="margin:0"><h2>Upstream status</h2>
  <p class="sub">Recorded 13 Dec 2026 — this service holds no GitHub credential, so this is a dated record, not a live feed.</p>
  <table><thead><tr><th>Ref</th><th>State</th><th>Note</th></tr></thead><tbody id="issueBody"></tbody></table>
  <p class="sub" style="margin-top:12px">Source: <a href="https://github.com/dululac-pixel/briefgate-cortensor">github.com/dululac-pixel/briefgate-cortensor</a></p></section>
</div>
</main>
<footer><div class="wrap">BriefGate is rule-based: a GAS verdict means “no red flag found in this text”, not a guarantee. Always confirm deadline, payout rail and KYC timing on the official page. Built for Cortensor Hackathon #5 with the OpenMinion 0.1 Python SDK.</div></footer>

<script>
const $=id=>document.getElementById(id);
const LABEL={pass:"GAS ✓",warn:"WARN",fail:"FAIL"};
const SAMPLES=[["cortensor","Cortensor sample"],["full","Complete brief"],["fee","Entry fee"],["kyc","Upfront KYC"],["nocrypto","No crypto rail"]];
SAMPLES.forEach(([k,label])=>{const b=document.createElement("button");b.textContent="Load: "+label;
 b.onclick=async()=>{const r=await fetch("/api/sample?name="+k);const d=await r.json();
  $("brief").value=d.text;$("title").value=d.title;hideErr();};$("samples").appendChild(b);});
function hideErr(){$("err").style.display="none";}
function showErr(m){$("err").textContent=m;$("err").style.display="block";}
function el(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e;}

async function loadHistory(){const r=await fetch("/api/history");const d=await r.json();const tb=$("histBody");tb.innerHTML="";
 if(!d.history.length){tb.innerHTML='<tr><td colspan="4" style="color:var(--mut)">Nothing audited yet.</td></tr>';return;}
 d.history.forEach(h=>{const tr=el("tr");[h.at,h.title,h.verdict,
  h.summary.pass+" GAS · "+h.summary.warn+" WARN · "+h.summary.fail+" FAIL"].forEach(t=>tr.appendChild(el("td",null,t)));tb.appendChild(tr);});}

async function loadIssues(){const r=await fetch("/api/issues");const d=await r.json();const tb=$("issueBody");
 d.issues.forEach(i=>{const tr=el("tr");[i.ref,i.state,i.note].forEach(t=>tr.appendChild(el("td",null,t)));tb.appendChild(tr);});}

function renderAgents(multi){const g=$("agentGrid");g.innerHTML="";
 const names={prize_agent:"Prize agent — rail, amounts, payout",risk_agent:"Risk agent — fee, KYC, eligibility",
  submission_agent:"Submission agent — deadline, stack, items, channel, judging"};
 Object.entries(multi.specialists).forEach(([name,s])=>{const card=el("div","agent");
  card.appendChild(el("h3",null,names[name]||name));
  const p=el("span","pill "+s.worst_status,LABEL[s.worst_status]);card.appendChild(p);
  const ul=el("ul");s.checks.forEach(c=>ul.appendChild(el("li",null,c.check.replaceAll("_"," ")+" — "+LABEL[c.status])));
  card.appendChild(ul);g.appendChild(card);});
 const c=multi.coordinator;
 $("coord").textContent="Coordinator: "+c.checks_covered+"/11 checks covered · partition complete: "+
  (c.partition_complete?"yes":"NO")+" · "+c.check_summary.pass+" GAS, "+c.check_summary.warn+" WARN, "+c.check_summary.fail+" FAIL.";}

$("run").onclick=async()=>{hideErr();const btn=$("run");btn.disabled=true;btn.textContent="Checking…";
 try{const r=await fetch("/api/audit",{method:"POST",headers:{"Content-Type":"application/json"},
   body:JSON.stringify({brief:$("brief").value,title:$("title").value})});
  const d=await r.json();if(!r.ok)throw new Error(d.error||"Audit failed");
  const a=d.audit;
  $("empty").style.display="none";const v=$("verdict");v.style.display="block";v.className="verdict v-"+a.verdict;
  $("vword").textContent=a.verdict;$("vwhy").textContent=a.why;
  $("vscore").textContent=a.check_summary.pass+" GAS · "+a.check_summary.warn+" WARN · "+a.check_summary.fail+" FAIL  (11 checks)";
  const f=$("facts");f.style.display="grid";f.innerHTML="";
  [["Prize rails",a.prize_rails_named.join(", ")||"none named"],["Amounts",a.amounts_named.join(", ")||"none named"],
   ["Deadline",a.deadline_lines[0]||"not found"],["Submission items",a.submission_items_named.join(", ")||"none named"]]
   .forEach(([k,val])=>{const div=el("div");div.appendChild(el("b",null,k));div.appendChild(el("span",null,val));f.appendChild(div);});
  const w=$("warnings");w.innerHTML="";a.warnings.forEach(x=>w.appendChild(el("div",null,"⚠ "+x)));
  const grid=$("checks");grid.innerHTML="";
  a.checks.forEach(c=>{const card=el("div","check "+c.status);const top=el("div","top");
   top.appendChild(el("span","name",c.check.replaceAll("_"," ")));
   top.appendChild(el("span","pill "+c.status,LABEL[c.status]));card.appendChild(top);
   card.appendChild(el("div","ev",c.evidence||"No evidence in brief."));
   if(c.fix)card.appendChild(el("div","fix","Fix: "+c.fix));grid.appendChild(card);});
  $("checksCard").style.display="block";renderAgents(d.multi_agent);loadHistory();
  if(new URLSearchParams(location.search).get("demo")!=="1")
   $("checksCard").scrollIntoView({behavior:"smooth",block:"start"});
 }catch(e){showErr(e.message);}finally{btn.disabled=false;btn.textContent="Run the 11 checks";}};

loadHistory();loadIssues();
fetch("/api/sample?name=cortensor").then(r=>r.json()).then(d=>{$("brief").value=d.text;$("title").value=d.title;
 if(new URLSearchParams(location.search).get("demo")==="1")$("run").click();});
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "BriefGate/1.0"

    def log_message(self, *args):  # keep hosted logs quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/":
            self._send(200, PAGE.encode(), "text/html; charset=utf-8")
        elif url.path == "/healthz":
            self._json(200, {"status": "ok", "service": "briefgate", "checks": 11})
        elif url.path == "/api/history":
            self._json(200, {"history": HISTORY.list()})
        elif url.path == "/api/issues":
            self._json(200, {"issues": ISSUE_STATUS, "recorded": "2026-12-13"})
        elif url.path == "/api/sample":
            key = parse_qs(url.query).get("name", [""])[0]
            try:
                self._json(200, {"title": SAMPLES[key][0], "text": sample_text(key)})
            except KeyError:
                self._json(404, {"error": "unknown sample"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if urlparse(self.path).path != "/api/audit":
            self._json(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_INPUT_BYTES + 65536:
            self._json(413, {"error": "request too large"})
            return
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
            result = audit_payload(payload.get("brief", ""), payload.get("title", ""))
        except (ValueError, json.JSONDecodeError) as exc:
            self._json(400, {"error": str(exc)})
            return
        self._json(200, result)


def main():
    port = int(os.environ.get("PORT", "8000"))
    host = os.environ.get("HOST", "0.0.0.0")
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"BriefGate web service on http://{host}:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
