# Building Blocks Tested (OpenMinion 0.1.26, Python 3.12.3, re-verified 13 Dec 2026)

| Block | What we did | Result |
|---|---|---|
| Install | `pip install openminion` in a venv | Worked, 0.1.26 |
| CLI | `openminion --help`, `config init --provider echo`, `setup --list-providers --json`, `doctor --json` | Worked; provider list includes cortensor-portal (`CORTENSOR_API_KEY`), groq, openrouter, ollama (no credential) |
| Python SDK | `from openminion import Agent, tool`; two `@tool(min_scope="READ_ONLY", idempotent=True)` tools; `Agent(instructions, tools, session_id, config_path)` context manager; `agent.run(...)` -> `result.text` | Worked with echo provider and with a real model (Groq qwen/qwen3.8-27b, 13 Dec 2026) |
| Permissions | `min_scope="READ_ONLY"` on both tools | No confirmation prompt; tools are pure functions over the supplied brief |
| Sessions/config | Project-scoped `.openminion/agents.json` + state DB from config init | Created; must stay out of git (`.gitignore`) — it can hold provider settings |
| Diagnostics | `openminion doctor --json` | Re-tested 13 Dec 2026: stdout is exactly one JSON document (`json.load(sys.stdout)` succeeds), INFO bootstrap logs go to stderr, exit 1 from two failing supervision checks in this workspace. An earlier note claiming stdout pollution did not reproduce and was withdrawn |

## Rough edges found (reproducible)

1. **Echo provider passes vacuously.** Steps: `config init --provider echo`,
   then run an agent whose instructions say "call the audit tool".
   Expected: a clear demo marker. Actual (13 Dec 2026): reply is
   `openminion: <the whole prompt echoed back>`, no tool call, exit 0.
   A first-time builder can mistake this for a broken tool, and a CI smoke
   test on echo proves nothing about tool use. Suggestion: prefix echo
   replies in-band, e.g. `[demo: echo provider, tools not called]`.
2. **`doctor --json` stdout pollution — WITHDRAWN.** An earlier note
   claimed INFO logs mixed into stdout; re-test 13 Dec 2026 on 0.1.26
   shows clean JSON on stdout and logs on stderr. Not posted upstream.
3. **Submission repository URL missing from the brief page.** The official
   Hackathon #5 docs page still said the dedicated PR repository URL "will
   be added before kickoff" and listed the deadline as TBD when re-read
   13 Dec 2026, while the DoraHacks listing carried concrete dates.
   Suggestion: publish both on the docs page itself.

4. **Raw brief in the prompt breaks real-model turns.** With the brief
   embedded (delimited as untrusted data), gpt-oss-120b replied "could
   not safely update the task conditions" and gpt-oss-20b stopped with
   "closure judgment unavailable". Removing the brief from the prompt
   (model sees tool output only) then narrated correctly on
   qwen/qwen3.8-27b. Model and prompt shape changed together, so this
   does not prove document placement caused the failures, and the
   tool-only pattern is not a universal workaround: evidence snippets
   in tool output remain untrusted quoted data. Suggestion: document
   the pattern with those bounds.

## NOT tested (no claims made)

Cortensor Portal/Gemma4 (no access granted yet), memory, delegation,
scheduling, MCP. Multi-agent: deterministic partition + echo plumbing
tested; real-model multi-agent narration clean 4/4 turns (see below).

## Real run update (13 Dec 2026)
Agent execution + tools + sessions exercised against a real model
(Groq qwen/qwen3.8-27b). See REAL-RUN-20261213.txt.

## Multi-agent update (13 Dec 2026)
Eleven deterministic checks partitioned across three specialist agents
(prize_agent: prize_rail/prize_amounts/payout_terms; risk_agent:
entry_fee/kyc_timing/eligibility; submission_agent: deadline/
required_stack/submission_items/submission_channel/judging_criteria)
plus a coordinator agent that merges slices and verifies 11/11 coverage.
Partition is disjoint and complete, regression-tested (38 tests total at that pass; 63 now).
A 4-agent run with the echo provider completed (exit 0, four sections) —
plumbing only: echo does not call tools. A real-model 4-agent run on
13 Dec 2026 (Groq qwen/qwen3.8-27b, after an ITPM rate-limit stop and
a wait) is PARTIAL: prize_agent and risk_agent narrated correctly,
submission_agent hit "closure judgment unavailable", coordinator hit
the canned task-conditions reply, exit code still 0
(MULTI-REAL-20261213.txt). Clean 4-agent narration remains a stated
limitation in the README. Upstream issue draft covering
the rough edges above: UPSTREAM-ISSUE-DRAFT.md; the posted items (#808 comment, #1129, #1130) were posted 13 Dec 2026 and the maintainer replied the same day (see below).

## Evidence-quality fix (13 Dec 2026, second pass)
`submission_channel` previously passed on a bare platform name in a
markdown heading (evidence pointed at the title line). Channel evidence
now requires a submit/via sentence and headings are never evidence.
Regression-tested: 38 tests total at that pass, all passing (63 now).

## Depth pass 2 (13 Dec 2026, adversarial probe round)
Six defects found by probing briefs the first pass had not tried, all
fixed and regression-tested (38 tests total at that pass; 63 now): "all participants must
complete KYC before the hackathon" verdicts WATCH (was GO); a past
deadline verdicts WATCH and warns (was GO with a warning only);
deadline without a year warns; "judges will be announced later" no
longer passes judging_criteria; an optional SDK no longer passes
required_stack; strong eligibility restrictions ("open only to US
residents") verdict WATCH while routine exclusions only warn.
Upstream duplicate check 13 Dec 2026: the echo-provider finding is a
duplicate of openminion/openminion#808 (re-verification comment ready,
posted as a comment 13 Dec 2026); the doctor --json finding was withdrawn (above).
Cortensor Portal: `setup --list-providers` shows cortensor-portal
requires `CORTENSOR_API_KEY` (recommended model oss-20b); no Portal
credential is available in this workspace, so Portal remains untested
without a new credential — stated, not claimed.

## Maintainer-feedback fix (13 Dec 2026, third pass)
Exit code is this application's decision: every turn now keeps its
structured result (`session_id`/`run_id`/`run_state`/`metadata`/`stats`/
`raw`), classification reads structured fields only (no reply-string
matching, no status = unverified), and any failed/waiting/unverified
turn exits 4. The tool-only injection claim was softened as above.
63 tests total, all passing (46 audit + 17 web). A clean 4-agent real-model narration and
the structured-status mapping on a live post-fix run remain unproven;
no new paid model run was made for this fix.

## Pacing attempt (13 Dec 2026, afternoon WIB)
`--pacing-seconds` added to `run_multi_agent` (sleep between specialist
turns; 63/63 tests pass). Paced run: Groq `openai/gpt-oss-20b`,
`examples/full-brief.md --multi-agent --pacing-seconds 70`. Deterministic
layer: GO, 11 pass / 0 warn / 0 fail. Multi-agent layer: Groq TPM rate
limit mid-run, exit 3, stopped without blind retry. Clean 4-agent
narration remained unproven at that point; single-agent 11-check
real run is clean (REAL-RUN-11CHECKS-20261213.txt).

## Clean multi-agent run (13 Dec 2026, 14:56-15:05 WIB)
Root cause of the TPM bursts: fixed session ids reused across runs
accumulated ~11 MB of session context. Fixes: fresh session id per
invocation (`_fresh_session`), narration caps (90/120 words), trimmed
coordinator tool output. Run: Groq `openai/gpt-oss-120b`,
`examples/full-brief.md --multi-agent --pacing-seconds 75`.
Result: GO, 11 pass / 0 warn / 0 fail; prize_agent, risk_agent,
submission_agent and coordinator all structured `done`
(status='completed', distinct session/run ids), exit 0.
Transcript appended to MULTI-REAL-20261213.txt. 63/63 tests pass.
