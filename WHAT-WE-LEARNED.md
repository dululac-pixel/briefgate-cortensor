# What We Learned

- **Deterministic tools + model narration is the right split for audit
  work.** Facts (deadline/fee/KYC) must never come from the model. Every
  check returns status + evidence snippet + fix, and `--out-dir` writes
  `facts.json` next to `report.md` so a reviewer can check the verdict
  against what the tools actually saw.
- **Bind tools to the data, not to model-supplied arguments.** Our first
  version exposed `audit(text)`; the model could pass altered text, and a
  prompt injection inside a brief could steer it. The tools now take no
  text argument and close over the user's exact brief; the raw brief is
  never put in the prompt; only short evidence snippets reach the
  model inside tool output, labelled untrusted quoted data in the
  agent instructions (a crafted evidence sentence is still the
  residual injection surface — the deterministic verdict, not the
  narration, is the source of truth).
- **Substring matching is a silent verdict-flipper.** `COR` matched
  "score/correct", `ETH` matched "together", `SOL` matched "solution" —
  a trophy-only brief scored GO. Word boundaries, sentence-scoped
  negation ("no entry fee", "fee waived") and "upfront KYC dominates
  payout KYC" are now regression-tested (63 tests).
- **The echo/demo path is useful for plumbing but proves nothing about
  tools.** It echoes the prompt with exit 0. The brief's "real
  model-backed run" requirement makes a provider/Portal credential the
  gating item for the demo — plan for it on day one.
- **Actionable feedback for OpenMinion/Cortensor:** (1) mark echo replies
  as demo in-band (already tracked upstream as openminion#808; our
  0.1.26 re-verification posted as a comment 13 Dec 2026); (2) document
  the tool-only prompt pattern for document-audit agents; (3) a one-command quickstart showing tool registration +
  `READ_ONLY` scope would shorten first-run debugging; (4) publish the
  Hackathon #5 submission repository URL and final deadline on the docs
  page itself — it still said "will be added before kickoff" / TBD when
  re-read on 13 Dec 2026.

## Real model run (13 Dec 2026)
- Provider Groq, model qwen/qwen3.8-27b, OpenMinion Agent with READ_ONLY
  tools: real narration produced, verdict GO with evidence quoted.
  Transcript: REAL-RUN-20261213.txt. Cortensor Portal not tested.
- Rough edges found: embedding the raw brief in the prompt made real
  models fail OpenMinion's task-condition / closure checks
  (gpt-oss-120b: "could not safely update the task conditions";
  gpt-oss-20b: closure judgment unavailable). The tool-only prompt
  then narrated correctly on qwen/qwen3.8-27b — model and prompt shape
  changed together, so that comparison does not prove document
  placement caused the failures. Groq free-tier TPM limits need
  request pacing.

## Depth pass (13 Dec 2026)
- Five checks were too shallow next to the strongest entries. Eleven
  checks now also cover prize amounts, payout lock/discretionary terms,
  eligibility restrictions, deadline timezone, required stack, submission
  channel and judging criteria — each warn/fail carries a concrete fix.
- Splitting checks across specialist agents only works if the partition
  is provably disjoint and complete; that invariant is a unit test, and
  the coordinator reports coverage instead of trusting the specialists.
- Echo-provider multi-agent runs pass vacuously for every agent at once:
  four echoed prompts, exit 0. Without an in-band demo marker this is
  actively misleading in CI (upstream issue draft, item 1).
- Re-running the narration layer after the depth pass hit Groq free-tier
  input-tokens-per-minute rate limits (4-agent runs are token-heavy) and
  one task-condition flake; the recorded single-agent real run stands,
  and the deterministic 11-check audit is unaffected (exit code and
  facts.json stay valid when the narration layer fails).
- Adversarial probing beats happy-path examples: six verdict defects
  (all-participants KYC, past deadline, year-less deadline, judges
  announced later, optional SDK, strong eligibility) were invisible
  to the sample briefs and only showed up under hostile inputs. Each
  is now a regression test. Checking upstream duplicates before
  posting also mattered: one finding was already #808 and one
  (doctor --json) did not reproduce on re-test and was withdrawn —
  posting either as new would have wasted maintainer time.
- Multi-agent real-model narration was partial at first, and the failure mode is
  the lesson: two specialists narrated correctly, one hit closure
  judgment unavailable, the coordinator returned the canned
  task-conditions reply, and the process still exited 0. A caller
  cannot distinguish that from success without reading the text —
  the same family as upstream #804. Our deterministic verdict never
  depended on the narration, which is exactly why that split matters.

- **Exit code is the application's decision (maintainer feedback).** The
  partial multi-agent run above exited 0 because `run_multi_agent` kept
  only `Agent.run(...).text` and `main` returned 0 when no exception
  escaped. Fixed: every turn keeps its structured result, classification
  reads structured status only (no reply-string matching, no status =
  unverified), and any failed/waiting/unverified turn exits 4. The
  tool-only prompt claim was also softened: it reduces the injection
  surface, it does not remove it — evidence snippets in tool output stay
  untrusted quoted data. Our embedded-vs-tool-only comparison changed
  model and prompt shape together, so it does not isolate the cause.

- **Reused session ids silently grow context.** Fixed session ids
  across runs accumulated ~11 MB of session state; every multi-agent
  turn then burst free-tier per-minute token limits even with 70 s
  pacing between turns, because the burst was inside one turn.
  Fresh session id per invocation + short narration caps + trimmed
  coordinator tool output produced a clean 4/4-turn run
  (Groq openai/gpt-oss-120b, pacing 75 s, exit 0, 13 Dec 2026).
