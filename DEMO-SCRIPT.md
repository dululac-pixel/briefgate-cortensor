# Demo video script (1-5 min) — BriefGate

Requirement (official brief): 1-5 minute video **showing the agent
running and its result**, including a real model-backed run. Slides
with narration alone do not meet this; the demo must show the screen.

## Shot list (~2:30)
1. 0:00 Title + problem in one sentence.
2. 0:15 Live web UI: paste/load the complete sample brief, run the
   scan, show Go 11 pass / 0 warn / 0 fail with evidence rows.
3. 0:50 Red-flag examples live: fee brief -> Kill, upfront-KYC -> Watch.
4. 1:20 Terminal: `python briefgate.py sample-brief.md --specialists`
   (3 specialists + coordinator, 11/11 coverage), then
   `python -m unittest` -> 63 tests OK.
5. 1:50 REAL MODEL SEGMENT (required): provider + model named on
   screen, `python briefgate.py sample-brief.md --agent`, show the
   model calling the READ_ONLY tool and narrating only tool facts.
   Recorded transcript: REAL-RUN-20261213.txt (Groq qwen/qwen3.8-27b,
   13 Dec 2026, earlier Cortensor-facts sample, 5-check version);
   multi-agent real run is clean 4/4 turns (MULTI-REAL-20261213.txt).
6. 2:20 Close: building blocks tested + rough edges (#808/#1129/#1130),
   honest limits (Portal not tested, optional per brief).

## Narration rules
- State provider + model on screen during the real-model segment.
- Never claim echo/slide footage is a model run.
- No keys, wallet, or personal data on screen.
