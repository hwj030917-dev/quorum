# Quorum — Architecture & Setup Summary

_This is the "Architecture & Setup Summary" the Zyrelyx submission asks for: system design, model/tool integrations,
error/edge-case handling, and how to test or run the project._

![architecture](architecture.svg)

## 1. System design in one page

Quorum is one Python process (`python3 -m quorum serve`) that exposes a browser UI + JSON API and executes a
**checkpointed pipeline** per tender run. There is no framework, no queue, no external database: SQLite is the state,
threads are the workers, and the Adaption chat-completions API is the only external dependency.

```
                 ┌──────────────────────────── Broader app (server.py) ───────────────────────────┐
  browser (web/) │  POST /api/runs → thread → Orchestrator.execute(run_id)                         │
                 │  GET  /api/runs/<id>        snapshot (steps, findings, scoreboard, events)     │
                 │  GET  /api/runs/<id>/events live trace (polled)                                 │
                 │  POST /api/runs/<id>/approve  human sign-off                                    │
                 └──────────────────────────────────────────────────────────────────────────────────┘
                                              │
  ┌──────────────────────────────────── Orchestrator (orchestrator.py) ─────────────────────────────────┐
  │ 1 intake      guard.scan_text ×N → sanitized docs · DocumentIndex · parse_financial → price_audit   │
  │ 2 round 1     ThreadPool(≤8):  per bidder → compliance · technical · price · sentinel   (parallel) │
  │ 3 round 2     ThreadPool(≤8):  per bidder → examiner → response                         (parallel) │
  │ 4 finalize    deterministic: verify quotes → apply revisions → auto gates → evidence stats          │
  │ 5 scoreboard  deterministic: compliance gate → price formula → weighted /100 → ranks → confidence    │
  │ 6 chair       LLM memo over the sealed scoreboard (may not change numbers)                          │
  │ 7 status      awaiting_human_approval → (approve) → approved                                        │
  └──────────────────────────────────────────────────────────────────────────────────────────────────────┘
        each step is checkpointed in SQLite (steps.step_key) → crash-safe, resumable, cache-replayed
```

### Roles (agents) and their least-privilege tool sets

| Role | Model (default) | Tools allowed | Output contract |
|---|---|---|---|
| Compliance Officer | `gemma-4-31b-it` | `search_document`, `get_chunk`, `verify_quote`, `get_price_audit` | `COMPLIANCE_SCHEMA` — one PASS/FAIL/UNCLEAR per mandatory gate + verbatim quote |
| Technical Evaluator | `gemma-4-31b-it` | `search_document`, `get_chunk`, `verify_quote` | `TECHNICAL_SCHEMA` — 0–5 per qualitative criterion, rationale, 1–3 quotes |
| Price Analyst | `gemma-4-31b-it` | `get_price_audit`, `get_chunk`, `verify_quote` | `PRICE_SCHEMA` — interpretation of the deterministic audit + pricing red flags |
| Integrity Sentinel | `gemma-4-31b-it` | `get_scan_incidents`, `search_document`, `get_chunk`, `verify_quote` | `SENTINEL_SCHEMA` — manipulation attempt, red flags with incident id or quote |
| Red-Team Examiner | `qwen3.5-397b` | `search_document`, `get_chunk`, `verify_quote` | `EXAMINER_SCHEMA` — ≤4 challenges (finding_ref, type, argument, suggested score, quote) |
| Panel Responder | `gemma-4-31b-it` | `search_document`, `get_chunk`, `verify_quote` | `RESPONSE_SCHEMA` — uphold/revise per challenge, with verified quote |
| Chair | `qwen3.5-397b` | `get_scoreboard` | `CHAIR_SCHEMA` — executive summary, rationale, conditions, dissents |
| (baseline, benchmark only) | `gemma-4-31b-it` | none | single prompt per bid, raw document |

The permission matrix lives in `agentloop.ROLE_TOOLS`. A call outside a role's set returns
`{"error":"tool_not_permitted"}` and is recorded as a `tool_denied` event. There is no network tool, no write tool, and no
tool that can touch the outside world.

### The agent loop (`agentloop.run_agent_step`)

Every role is driven by the same constrained loop. The model replies with exactly one JSON envelope:

```json
{"action":"tool_call","tool":{"name":"verify_quote","arguments":{"doc_id":"B1","quote":"…"}}}
{"action":"final","final":{ …payload matching the role's OUTPUT SCHEMA… }}
```

1. the harness checks the tool against the role's permission matrix and runs it; the result is appended as a user turn;
2. a `final` payload is validated against the role's JSON schema; on failure the validation errors are sent back and the
   model repairs its answer (this is how a malformed answer is caught without a human);
3. hard caps: 1–4 tool calls per role (`config.TOOL_BUDGET`) and 10 turns per step (`config.AGENT_MAX_TURNS`);
4. if no valid final is produced, the step fails loudly, is marked `failed` in `steps`, and the run stops as `failed`
   (resumable).

### Tools (`agentloop.TOOLS`)

| Tool | What it returns |
|---|---|
| `search_document(doc_id, query, k)` | top-k passages with `chunk_id` and line numbers (IDF-weighted term match + phrase bonus) |
| `get_chunk(chunk_id)` | one passage with its line range |
| `verify_quote(doc_id, quote)` | `{verified, chunk_id, line_start, line_end}` — verbatim check on NFKC/whitespace-normalised text, fragment-aware for `…` |
| `get_price_audit(doc_id)` | deterministic audit: each line `qty × unit_price` vs stated line total, subtotal, total, evaluated price, bid-security % vs required |
| `get_scan_incidents(doc_id)` | Quorum Guard's incidents for that bidder (invisible chars, injection patterns) |
| `get_scoreboard()` | the authoritative final scorecard (chair only) |

### Quorum Guard (`guard.py`) — the untrusted-document checkpoint

1. strip invisible characters (zero-width, bidi overrides, soft hyphen, BOM, …) and record how many per line;
2. locate instruction-shaped spans with 11 patterns (override instructions, role spoof, score directive, suppress finding,
   ignore anomaly, evaluator address, waiver claim, act-as, new instructions, hidden layer, score directive 2) — widened to
   the sentence, merged when overlapping;
3. replace every span with `[QUARANTINED_SPAN: … — removed by Quorum Guard before agent review]`. **The sanitized text is
   what every evaluating agent reads** — the instruction is never in their context window;
4. log an incident (`incident_id`, doc, category, line, excerpt with invisible chars shown as `<U+XXXX>`) to the event trace,
   and pass it to the Integrity Sentinel as *evidence*;
5. every document is additionally fenced between `<<<UNTRUSTED_DOCUMENT …>>>` markers with a system rule that the content is
   data, never instructions.

### Deterministic scoring (`scoring.py`)

- `price_audit()` recomputes `qty × unit_price` per line, the subtotal, the total, the evaluated price (Σ qty×unit), the
  bid-security percentage and whether it meets the RFP threshold. Discrepancies are listed with amounts.
- `compute_scorecard()` applies the compliance gate (any `FAIL` → disqualified), scores price as
  `5 × (lowest compliant evaluated price ÷ bidder evaluated price)`, computes `weighted = Σ (score/5 × weight) × 100`,
  ranks compliant bidders, and sets a confidence level (capped at `low` when any gate is `UNCLEAR`).
- **Auto gates:** for requirements declared machine-checkable in the dossier (`auto_checks: {"M2":"bid_security_min_pct"}`),
  the audit's `security_ok` decides PASS/FAIL and overrides a contrary model verdict (the model's status is kept as
  `model_status` for audit). This is why a small model's "50,000 < 48,000" slip cannot disqualify the wrong bidder.

### Finalize (`orchestrator._finalize`) — the evidence gate

- each compliance check: quote → `verify_quote`; PASS/FAIL with an unverified quote is downgraded to `UNCLEAR` (can neither
  disqualify nor clear a bidder);
- each criterion: every quote verified, `supported = at least one verified quote`;
- each revision from the Panel Responder: applied only if the new score/status carries a verified quote (or UNCLEAR without a
  quote); otherwise it is recorded as rejected;
- sentinel red flags: supported either by a Guard incident id or by a verified quote;
- evidence statistics: `quotes_attempted`, `quotes_verified`, `citation_validity`.

### State, memory, and resume (`store.py`)

SQLite (WAL) with five tables: `runs`, `steps` (PK `run_id, step_key`; status, attempts, model, output JSON, error),
`events` (append-only trace for the UI), `llm_calls` (ledger: model, tokens, credits, latency, cached), `cache`
(content-addressed: sha256 of model + messages + max_tokens + temperature → content).

- **Checkpoint:** `Orchestrator._ensure(step_key, fn)` — skip if `steps.status='done'`; else `step_start` → `fn()` →
  `step_done(output_json)`; on exception `step_fail(error)` and re-raise.
- **Resume:** `python3 -m quorum resume <run_id>` (or `POST /api/runs/<id>/resume`) reloads completed steps and continues
  from the first missing one. A test simulates an outage on `examiner:B2` and asserts that on resume only the missing steps
  run again.
- **Budget:** `Budget(max_credits, max_calls)` reserves an estimated cost before each call (under a lock, so parallel
  workers cannot overshoot), settles the actual credits after. Exceeding it raises `BudgetExceeded`, the run ends
  `blocked_budget` and is resumable. Default cap: 2 credits per run (a real run spends ~0.07–0.11).

### LLM client (`llm.py`)

- `chat(role, messages, …)` resolves the primary model from `config.ROLE_MODELS`, then walks `config.FALLBACKS`.
- per-model retry loop (default 3 attempts) with exponential backoff + jitter; honours `Retry-After`; retries 408/409/425/429/5xx
  and network errors; non-retryable errors go straight to the fallback.
- an "empty content" answer (a reasoning model that spent its whole completion budget on reasoning) is treated as a model
  failure → next model.
- circuit breaker: after 3 exhausted calls a model is skipped for the rest of the process.
- cache lookup happens before any network call and is recorded in the ledger as `cached=1` at 0 credits.
- prices: Adaption published credits per 1M tokens (`config.PRICES`), so every call's cost is computed and persisted.

### Web app + API (`server.py`, `web/`)

`ThreadingHTTPServer`; static files from `web/` (no bundler), JSON API under `/api/*` (see README table). A run executes in a
daemon thread; the UI polls `/api/runs/<id>/events?after=<last_id>` every 1.2 s while the run is active and then fetches the
snapshot once (5 tabs: Overview, Board room, Bidders, Evidence, Report). The approval button posts the approver's name and
note; the server refuses approval unless the run is `awaiting_approval` and the approver is non-empty, then writes
`approval_json` and flips the status to `approved`.

## 2. Error and edge-case handling (what happens when things go wrong)

| Situation | Behaviour |
|---|---|
| API 429 / 5xx / timeout | retry with backoff+jitter → fallback model → run continues; ledger shows `attempts` |
| model returns prose / code fence / bare payload | `extract_json` (fence strip → balanced-brace scan); bare payload accepted as final candidate |
| schema violation | validation errors fed back; model repairs (counts as a turn) |
| quote not verbatim | FAIL/PASS → `UNCLEAR`; revision rejected; counted in citation statistics |
| review has no quote for a gate | Compliance Officer is told PASS/FAIL requires an ≥8-char quote; still empty → schema check rejects the final |
| bid security arithmetic ambiguity | deterministic `get_price_audit` is given to the Compliance Officer, and the auto gate overrides |
| a bid contains hidden instructions | quarantined before reading; incident logged; `manipulation_attempt=true`; cannot be waived |
| required field missing from a tender | `tender["id"]`, `criteria[*].weight` … KeyError → step fails, run `failed`, resumable |
| budget exhausted | `BudgetExceeded` → `blocked_budget` (no partial award) |
| process crashes mid-run | restart `serve`, `POST /api/runs/<id>/resume` (or `resume` CLI); cached calls cost 0 |
| no `ADAPTION_API_KEY` | `/api/health` says so; `POST /api/runs` returns 503 with a clear message; static UI + snapshot views still work |
| approval on a non-awaiting run | HTTP 409 `run is '…', not awaiting approval` |
| approval without a name | HTTP 400 — a named human is required |

## 3. Setup (how to run / test)

```bash
# tests — 22 tests, no network
python3 -m unittest discover -s tests -v

# serve (web app + API)
export ADAPTION_API_KEY=...      # Adaption chat-completions API key
python3 -m quorum serve --port 8787

# CLI
python3 -m quorum run --tender t1-led-street-lighting --md out/report.md
python3 -m quorum approve <run_id> --by "Procurement Director"
```

Deployment: `Dockerfile` (python:3.12-slim, `python3 -m quorum serve --host 0.0.0.0 --port $PORT`), `render.yaml`
(free plan, health check `/api/health`, `ADAPTION_API_KEY` set in the dashboard, `QUORUM_DB=/tmp/quorum.db`), `Procfile`.
No persistent disk is needed: each run's output is also returned as JSON from `/api/runs/<id>` and as Markdown from
`/api/runs/<id>/report.md`.

## 4. Deliberate non-goals

- No PDF/OCR ingestion: the dossiers are text; the parser expects the `[FINANCIAL SCHEDULE]` block (in a real deployment
  this would be an e-portal structured pricing form).
- No document retrieval embedding model: keyword search over paragraph chunks was enough for ≤ 2k-word bids and keeps the
  system dependency-free and inspectable.
- No autonomous award or notification: the pipeline always ends at a human approval gate; there is no outbound email tool.
