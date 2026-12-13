# Upstream issue pack — OpenMinion (items 1/3/5 POSTED 13 Dec 2026; maintainer replied same day; follow-up data replies prepared, not yet posted)

Target repo: https://github.com/OpenMinion/openminion (official repo per
the PyPI project page). Duplicate check done 13 Dec 2026 against the
public tracker (web search + issue pages). Environment for all items:
openminion 0.1.26 (PyPI), Python 3.12.3, Linux. Found while building
BriefGate for Cortensor Hackathon #5.

Summary after duplicate check:

| # | Finding | Duplicate status 13 Dec 2026 | Action when ACC |
|---|---|---|---|
| 1 | Echo provider echoes prompt, exit 0, no demo marker, tools never called | **DUPLICATE** of openminion/openminion#808 (opened 2 Dec 2026, affected 0.1.23, contributor-in-progress) | Do NOT open a new issue. Post a short re-verification comment on #808: still reproduces on 0.1.26, 4-agent run, exit 0 |
| 2 | `doctor --json` mixes INFO logs into stdout | **NOT REPRODUCED** on re-test 13 Dec 2026 (see below) | Do NOT post. Withdrawn |
| 3 | Raw document in prompt breaks real-model turns (task-condition / closure) | Related to #804 (>12,000-char message returns canned restate reply) and #719 (invalid task_update), but the document-audit pattern itself is not documented | Post as docs/pattern request, referencing #804/#719, or comment on #804 — maintainer preference |
| 5 | Failed agent turns (closure unavailable / canned task-conditions reply) still exit 0 in a 4-agent run | Related to #804 (canned reply as completed run); multi-agent partial-failure shape not found in public search 13 Dec 2026 | Post referencing #804, or comment there — maintainer preference |
| 4 | Hackathon #5 docs: submission repo URL + deadline still TBD | No matching issue found in public search 13 Dec 2026; docs page still TBD when re-read same day | Post (docs issue; may belong to the Cortensor docs repo rather than openminion — confirm target before posting) |

---

## Item 1 — Echo provider (DUPLICATE of #808 — comment text ready)

Do not open a new issue. Ready-to-post comment for #808:

> Re-verified on openminion 0.1.26 (PyPI), Python 3.12.3, Linux,
> 13 Dec 2026, while building a Cortensor Hackathon #5 entry
> (BriefGate). A 4-agent run (3 specialists + coordinator, each with
> one `@tool(min_scope="READ_ONLY")` tool, echo provider) completed
> with exit 0; every agent replied `openminion: <prompt echoed back>`
> and no tool was called, with no in-band demo marker. Same behaviour
> as reported here on 0.1.23. A `warnings` entry such as
> `provider_echo_no_tool_calls` in the run result (as suggested
> above) would have saved us a debugging cycle.

## Item 2 — `doctor --json` (WITHDRAWN, not reproduced)

Earlier note claimed INFO bootstrap logs polluted stdout. Re-test
13 Dec 2026 on 0.1.26: `openminion doctor --json` writes exactly one
JSON document to stdout (`json.load(sys.stdout)` succeeds; summary
counts ok/warn/fail), INFO bootstrap logs go to stderr, exit code 1
because two supervision checks fail in this workspace. The earlier
claim does not reproduce in this configuration, so this issue must
not be posted. If it recurs, capture the exact invocation and config
first.

## Item 3 — Document the tool-only prompt pattern (POSTED 13 Dec 2026; maintainer replied, follow-up prepared)

Title: `[0.1.26] Embedding a document in the prompt fails task-condition/closure checks on real models — document tool-only prompt pattern`

Body:

> Environment: openminion 0.1.26 (PyPI), Python 3.12.3, Linux. Found
> while building BriefGate for Cortensor Hackathon #5.
>
> Steps:
> 1. Agent with a READ_ONLY tool; embed the document being audited in
>    the prompt, delimited as untrusted data.
> 2. Run against a real model (Groq `openai/gpt-oss-120b`, then
>    `openai/gpt-oss-20b`).
>
> Expected: the model calls the tool and narrates, or a documented
> pattern for document-audit agents.
>
> Actual: gpt-oss-120b replied "could not safely update the task
> conditions"; gpt-oss-20b stopped with "closure judgment
> unavailable". Removing the document from the prompt (model sees
> tool output only; tools close over the document and take no text
> argument) made the same workflow narrate correctly (Groq
> `qwen/qwen3.8-27b`, recorded run 13 Dec 2026).
>
> Related: #804 (message over 12,000 characters returns the canned
> restate reply as a completed run) and #719. Our case is the
> document-audit shape of the same failure family.
>
> Suggestion: document this tool-only prompt pattern in the SDK
> examples — tools close over the document, take no text argument,
> the raw document never enters the prompt, and evidence snippets in
> tool output are labelled untrusted quoted data. It is also the
> safer pattern against prompt injection from the document itself.

Correction after maintainer reply (13 Dec 2026): the comparison above
changed model and prompt shape together, so it does not prove document
placement caused the failures; the tool-only pattern is not a universal
workaround and evidence snippets in tool output remain untrusted quoted
data. Follow-up reply prepared with the recorded facts.

## Item 4 — Hackathon #5 docs TBD (ready to post, confirm target repo)

Title: `[docs] Hackathon #5 page: submission repository URL "will be added before kickoff" and deadline TBD, while DoraHacks listing has concrete dates`

Body:

> The official Hackathon #5 docs page
> (docs-v2.cortensor.network/ecosystem/hackathon-5/, last updated
> 2026-10-07) still listed the dedicated PR repository URL as "will
> be added before kickoff" and the submission deadline as TBD when
> re-read on 13 Dec 2026, while the DoraHacks listing carried
> concrete dates. Builders need one source of truth for the deadline
> (with timezone) and the submission repository URL, published on
> the docs page itself.

Note before posting: this is a Cortensor docs page, not necessarily
the openminion repo. Confirm which tracker owns it; posting it to
the wrong repo wastes the report.

## Item 5 — Partial multi-agent failure exits 0 (POSTED 13 Dec 2026 as openminion#1130 per maintainer reply; follow-up prepared)

Title: `[0.1.26] Multi-agent run with two failed turns (closure judgment unavailable + canned task-conditions reply) still exits 0`

Body:

> Environment: openminion 0.1.26 (PyPI), Python 3.12.3, Linux,
> provider Groq `qwen/qwen3.8-27b`. Found while building BriefGate
> for Cortensor Hackathon #5; transcript recorded 13 Dec 2026.
>
> A 4-agent run (3 specialists + coordinator, one READ_ONLY tool
> each) produced: prize_agent and risk_agent narrated correctly;
> submission_agent replied "[act] closure judgment unavailable; turn
> marked unverified and stopped"; coordinator replied "I could not
> safely update the task conditions. Please restate the current task
> and its required conditions." The process exit code was 0.
>
> Expected: a run result / exit status that distinguishes failed or
> unverified turns from success, so callers and CI do not have to
> string-match reply text. Related to #804 (canned restate reply
> returned as a completed run).
