#!/usr/bin/env python3
"""Generate docs/architecture.svg — a one-page architecture diagram of Quorum."""
from __future__ import annotations

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "architecture.svg")

W, H = 1380, 890
parts: list[str] = []


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def rect(x, y, w, h, fill="#111c30", stroke="#2c4266", rx=12, dash=None):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" stroke="{stroke}" stroke-width="1.5"{d}/>')


def text(x, y, s, size=13, fill="#e9eef7", weight="400", anchor="start", family="Inter, Segoe UI, Roboto, sans-serif"):
    parts.append(f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" fill="{fill}" font-weight="{weight}" text-anchor="{anchor}">{esc(s)}</text>')


def arrow(x1, y1, x2, y2, color="#6aa9ff", dash=None):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    parts.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="1.8" marker-end="url(#arr)"{d}/>')


def box(x, y, w, h, title, lines=(), num=None, accent="#e0b84c", fill="#111c30", tool=None):
    rect(x, y, w, h, fill=fill)
    if num is not None:
        parts.append(f'<circle cx="{x + 20}" cy="{y + 22}" r="11" fill="{accent}"/>')
        text(x + 20, y + 26.5, str(num), size=12, fill="#0a1120", weight="700", anchor="middle")
        text(x + 38, y + 26, title, size=13.5, weight="700")
    else:
        text(x + 14, y + 24, title, size=13.5, weight="700")
    for i, ln in enumerate(lines):
        text(x + 14, y + 46 + i * 17, ln, size=11.2, fill="#9fb3d0")
    if tool:
        text(x + 14, y + h - 12, tool, size=10.2, fill="#5f7fa8", family="ui-monospace, Menlo, Consolas, monospace")


parts.append(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}">')
parts.append('<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
             '<path d="M 0 0 L 10 5 L 0 10 z" fill="#6aa9ff"/></marker>'
             '<marker id="arrg" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
             '<path d="M 0 0 L 10 5 L 0 10 z" fill="#e0b84c"/></marker></defs>')
parts.append(f'<rect width="{W}" height="{H}" fill="#0a1120"/>')

text(34, 44, "QUORUM — multi-agent tender evaluation board", size=21, weight="700", family="Georgia, serif")
text(34, 66, "untrusted bid documents in · audited, evidence-verified scorecard out · every step checkpointed · nothing awarded without a human signature",
     size=12.5, fill="#8ea3c0")

# ---- row 1: input -> guard -> intake --------------------------------------
box(30, 92, 250, 130, "Sealed bid documents", ["untrusted text", "line-numbered schedules", "priced schedule block"], num=1)
box(320, 92, 330, 130, "Quorum Guard", ["strip invisible chars (zero-width, bidi)", "11 injection patterns → quarantine span", "incident log (id, line, excerpt)"])
box(690, 92, 330, 130, "Intake (deterministic)", ["chunk + index (line-numbered)", "parse qty × unit → price audit", "bid-security % vs required"])
arrow(280, 157, 318, 157)
arrow(650, 157, 688, 157)

box(1060, 92, 290, 130, "SQLite state (WAL)", [
    "runs · steps (checkpoint per step_key)",
    "events trace · llm_calls ledger",
    "cache (content-addressed → resume 0 cost)",
    "Budget: reserve → settle per call"], accent="#3fb6a8")
parts.append('<line x1="1022" y1="157" x2="1058" y2="157" stroke="#e0b84c" stroke-width="1.6" stroke-dasharray="5 4" marker-end="url(#arrg)"/>')

# bus from intake to the four round-1 agents
parts.append('<path d="M 855 222 L 855 254 M 180 254 L 1167 254" fill="none" stroke="#6aa9ff" stroke-width="1.8"/>')
for x in (180, 498, 816, 1167):
    arrow(x, 254, x, 288)

# ---- row 2: round 1 --------------------------------------------------------
text(30, 280, "ROUND 1 — independent, parallel per bidder (no cross-talk)", size=12, fill="#e0b84c", weight="700")
box(30, 292, 300, 132, "Compliance Officer", ["PASS / FAIL / UNCLEAR per gate", "verbatim quote + reason", "reads the deterministic price audit"], num=2,
    tool="search · get_chunk · verify_quote · price_audit")
box(348, 292, 300, 132, "Technical Evaluator", ["0–5 per criterion (0.5 steps)", "rubric anchors · rationale", "1–3 verified quotes per criterion"],
    tool="search · get_chunk · verify_quote")
box(666, 292, 300, 132, "Price Analyst", ["explains the audit's discrepancies", "L1: 4,200×372 = 1,562,400", "vs stated 1,532,400 (−30,000)"],
    tool="price_audit · get_chunk · verify_quote")
box(984, 292, 366, 132, "Integrity Sentinel", ["manipulation attempt (guard incident id)", "conditional guarantee · missing signature", "inconsistencies · conflicts"],
    tool="scan_incidents · search · get_chunk · verify_quote")

# ---- row 3: round 2 --------------------------------------------------------
text(30, 458, "ROUND 2 — adversarial cross-examination (per bidder, parallel)", size=12, fill="#e0b84c", weight="700")
box(30, 470, 420, 122, "Red-Team Examiner  (qwen3.5-397b)", ["reads the draft findings, not the author", "≤ 4 challenges: over/under-scoring,", "unsupported claim, overlooked evidence, compliance"], num=3)
box(500, 470, 420, 122, "Panel Responder", ["uphold → original score stands", "revise → needs a VERIFIED quote, else rejected", "applied revisions recorded as an audit trail"])
arrow(450, 531, 498, 531)

# ---- row 4: finalize -> scoreboard -> chair -> human -----------------------
text(30, 628, "SEALING THE NUMBERS — deterministic engine, then a memo over sealed numbers", size=12, fill="#e0b84c", weight="700")
box(30, 640, 350, 122, "Finalize — evidence gate", ["verify every quote (verbatim, normalised)", "PASS/FAIL w/o verified quote → UNCLEAR", "auto gate: bid-security % overrides model", "revisions applied only with verified quote"], num=4)
box(410, 640, 320, 122, "Scoreboard (deterministic)", ["any FAIL → disqualified", "price = 5 × (lowest compliant ÷ bidder)", "weighted = Σ score/5 × weight × 100", "ranks · margin · confidence"], num=5)
box(760, 640, 300, 122, "Chair memo  (qwen3.5-397b)", ["reads the sealed scorecard via tool", "summary · rationale · conditions", "may never change a number"], num=6)
box(1090, 640, 260, 122, "Human approval gate", ["status = awaiting_human_approval", "named approver + note", "→ approved & sealed"], accent="#59d98e")
arrow(380, 701, 408, 701); arrow(730, 701, 758, 701); arrow(1060, 701, 1088, 701)

# ---- footnote: resilience --------------------------------------------------
rect(30, 782, 1320, 92, fill="#0d1729", stroke="#22324e")
text(46, 806, "RESILIENCE", size=11, fill="#e0b84c", weight="700")
text(46, 827, "retry w/ backoff+jitter (429/5xx, Retry-After) · model fallback chain · circuit breaker · JSON-schema repair loop · tool-permission matrix", size=11.5, fill="#9fb3d0")
text(46, 847, "hard tool budget 1–4 per role · 10 turns/step · budget reserve→settle (blocked_budget) · SQLite step checkpoints → resume · content cache at 0 cost", size=11.5, fill="#9fb3d0")
text(46, 866, "Models via Adaption API: worker gemma-4-31b-it · judge qwen3.5-397b · fallbacks glm-5.3-flash / qwen4-35b-a3b / gemma-4-26b-a4b-it · Python 3.12 stdlib only · 22 tests", size=11.2, fill="#6f86a6")

parts.append("</svg>")
with open(OUT, "w", encoding="utf-8") as f:
    f.write("\n".join(parts))
print("wrote", OUT)
