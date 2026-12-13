# Hosted deployment — BriefGate web service

The web UI (`webapp.py`) is stdlib-only Python: no API key, SQLite for accounts/history,
no secret in the image. It binds `0.0.0.0:$PORT` (default 8000), so any
Docker host works (Railway trial, Render, Fly, a VPS).

```bash
docker build -t briefgate . && docker run -p 8000:8000 briefgate
python3 smoke_hosted.py http://127.0.0.1:8000   # 10/10 expected
```

Live instance: https://briefgate-cortensor-production.up.railway.app/
(redeploy from the GitHub repo after each push, then re-run the smoke check).

Railway (same pattern as the OrbitPay hosted demo): New Project →
Deploy from GitHub repo `dululac-pixel/briefgate-cortensor` → Railway
detects the `Dockerfile` → Generate Domain. No environment variables are
required; Railway injects `PORT`. Then verify:

```bash
python3 smoke_hosted.py https://<generated-domain>
```

Honest limits: on a free/trial tier the instance may sleep when idle
(first hit wakes it) or expire with the trial. Accounts and saved audits
live in SQLite (`BRIEFGATE_DB`, default `/tmp/briefgate.db` in the
container); without a mounted volume they reset on redeploy/restart.
Guest recent-history is in memory per instance. The upstream-issue panel is a
dated record (13 Dec 2026), not a live GitHub feed — the service holds
no GitHub credential. A GAS verdict means "no red flag found in this
text", not a guarantee.
