# Zyrelyx submission checklist — what remains (for the main agent / user)

Everything that could be built without external actions is done. These five steps need the user's GitHub, a free host
account and a recorded video. **Deadline: 2027-01-01 00:15 KST** (Dec 31, 2026 20:45 IST). Nobody has joined the hackathon or
submitted anything yet; no external push has been made.

## 0. Where everything is

| Item | Path |
|---|---|
| Project root (git repo, local commit made) | `work/contests/zyrelyx-2027/` |
| Submission ZIP | `work/contests/zyrelyx-2027/dist/zyrelyx-quorum-submission.zip` |
| Devpost text (paste-ready) | `docs/DEVPOST_SUBMISSION.md` |
| Architecture & setup summary | `docs/ARCHITECTURE.md` + `docs/architecture.svg` |
| Rules audit | `docs/RULES_AUDIT.md` |
| Video script | `docs/DEMO_SCRIPT.md` |
| Benchmark | `benchmark/results/{benchmark_report.md, benchmark_chart.png, results.json, benchmark.db}` |
| Screenshots (10) | `docs/screenshots/` · thumbnail `docs/thumbnail.png` |
| Demo database (4 runs, t1 sealed) | `data/quorum.db` (git-ignored, not in repo) |

## 1. Push the public repository (≈ 2 min)

```bash
cd work/contests/zyrelyx-2027
git log --oneline            # local commit already made
gh repo create hwj030917-dev/quorum --public --source=. --remote=origin --push
# confirm: https://github.com/hwj030917-dev/quorum  ·  repo must be PUBLIC (Devpost judging rule)
```

- `.gitignore` excludes `data/`, `__pycache__`, `*.db`, any `.env`. **No API key is in the repo** — double-check with
  `git grep -n "sk-\|ADAPTION_API_KEY=" `. The key comes from the vault item `ADAPTION_API_KEY` (Adaption, ~1,500 credits free,
  no card on file) and is only entered as a host environment variable.
- After push, add the URL in `docs/DEVPOST_SUBMISSION.md` (“Try it out links”) — optional, the Devpost page has its own field.

## 2. Deploy live (Render free plan — no card, ≈ 5 min)

1. Render dashboard → **New → Web Service → Build and deploy from a Git repository** → pick `hwj030917-dev/quorum`.
2. Runtime **Docker** (it reads `Dockerfile`); Instance type **Free**; Health check path **`/api/health`**.
3. Environment variable **`ADAPTION_API_KEY`** = value of the vault secret `ADAPTION_API_KEY` (never typed into a file).
   Optional: `QUORUM_MODEL_WORKER=gemma-4-31b-it`, `QUORUM_MODEL_JUDGE=qwen3.5-397b`, `QUORUM_DB=/tmp/quorum.db` (defaults are fine).
4. Deploy → wait for “Live” → open `https://<service>.onrender.com/api/health` → expect
   `{"ok": true, "has_api_key": true, ...}`. (Free instances sleep; the first request can take ~30–60 s.)
5. Smoke test the live app: open the URL → pick **School Meals Catering** (3 bids, ~1.5 min) → **Start board evaluation** →
   watch the Board room → expect recommendation **B1, Green Table Catering**, B2 disqualified by **M5**, B3 flagged
   **MANIPULATION ATTEMPT**. Do **not** type a real full name into the public approval box — use e.g. “Demo reviewer”.
   (This is a public demo workspace: the built-in corpus is synthetic and there is no login.)
6. Copy the live URL into the Devpost “Website” / “Try it out” field.

Alternative hosts: Railway / Fly with the `Procfile`; or any Docker host:
`docker build -t quorum . && docker run -p 8080:8080 -e ADAPTION_API_KEY=… quorum`.

## 3. Record the 2–4 minute walkthrough video

- Follow `docs/DEMO_SCRIPT.md` (≈ 3:15). Show the **live URL** and a real run: Board room trace → Overview scorecard →
  Bidders (B3 manipulation + arithmetic) → Evidence (quarantined text) → approval gate sealed.
- Upload to YouTube as **Unlisted** or **Public** (Private is not accepted). Title suggestion:
  *Quorum — autonomous tender evaluation board | Zyrelyx Global AI Hackathon*.
- Time tip: the t1 live run takes ~3 min — you can cut the wait, or run t2 (~1.5 min) live and show t1's recorded results.

## 4. Submit on Devpost (deadline 2027-01-01 00:15 KST)

1. Sign in to Devpost (`hwj030917@gmail.com`, Google) → open
   `https://zyrelyx-global-ai-hackathon.devpost.com/` → **Join hackathon** (must be done before submitting).
2. **Create project** → paste the fields from `docs/DEVPOST_SUBMISSION.md`:
   name, tagline, “About the project” story, Built With tags, thumbnail (`docs/thumbnail.png`), gallery (use
   `docs/screenshots/01…10`), **GitHub URL**, **Live demo URL**, **Video URL**.
3. Fill the “Architecture & Setup Summary” in the additional-info box (section in `docs/DEVPOST_SUBMISSION.md`).
4. Team: **solo — Wonjun Hwang**, no other members.
5. Submit **before 00:15 KST on Jan 1** (the Devpost countdown is authoritative). Confirm the project page URL
   (`https://devpost.com/software/quorum-…`) and that the submission shows “Submitted”.

## 5. Verification quick list (tick before submit)

- [ ] Repo public, `LICENSE` present, `README.md` renders, no secrets in git history
- [ ] Live URL responds `ok: true` and a live run completes on the deployed instance
- [ ] Video: 2:00–4:00, Unlisted/Public, shows the working app end-to-end
- [ ] Devpost fields: name, tagline, story, Built With, thumbnail, screenshots, repo, live URL, video URL
- [ ] Architecture & Setup Summary included; third-party disclosure included
- [ ] Team = 1 member (Wonjun Hwang); hackathon joined; submission confirmed before deadline

## Unresolved / decision notes

- **Live deployment was not created here** (no external push or account sign-up allowed in this task); the app is
  deployment-ready with `Dockerfile` + `render.yaml` + `/api/health`.
- **Demo video was not recorded** (needs the live URL and a human voice).
- Artist/author identity fields: Devpost account is `hwj030917@gmail.com` (Wonjun Hwang); the repo owner is `hwj030917-dev`.
