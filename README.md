# BriefGate — hackathon brief auditor (Cortensor Hackathon #5)

Paste a hackathon brief, get a builder's verdict — **Go / Watch / Kill** — before you spend weeks building. Deterministic tools
run **eleven checks** — prize rail, prize amounts, payout terms (lock /
vesting / discretionary), entry fee, KYC timing (up front vs only at
payout), eligibility restrictions, deadline (timezone required to pass),
required stack, submission items, submission channel and judging
criteria — each with an evidence snippet copied from the brief and a fix
when it warns or fails. The OpenMinion 0.1 Python SDK is the agent
runtime: three specialist agents (prize / risk / submission) each own a
disjoint slice of the eleven checks, a coordinator agent merges their
slices, and every agent narrates only read-only `@tool` output without
inventing facts.

## Why this design

The model never supplies facts. Code collects them; the model only explains
them. The tools take no text argument — they close over the exact brief the
user supplied — so the model cannot substitute different text to audit.
The raw brief is not put in the prompt at all: the model only ever sees
tool output, which includes short evidence snippets quoted from the
brief. That reduces the injection surface but does not remove it:
snippets in tool output remain untrusted quoted data, bounded in length,
labelled untrusted in the agent instructions, and tool permission is
explicit `READ_ONLY`. The deterministic verdict, not the narration, is
the source of truth. Every check returns
`status / evidence / fix`, and `--out-dir` writes `facts.json` + `report.md`
so a reviewer can verify the verdict against what the tools actually saw.

## OpenMinion SDK workflow

```
brief file -> audit_brief()  (deterministic, 11 checks, offline-tested)
                    |  verdict + checks + evidence
        +-----------+-----------+
        v           v           v
   prize_agent  risk_agent  submission_agent   (specialists, disjoint slices)
        +-----------+-----------+
                    v
             coordinator agent  (merges slices, verifies 11/11 covered)
                    |
                    v
        plain-language narration of tool output only
```

Building blocks exercised: agent execution, tools, permissions
(`READ_ONLY` scope), sessions, provider configuration, multi-agent
specialist/coordinator split (deterministic partition regression-tested;
4-agent echo plumbing run recorded — see limitations). See
[BUILDING-BLOCKS-TESTED.md](BUILDING-BLOCKS-TESTED.md) and
[WHAT-WE-LEARNED.md](WHAT-WE-LEARNED.md).

## Web service (usable product UI)

`webapp.py` is a stdlib-only web service around the same deterministic
logic, with a dashboard UI (sidebar navigation, big-number summary cards,
the eleven checks as a table with evidence per row, fix where needed): paste a brief
in the browser, get the Go / Watch / Kill verdict, the 3-specialist +
coordinator split, an on-instance audit history, and the recorded
upstream-issue status. Hosted live at
https://briefgate-cortensor-production.up.railway.app/ (Railway).

```bash
python3 webapp.py                 # http://127.0.0.1:8000  (PORT env to change)
python3 smoke_hosted.py http://127.0.0.1:8000
docker build -t briefgate . && docker run -p 8000:8000 briefgate
```

It is a real service, not a demo form: landing page, free accounts
(PBKDF2-hashed passwords, hashed session tokens, HttpOnly cookie),
per-user saved audit history in SQLite with search/filter, full detail
view, Markdown/JSON export, and six example briefs that run live.
Guests can audit without an account; guest history is in-memory and isolated per browser cookie, never shared across guests. Logged-in audits are saved.

Endpoints: `GET /` (UI), `GET /healthz`, `POST /api/audit`
`{"brief": "...", "title": "..."}`, `GET /api/sample?name=sample|cortensor|full|fee|kyc|nocrypto`,
`POST /api/auth/signup|login|logout`, `GET /api/me`, `GET /api/audits`
(search/filter), `GET|DELETE /api/audits/<id>`, `POST /api/report`,
`GET /api/stats`, `GET /api/history`, `GET /api/issues`.
Saved audits live in SQLite (`BRIEFGATE_DB` env, default `./briefgate.db`
or `/tmp/briefgate.db` when the app dir is read-only); on a trial host
without a volume that file is ephemeral across redeploys.
See [DEPLOY-HOSTED.md](DEPLOY-HOSTED.md) for hosted deployment.

## Run

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python briefgate.py sample-brief.md            # deterministic audit -> GO
.venv/bin/python briefgate.py examples/fee-brief.md      # expect KILL
.venv/bin/python briefgate.py examples/kyc-upfront-brief.md  # expect WATCH
.venv/bin/python briefgate.py sample-brief.md --json
.venv/bin/python briefgate.py sample-brief.md --out-dir out/
.venv/bin/python briefgate.py sample-brief.md --specialists  # 3-specialist split, offline
.venv/bin/python -m unittest -v                          # 63 tests (46 audit + 17 web)
```

### Agent layer (real model)

```bash
.venv/bin/openminion setup --list-providers              # no network
.venv/bin/openminion setup --provider cortensor-portal   # or groq / openrouter / ollama
.venv/bin/python briefgate.py sample-brief.md --agent
.venv/bin/python briefgate.py sample-brief.md --multi-agent --pacing-seconds 70  # 3 specialists + coordinator, paced for free-tier limits
```

Credentials come from the provider's environment variable (e.g.
`CORTENSOR_API_KEY`, `GROQ_API_KEY`); never commit `.openminion/` or keys —
both are in `.gitignore`. A real model-backed run was recorded 13 Dec 2026
(Groq, `qwen/qwen3.8-27b`) on an earlier Cortensor-facts sample — not today's complete `sample-brief.md`: see `REAL-RUN-20261213.txt` and `MULTI-REAL-20261213.txt` (early partial run, then a clean 4-turn run).
The demo video and cover are submitted with the DoraHacks entry
(binary assets are not in this text snapshot); `make_demo_video.py`
re-renders the video from live tool output. Cortensor Portal was not tested: `setup --list-providers` shows it requires `CORTENSOR_API_KEY` (recommended model `oss-20b`) and no Portal credential is available in this workspace. For a credential-free
plumbing check,
`.venv/bin/openminion config init --provider echo` works, but echo mode is
labelled demo by OpenMinion itself: it echoes the prompt and does **not**
call tools, so it proves config/session plumbing only, not model quality.

## Sample output (verified 13 Dec 2026, openminion 0.1.26, Python 3.12.3)

```
VERDICT: GO — crypto prize named, no entry fee found; KYC only at payout/distribution
Prize rails: COR
Amounts: $1,150
Deadline: Submission deadline: December 18, 2026 (Pacific Time)
Entry fee patterns: none (negated: ['entry fee']; free stated: True)
KYC at payout: True | KYC upfront: False
Submission items: public repository, README, demo video, pull request
Checks (11): 11 pass, 0 warn, 0 fail
  [pass] prize_rail: Prizes paid in $COR equivalent, total pool $1,150, 100% liquid upfront.
  [pass] prize_amounts: Prizes paid in $COR equivalent, total pool $1,150, 100% liquid upfront.
  [pass] payout_terms: Prizes paid in $COR equivalent, total pool $1,150, 100% liquid upfront.
  [pass] entry_fee: No entry fee.
  [pass] kyc_timing: Identity checks only for prize distribution.
  [pass] eligibility: Open to all builders.
  [pass] deadline: Submission deadline: December 18, 2026 (Pacific Time)
  [pass] required_stack: Build with the OpenMinion Python SDK.
  [pass] submission_items: public repository, README, demo video, pull request
  [pass] submission_channel: Submit a PR linking a public source repository, README and demo video.
  [pass] judging_criteria: Judging criteria: innovation, technical quality and market fit.
```

## Limitations (honest)

- `examples/cortensor-brief.md` carries the real DoraHacks listing facts
  (deadline 18 Dec 2026 Pacific Time, 50% staking lock — it warns honestly
  on payout terms, eligibility and judging criteria: 8 pass, 3 warn);
  `sample-brief.md` is a complete example brief (11 pass, 0 warn, 0 fail).
  The official docs page still listed the
  deadline and submission-repository URL as TBD when re-read
  13 Dec 2026. Confirm both on the live listing before submitting —
  BriefGate itself now verdicts an explicit TBD deadline WATCH.

- Rule-based extraction: unusual phrasing can be missed. A `GO` verdict
  means "no red flag found in this text", not a guarantee — always confirm
  deadline, payout rail and KYC timing on the official page.
- Negation must modify the fee itself ("no entry fee", "fee waived");
  "entry fee is not refundable" still counts as a fee. A token name
  counts as a prize rail only in a prize/payment sentence. An explicit
  TBD or already-past deadline verdicts WATCH, not GO, as does a
  strong eligibility restriction ("open only to US residents");
  routine exclusions (18+, sponsor employees) only warn. "Judges will
  be announced later" is not judging criteria, and an optional SDK is
  not a required stack.
- Multi-agent narration history (now clean):
  on 13 Dec 2026 (Groq `qwen/qwen3.8-27b`) prize_agent and risk_agent
  narrated their slices correctly from tool output, but
  submission_agent returned "closure judgment unavailable" and the
  coordinator returned the canned task-conditions reply — with process
  exit code 0. See `MULTI-REAL-20261213.txt`. That exit code was this
  application's own decision (maintainer feedback, 13 Dec 2026): the old
  code kept only `Agent.run(...).text`. BriefGate now keeps the structured
  per-turn result (`session_id`/`run_id`/`run_state`/`metadata`/`stats`/`raw`), classifies each
  turn from those fields only (never by matching reply text), prints the
  per-turn outcomes, and exits non-zero (4) when any turn is failed,
  waiting, or unverified. The deterministic
  specialist split is fully tested offline. A paced attempt on
  13 Dec 2026 (Groq `openai/gpt-oss-20b`, `--pacing-seconds 70`) still
  hit the Groq TPM rate limit mid-run and exited 3; it was stopped,
  not retried blindly. Root cause found later that day: fixed session
  ids reused across runs had accumulated ~11 MB of session context,
  so each turn burst per-minute limits. BriefGate now opens a fresh
  session id per invocation, caps narration length, and trims the
  coordinator tool output. Clean run 13 Dec 2026 14:56-15:05 WIB
  (Groq `openai/gpt-oss-120b`, `examples/full-brief.md`,
  `--pacing-seconds 75`): GO, 11 pass / 0 warn / 0 fail, all four
  turns structured `done`, exit 0 — see `MULTI-REAL-20261213.txt`.
  The single-agent 11-check real run is in
  `REAL-RUN-11CHECKS-20261213.txt` (GO, 11 pass, exit 0).
- `--out-dir` overwrites `facts.json`/`report.md` in that directory.
- Input is capped at 200 KB; the deterministic tool audits the full
  supplied text and the model only narrates its output.
- AI-assisted development was used, as allowed by the brief; the builder
  can explain and demonstrate the project.

## License

MIT — see [LICENSE](LICENSE). Dependency: `openminion==0.1.26` (Apache-2.0).
