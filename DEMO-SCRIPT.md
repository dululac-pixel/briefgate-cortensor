# Demo video script (1–5 min) — BriefGate

Status: FINAL `demo-final.mp4` (173s, 1280x720, h264+aac) with spoken
English narration, rendered by `make_demo_video.py` from live
`audit_brief()` / `specialist_audit()` output on the bundled briefs —
slides are never hand-typed results. Segments: problem, eleven checks
(11 pass / 0 warn on the complete sample; the real Cortensor brief is kept as examples/cortensor-brief.md), three specialists + coordinator,
fee/KYC red-flag examples, 62 tests, real model-backed run (Groq free
tier, qwen/qwen3.8-27b, 13 Dec 2026, transcript REAL-RUN-20261213.txt)
with honest limits (Portal not tested). The earlier silent cut is
superseded.

## Shot list (target ~2:30)
1. 0:00 Title: "BriefGate — audit a hackathon brief before you build".
   Say: problem = builders burn weeks, then find fee/upfront-KYC/fiat rail.
2. 0:20 Terminal: `python briefgate.py sample-brief.md` → Go (11 pass, 0 warn, 0 fail), evidence
   rows. Point at evidence snippets.
3. 0:50 `python briefgate.py examples/fee-brief.md` → Kill.
   `python briefgate.py examples/kyc-upfront-brief.md` → Watch.
4. 1:20 `python -m unittest -v` → 62 tests, incl. substring/negation traps.
5. Real model segment: recorded Groq qwen run on the earlier
   Cortensor-facts sample (not today's complete sample), partial
   multi-agent result stated, transcripts named on screen.
6. Close: honest limits — Cortensor Portal not tested.

## Narration rules
- State provider + model name on screen during segment 5.
- Never claim echo footage is a model run.
- No keys, wallet, or personal data on screen; `.openminion/` stays closed.
