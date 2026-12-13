#!/usr/bin/env python3
"""Smoke-check a hosted BriefGate instance. Usage: smoke_hosted.py <base-url>"""
import json
import sys
import urllib.request

base = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
checks = []


def get(path, cookie=""):
    req = urllib.request.Request(base + path,
                                 headers={"Cookie": cookie} if cookie else {})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status, r.read().decode()


status, body = get("/healthz")
checks.append(("healthz ok", status == 200 and json.loads(body)["status"] == "ok"))
status, body = get("/")
checks.append(("homepage UI", status == 200 and "Run the 11 checks" in body))
status, body = get("/api/sample?name=sample")
sample = json.loads(body)["text"]
checks.append(("sample brief", status == 200 and "COR" in sample))
req = urllib.request.Request(
    base + "/api/audit",
    data=json.dumps({"brief": sample, "title": "smoke"}).encode(),
    headers={"Content-Type": "application/json"})
with urllib.request.urlopen(req, timeout=20) as r:
    guest_cookie = r.headers.get("Set-Cookie", "").split(";")[0]
    data = json.loads(r.read())
checks.append(("audit GO", data["audit"]["verdict"] == "GO"))
checks.append(("11 checks", len(data["audit"]["checks"]) == 11))
checks.append(("multi-agent 11/11",
               data["multi_agent"]["coordinator"]["checks_covered"] == 11))
status, body = get("/api/history", guest_cookie)
checks.append(("history recorded", len(json.loads(body)["history"]) >= 1))
# Real account flow: signup -> saved audit -> workspace list
import time as _time
email = f"smoke-{int(_time.time())}@example.com"
req = urllib.request.Request(
    base + "/api/auth/signup",
    data=json.dumps({"name": "Smoke", "email": email,
                     "password": "smoke-password-1"}).encode(),
    headers={"Content-Type": "application/json"})
with urllib.request.urlopen(req, timeout=20) as r:
    cookie = r.headers.get("Set-Cookie", "").split(";")[0]
    checks.append(("signup session", r.status == 200 and "bg_session=" in cookie))
req = urllib.request.Request(
    base + "/api/audit",
    data=json.dumps({"brief": sample, "title": "smoke saved"}).encode(),
    headers={"Content-Type": "application/json", "Cookie": cookie})
with urllib.request.urlopen(req, timeout=20) as r:
    saved = json.loads(r.read()).get("saved")
checks.append(("audit saved to workspace", bool(saved)))
req = urllib.request.Request(base + "/api/audits", headers={"Cookie": cookie})
with urllib.request.urlopen(req, timeout=20) as r:
    audits = json.loads(r.read())["audits"]
checks.append(("workspace lists saved audit",
               any(a["title"] == "smoke saved" for a in audits)))

failed = [name for name, ok in checks if not ok]
for name, ok in checks:
    print(("PASS " if ok else "FAIL ") + name)
print(f"{len(checks) - len(failed)}/{len(checks)} smoke checks passed for {base}")
sys.exit(1 if failed else 0)
