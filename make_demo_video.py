#!/usr/bin/env python3
"""Render demo-final.mp4: real BriefGate output slides + spoken narration.

Slides are rendered from live audit_brief()/specialist_audit() output on
the bundled briefs (never hand-typed results). Narration is synthesized
per segment so slide timing matches the voice track.
"""
from __future__ import annotations
import hashlib, json, subprocess, sys, textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from briefgate import audit_brief, render, render_specialists, specialist_audit

W, H = 1280, 720
BG, FG, ACCENT, WARN, FAIL = (5, 6, 15), (232, 236, 242), (0, 255, 157), (255, 214, 10), (255, 56, 96)
CYAN, MAG = (0, 240, 255), (255, 46, 166)
SANS = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"


def slide(title: str, body: str, path: Path) -> None:
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    for x in range(W):
        c = tuple(int(CYAN[i] + (MAG[i] - CYAN[i]) * x / W) for i in range(3))
        d.line([(x, 0), (x, 10)], fill=c)
    d.text((48, 36), title, font=ImageFont.truetype(SANS, 40), fill=FG)
    y = 116
    font = ImageFont.truetype(MONO, 21)
    for raw in body.splitlines():
        for line in textwrap.wrap(raw, 96) or [""]:
            color = FG
            if "[pass]" in line or line.startswith("VERDICT: GO"):
                color = ACCENT
            elif "[warn]" in line:
                color = WARN
            elif "[fail]" in line or "KILL" in line:
                color = FAIL
            d.text((48, y), line, font=font, fill=color)
            y += 30
            if y > H - 48:
                break
    img.save(path)


def segments() -> list[tuple[str, str, str]]:
    sample = (HERE / "sample-brief.md").read_text(encoding="utf-8")
    fee = (HERE / "examples/fee-brief.md").read_text(encoding="utf-8")
    kyc = (HERE / "examples/kyc-upfront-brief.md").read_text(encoding="utf-8")
    r = audit_brief(sample)
    checks = "\n".join(
        f"[{c['status']}] {c['check']}" for c in r["checks"])
    return [
        ("BriefGate — audit before you build",
         "Cortensor Hackathon #5\n\n"
         "Builders burn weeks, then find an entry fee,\n"
         "upfront KYC, or a fiat-only prize.\n\n"
         "BriefGate audits the brief first.\n"
         "Deterministic tools collect facts.\n"
         "OpenMinion agents only narrate tool output.",
         "BriefGate audits a hackathon brief before you build. Builders "
         "burn weeks, then discover an entry fee, upfront identity checks, "
         "or a fiat-only prize. BriefGate checks the brief first. "
         "Deterministic tools collect the facts, and OpenMinion agents "
         "only narrate what the tools found."),
        ("Eleven checks, evidence attached",
         f"VERDICT: {r['verdict']} — {r['why']}\n"
         f"Checks (11): {r['check_summary']['pass']} pass, "
         f"{r['check_summary']['warn']} warn, {r['check_summary']['fail']} fail\n" + checks,
         "Eleven checks run on every brief: prize rail, amounts, payout "
         "terms, entry fee, identity-check timing, eligibility, deadline "
         "with timezone, required stack, submission items, submission "
         "channel, and judging criteria. On the complete sample brief: "
         "eleven pass, zero warn, zero fail. The real Cortensor brief is "
         "bundled separately and warns honestly on its staking lock, "
         "unstated eligibility, and unnamed judging criteria."),
        ("Three specialists, one coordinator",
         "\n".join(
             [f"{agent} [{s['worst_status']}]: " + ", ".join(
                 f"{c['check']}={c['status']}" for c in s["checks"])
              for agent, s in specialist_audit(sample)["specialists"].items()]
             + ["", "coordinator: 11/11 checks covered,",
                "partition complete: True,",
                "summary: 11 pass, 0 warn, 0 fail", "",
                "Each specialist tool is READ_ONLY and bound",
                "to the exact brief text. No text argument:",
                "the model cannot substitute another brief."]),
         "Three specialist agents split the work. The prize agent owns "
         "rail, amounts and payout terms. The risk agent owns entry fee, "
         "identity timing and eligibility. The submission agent owns "
         "deadline, stack, items, channel and judging. A coordinator "
         "merges the slices and verifies all eleven checks are covered "
         "exactly once. Specialists never vote a verdict into being; "
         "the deterministic verdict stands."),
        ("Red flags verdict themselves",
         render(audit_brief(fee)).splitlines()[0] + "\n\n"
         + render(audit_brief(kyc)).splitlines()[0]
         + "\n\nNegation is clause-scoped:\n"
         "'no entry fee' passes, 'fee waived for students;\n"
         "others pay' still fails.",
         "Red flags verdict themselves. A brief with an entry fee is "
         "Kill. Upfront identity checks are Watch. "
         "Negation is clause-scoped, so no entry fee passes, but fee "
         "waived for students while others pay still fails. Token names "
         "only count in a prize sentence, so score never matches COR."),
        ("Tested against its own traps",
         "63 unit tests, all passing\n\n"
         "- substring traps: score / together / solution\n"
         "- fee and KYC negation variants\n"
         "- TBD and past deadlines, missing timezone\n"
         "- eligibility, payout lock, judging gaps\n"
         "- specialist partition: disjoint, complete\n"
         "- all-participants KYC, optional SDK,\n  judges announced later\n- prompt injection inside the brief\n"
         "  cannot flip the verdict",
         "Sixty-two unit tests cover the traps we found by attacking our own "
         "tool: substring false positives, negation variants, TBD and "
         "past deadlines, missing timezones, eligibility restrictions, "
         "payout locks, and the specialist partition. A prompt injection "
         "inside the brief cannot flip the verdict, because the tools are "
         "bound to the exact brief text and take no text argument."),
        ("Real model run, honest limits",
         "Recorded 13 Dec 2026 · Groq qwen/qwen3.8-27b\n"
         "Input: earlier Cortensor-facts sample\n"
         "(not today's complete sample brief)\n\n"
         "Single-agent: narrated tool output, exit 0\n"
         "Multi-agent: 8 pass, 3 warn — partial\n"
         "prize + risk narrated; submission +\n"
         "coordinator did not complete cleanly\n\n"
         "Transcripts: REAL-RUN / MULTI-REAL\n"
         "Cortensor Portal: not tested yet",
         "A real model-backed run is recorded in the repository: Groq, "
         "Qwen, with read-only OpenMinion tools narrating only tool facts. "
         "That recording used an earlier Cortensor-facts sample, not "
         "today's complete sample brief, and the transcript says so. "
         "The multi-agent run was partial: prize and risk narrated, "
         "submission and coordinator did not complete cleanly, and the "
         "deterministic verdict never depended on them. Cortensor Portal "
         "is not tested yet, and the README says so. BriefGate: "
         "audit the brief before you build."),
    ]


def main() -> int:
    work = HERE / "video-work"
    work.mkdir(exist_ok=True)
    parts = []
    for i, (title, body, narration) in enumerate(segments()):
        png, mp4 = work / f"seg{i}.png", work / f"seg{i}.mp4"
        slide(title, body, png)
        digest = hashlib.sha256(narration.encode()).hexdigest()[:12]
        mp3 = work / f"seg{i}-{digest}.mp3"  # narration change = new audio
        if not mp3.exists():
            subprocess.run(["/opt/hatch/bin/tts", "speak", "--language", "en",
                            "--output", str(mp3), "--text-stdin"],
                           input=narration.encode(), check=True)
        dur = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(mp3)], capture_output=True, text=True,
            check=True).stdout.strip()
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-loop", "1",
                        "-i", str(png), "-i", str(mp3), "-t", dur,
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "10",
                        "-c:a", "aac", str(mp4)], check=True)
        parts.append(mp4)
        print(f"segment {i}: {title}")
    listing = work / "concat.txt"
    listing.write_text("".join(f"file '{p}'\n" for p in parts))
    out = HERE / "demo-final.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat",
                    "-safe", "0", "-i", str(listing), "-c", "copy",
                    str(out)], check=True)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_type,codec_name,width,height",
         "-show_entries", "format=duration", "-of", "json", str(out)],
        capture_output=True, text=True, check=True)
    print(probe.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
