# Official rules audit — Zyrelyx Global AI Hackathon

Checked against the live Devpost pages on **2026-12-27 (KST)** with the browser (signed-in state, no actions taken).
Sources: `https://zyrelyx-global-ai-hackathon.devpost.com/` · `/rules` · `/details` · `/resources` · `/updates` · `/discussions` (404)
and the Devpost project-submission flow.

## 1. Headline facts

| Item | Official text / value | Verdict |
|---|---|---|
| Deadline | **Dec 31, 2026 @ 8:45 pm IST** = **2027-01-01 00:15 KST** (Devpost also shows “Dec 31 at 10:15am EST”) | ⏰ today is 2026-12-27 → 4 days left |
| Build & submission window | **December 1 – December 31, 2026** | ✅ our code was written 2026-12-27 |
| Prizes | $15,000 total: 1st $7,000, 2nd $5,000, 3rd $3,000 **+ Adaption Labs credits** ($1,750 / $1,250 / $750 per team member, up to 4) | — |
| Judging | asynchronous **Jan 1 – Jan 8, 2027**; winners **Jan 9, 2027** | no live presentation ✅ |
| Fee | Free | ✅ |
| Format | Online, “Public” | ✅ |

## 2. Eligibility — who can enter

Official “Who can participate” block:

- **Above legal age of majority in country of residence** — Korea: 19. Wonjun Hwang is 23 (born 2003-09-17) ✅
- **Students only** — enrolled at Gyeongsang National University ✅
- **Companies/professional organizations excluded** — solo individual, not a company ✅
- **All countries/territories, excluding standard exceptions** — Republic of Korea is not a sanctioned/excluded territory ✅
- Teams: **individual or up to 4 members**; each participant in only one team and one entry; all members listed before deadline → **solo entry (1 member: Wonjun Hwang)** ✅

## 3. Submission requirements (from the Overview page, verbatim list)

To qualify, a complete Devpost submission before Dec 31, 2026 must include:

1. **Working Build & Live Deployment** — “a functional AI agent, multi-agent orchestration system, or autonomous application
   deployed to a live or inspectable environment, not just slide decks, static mockups, or basic prompt wrappers.”
   → Quorum is a runnable web app + API (`python3 -m quorum serve`), Dockerfile + `render.yaml` for a free host, `/api/health`.
   **The public URL must be added after deploy** (cannot be created from this task: no GitHub push / no account sign-up here).
2. **Source Code / Repository Access** — “clean, modular source code or technical architecture documentation so judges can
   inspect how models, tools, APIs, and state/memory layers are wired together.”
   → MIT-licensed repo, `quorum/` package (13 modules), `docs/ARCHITECTURE.md` + `docs/architecture.svg`, `LICENSE`.
   Devpost’s generic rule: **the repository must be public** for judging → checklist item.
3. **Technical Walkthrough Video** — “a focused demo video showing the system running end-to-end, handling inputs/tools, and
   demonstrating real workflow execution.” Devpost’s standard video field: **YouTube or Vimeo, Public or Unlisted (Private is
   rejected), 2–4 minutes**, camera optional if you describe your work, no stock footage / third-party clips.
   → `docs/DEMO_SCRIPT.md` (3:15 script). **Not recorded in this task** (needs the live URL + a voice).
4. **Architecture & Setup Summary** — “a concise write-up explaining the system design, model/tool integrations,
   error/edge-case handling, and how to test or run the project.”
   → `docs/ARCHITECTURE.md` + the “Architecture & Setup Summary” section of `docs/DEVPOST_SUBMISSION.md`.

Devpost project page also asks for: project name, tagline, “Built With” tags, “Try it out” links, thumbnail/screenshots
(→ `docs/thumbnail.png`, `docs/screenshots/01…10`), and the story fields (→ `docs/DEVPOST_SUBMISSION.md`).

## 4. Rules page (/rules) — the clauses that matter

- **Original Build Window & Disclosure:** “All core application code, agent/orchestration logic, prompts, and creative assets
  must be built during the active submission window ending December 31, 2026. Existing open-source libraries, frameworks,
  public APIs, pre-trained foundation models, and starter templates are allowed, provided all third-party components and
  external code are clearly credited and disclosed.”
  → Everything in `quorum/`, `web/`, `benchmark/`, `tests/` was written on 2026-12-27 for this hackathon (git history will
  show it). Third-party: Python stdlib, Adaption API models, Playwright & matplotlib (dev tools only). Disclosed in the
  Devpost “additional info”. ✅
- **Team Formation & Limits:** up to 4; one entry per participant → solo ✅
- **Intellectual Property & Showcase Rights:** entrant keeps IP; Zyrelyx gets a non-exclusive licence to showcase the project
  name, summary and demo video. → accepted via submission (fine) ✅
- **Integrity, Fair Play & Code of Conduct:** no plagiarism, no pre-existing commercial products, no fabricated benchmarks or
  demo results → benchmark numbers are from real recorded runs in `benchmark/results/` ✅
- **Judging Process & Finality:** incomplete submissions after the deadline may be disqualified → checklist below.

## 5. Judging rubric (weights) — how the build maps to it

| Criterion | Weight | Where Quorum answers it |
|---|---|---|
| Technical Architecture & Engineering Depth | **35%** | multi-agent orchestration with independence + adversarial cross-exam; tool layer with permission matrix; SQLite checkpoints/resume; retry+fallback+circuit breaker; budget governor; quote-verification gate; deterministic scoring & auto gates (`docs/ARCHITECTURE.md`) |
| Innovation & Originality | **25%** | “untrusted bid documents” threat model — Quorum Guard quarantine, guard-incident evidence, examiner-rejected unverified revision, deterministic gate overriding model arithmetic |
| Real-World Utility & Scalability | **25%** | procurement evaluation is a universal bottleneck; measurable reliability (benchmark); zero-dependency Python deploy; human approval gate for legal defensibility |
| Execution & Demo Clarity | **15%** | live 5-tab web app with streaming trace, 10 screenshots, thumbnail, chart, 3:15 video script |

## 6. Things NOT verified / open

- `/discussions` and `/story` return 404 (no community clarifications exist to read).
- The organizer’s “1527 participants” counter is a Devpost display only; no bearing on eligibility.
- Devpost account `hwj030917@gmail.com` is signed in but the **hackathon has not been joined** and **no submission exists**.
  Joining + submitting is left to the user/main agent (see `docs/SUBMISSION_CHECKLIST.md`).
- Prize payment/tax details are on the Devpost “terms” page (standard); nothing to do now.
