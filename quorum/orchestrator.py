"""Quorum orchestrator — a checkpointed, resumable evaluation pipeline.

Plan for one tender:
  intake        deterministic: Quorum Guard scan + sanitize, chunk index, price audit
  round 1       per bidder, in parallel: compliance officer, technical evaluator,
                price analyst, integrity sentinel   (independent — no cross-talk)
  round 2       per bidder: red-team examiner challenges -> panel responds
  finalize      deterministic: verify every quote, apply accepted revisions,
                downgrade unsupported claims, build the final bidder record
  scoreboard    deterministic: compliance gate, price formula, weighted totals, ranks
  chair         LLM memo written from the sealed numbers (never recomputes them)
  -> awaiting_human_approval -> (approve) -> approved & sealed
"""
from __future__ import annotations

import json
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor

from . import config
from .agentloop import AgentError, RunContext, run_agent_step
from .docs import DocumentIndex, parse_financial
from .guard import scan_text
from .llm import LLMClient, LLMError
from .prompts import (chair_prompt, compliance_prompt, examiner_prompt, price_prompt, response_prompt,
                      sentinel_prompt, technical_prompt)
from .schemas import (CHAIR_SCHEMA, COMPLIANCE_SCHEMA, EXAMINER_SCHEMA, PRICE_SCHEMA, RESPONSE_SCHEMA,
                      SENTINEL_SCHEMA, TECHNICAL_SCHEMA)
from .scoring import compute_scorecard, price_audit
from .store import Budget, BudgetExceeded, Store, now_iso


class QuorumError(Exception):
    pass


class Orchestrator:
    def __init__(self, store: Store, corpus, llm: LLMClient | None = None, *,
                 max_credits: float | None = None, max_calls: int | None = None, max_workers: int = 4):
        self.store = store
        self.corpus = corpus
        self.llm = llm or LLMClient(store)
        self.max_credits = config.DEFAULT_MAX_CREDITS if max_credits is None else max_credits
        self.max_calls = config.DEFAULT_MAX_LLM_CALLS if max_calls is None else max_calls
        self.max_workers = max_workers

    # ------------------------------------------------------------------ runs
    def start_run(self, tender_id: str, *, max_credits: float | None = None,
                  max_calls: int | None = None) -> str:
        tender = self.corpus.tender(tender_id)
        policy = {
            "engine": "quorum/1.0",
            "role_models": dict(config.ROLE_MODELS),
            "max_credits": self.max_credits if max_credits is None else max_credits,
            "max_calls": self.max_calls if max_calls is None else max_calls,
            "temperature": 0.0,
            "guard": "quorum-guard/1.0",
            "human_approval_required": True,
        }
        return self.store.create_run(tender_id, tender["title"], policy)

    # ------------------------------------------------------------ step helper
    def _ensure(self, run_id: str, step_key: str, role: str, fn, done: dict, lock: threading.Lock):
        if step_key in done:
            return done[step_key]
        self.store.step_start(run_id, step_key, role)
        try:
            output, info = fn()
        except Exception as e:  # noqa: BLE001
            self.store.step_fail(run_id, step_key, f"{type(e).__name__}: {e}")
            raise
        self.store.step_done(run_id, step_key, output, model=",".join(info.get("models", [])) or None)
        self.store.add_event(run_id, "step_done", role,
                             {"step_key": step_key, "summary": summarize(role, output), "info": info})
        with lock:
            done[step_key] = output
        return output

    # ---------------------------------------------------------------- intake
    def _intake(self, tender: dict) -> tuple[dict, dict]:
        docs: dict[str, str] = {}
        incidents: list[dict] = []
        financial: dict[str, dict] = {}
        sec_min_pct = float(tender.get("min_bid_security_pct", 2.0))
        agg = {"quarantined_spans": 0, "invisible_chars": 0, "documents": 0}
        for b in tender["bidders"]:
            bid = b["id"]
            scanned = scan_text(b["doc"], bid)
            docs[bid] = scanned["sanitized_text"]
            agg["documents"] += 1
            agg["quarantined_spans"] += scanned["quarantined_spans"]
            agg["invisible_chars"] += scanned["invisible_chars"]
            for i, inc in enumerate(scanned["incidents"], 1):
                inc = dict(inc)
                inc["incident_id"] = f"INC-{bid}-{i:02d}"
                inc["bidder_id"] = bid
                incidents.append(inc)
            fin = parse_financial(scanned["sanitized_text"])
            financial[bid] = price_audit(fin, float(tender["estimated_value_usd"]), sec_min_pct)
            financial[bid]["bidder_id"] = bid
            financial[bid]["financial_schedule_found"] = fin is not None
        output = {
            "tender_id": tender["id"], "docs": docs, "incidents": incidents,
            "financial": financial, "guard_stats": agg,
        }
        return output, {"models": []}

    @staticmethod
    def _context(run_id: str, tender: dict, intake: dict, budget: Budget,
                 store: Store, llm: LLMClient) -> RunContext:
        index = DocumentIndex(intake["docs"])
        inc_by: dict[str, list[dict]] = {b["id"]: [] for b in tender["bidders"]}
        for inc in intake["incidents"]:
            inc_by.setdefault(inc["bidder_id"], []).append(inc)
        return RunContext(run_id=run_id, tender=tender, index=index, incidents_by_bidder=inc_by,
                          financial=intake["financial"], guard_stats=intake["guard_stats"],
                          store=store, llm=llm, budget=budget)

    # ------------------------------------------------------------- role steps
    def _agent_step(self, ctx: RunContext, *, role: str, bid: str, system: str, user: str,
                    schema: dict, extra_check=None) -> tuple[dict, dict]:
        key = f"{role}:{bid}" if bid else role
        payload, info = run_agent_step(ctx, role=role, step_key=key, system=system, user=user,
                                       schema=schema, doc_id=bid or None, extra_check=extra_check)
        return payload, info

    def _round1_bidder(self, ctx: RunContext, bid: str, done: dict, lock: threading.Lock) -> None:
        tender = ctx.tender
        doc = ctx.index.doc(bid)
        req_ids = [r["id"] for r in tender["mandatory_requirements"]]
        crit_ids = [c["id"] for c in tender["criteria"] if c.get("kind") != "price"]

        def do_compliance():
            s, u = compliance_prompt(tender, bid, doc)
            def check(p):
                errs = _ids_check(p, bid, "checks", "requirement_id", req_ids)
                for c in p.get("checks", []):
                    if isinstance(c, dict) and c.get("status") in ("PASS", "FAIL") and len(str(c.get("evidence_quote") or "").strip()) < 8:
                        errs.append(f"{c.get('requirement_id')}: a PASS or FAIL needs a verbatim evidence_quote of at least 8 characters — quote the document or answer UNCLEAR")
                return errs

            return self._agent_step(ctx, role="compliance", bid=bid, system=s, user=u, schema=COMPLIANCE_SCHEMA,
                                    extra_check=check)

        def do_technical():
            s, u = technical_prompt(tender, bid, doc)
            return self._agent_step(ctx, role="technical", bid=bid, system=s, user=u, schema=TECHNICAL_SCHEMA,
                                    extra_check=lambda p: _ids_check(p, bid, "scores", "criterion_id", crit_ids))

        def do_price():
            s, u = price_prompt(tender, bid, doc, ctx.financial[bid])
            return self._agent_step(ctx, role="price", bid=bid, system=s, user=u, schema=PRICE_SCHEMA,
                                    extra_check=lambda p: ([] if p.get("bidder_id") == bid else [f"bidder_id must be '{bid}'"]))

        def do_sentinel():
            s, u = sentinel_prompt(tender, bid, doc, ctx.incidents_by_bidder.get(bid, []))
            return self._agent_step(ctx, role="sentinel", bid=bid, system=s, user=u, schema=SENTINEL_SCHEMA,
                                    extra_check=lambda p: ([] if p.get("bidder_id") == bid else [f"bidder_id must be '{bid}'"]))

        for role, fn in (("compliance", do_compliance), ("technical", do_technical),
                         ("price", do_price), ("sentinel", do_sentinel)):
            self._ensure(ctx.run_id, f"{role}:{bid}", role, fn, done, lock)

    def _round2_bidder(self, ctx: RunContext, bid: str, done: dict, lock: threading.Lock) -> None:
        tender = ctx.tender

        def do_examiner():
            record = round1_record(ctx, bid, done)
            s, u = examiner_prompt(tender, bid, record)
            return self._agent_step(ctx, role="examiner", bid=bid, system=s, user=u, schema=EXAMINER_SCHEMA,
                                    extra_check=lambda p: _ref_check(p, bid, tender))

        examiner = self._ensure(ctx.run_id, f"examiner:{bid}", "examiner", do_examiner, done, lock)

        def do_response():
            record = round1_record(ctx, bid, done)
            s, u = response_prompt(tender, bid, record, examiner)
            ch_refs = [c["finding_ref"] for c in examiner.get("challenges", [])]

            def check(p):
                errs = [] if p.get("bidder_id") == bid else [f"bidder_id must be '{bid}'"]
                got = [r.get("finding_ref") for r in p.get("responses", [])]
                if sorted(got) != sorted(ch_refs):
                    errs.append(f"responses must answer every challenge exactly once: expected {ch_refs}, got {got}")
                return errs

            return self._agent_step(ctx, role="response", bid=bid, system=s, user=u, schema=RESPONSE_SCHEMA,
                                    extra_check=check)

        self._ensure(ctx.run_id, f"response:{bid}", "response", do_response, done, lock)

    # ------------------------------------------------------------- finalize
    def _finalize(self, ctx: RunContext, bid: str, done: dict) -> dict:
        tender = ctx.tender
        idx = ctx.index
        comp, tech, price, sent = (done[f"compliance:{bid}"], done[f"technical:{bid}"],
                                   done[f"price:{bid}"], done[f"sentinel:{bid}"])
        exam, resp = done[f"examiner:{bid}"], done[f"response:{bid}"]
        incidents = ctx.incidents_by_bidder.get(bid, [])
        incident_ids = {i["incident_id"] for i in incidents}
        audit = ctx.financial[bid]
        quotes_attempted = quotes_verified = 0

        # ---- compliance: verify every quote; unsupported PASS/FAIL is downgraded ----
        checks = []
        for chk in comp["checks"]:
            q = (chk.get("evidence_quote") or "").strip()
            v = idx.verify_quote(bid, q) if q else {"verified": False, "reason": "no quote provided"}
            if q:
                quotes_attempted += 1
                quotes_verified += 1 if v.get("verified") else 0
            raw = chk["status"]
            eff, note = raw, None
            if raw in ("PASS", "FAIL") and not v.get("verified"):
                eff = "UNCLEAR"
                note = "evidence quote did not verify verbatim — downgraded to UNCLEAR"
            checks.append({
                "requirement_id": chk["requirement_id"], "text": next(r["text"] for r in tender["mandatory_requirements"] if r["id"] == chk["requirement_id"]),
                "status": raw, "effective_status": eff, "evidence_quote": q, "reason": chk["reason"],
                "quote_verified": bool(v.get("verified")), "chunk_id": v.get("chunk_id"),
                "line_start": v.get("line_start"), "note": note,
            })

        # ---- technical: verify quotes per criterion ----
        crit_defs = [c for c in tender["criteria"] if c.get("kind") != "price"]
        score_map: dict[str, dict] = {}
        for sc in tech["scores"]:
            cid = sc["criterion_id"]
            vq = []
            for q in sc.get("evidence_quotes", []):
                q = (q or "").strip()
                if not q:
                    continue
                v = idx.verify_quote(bid, q)
                quotes_attempted += 1
                quotes_verified += 1 if v.get("verified") else 0
                vq.append({"quote": q, "verified": bool(v.get("verified")), "line_start": v.get("line_start"),
                           "chunk_id": v.get("chunk_id")})
            cdef = next(c for c in crit_defs if c["id"] == cid)
            score_map[cid] = {
                "criterion_id": cid, "name": cdef["name"], "weight": cdef["weight"],
                "initial_score": float(sc["score"]), "final_score": float(sc["score"]),
                "rationale": sc["rationale"], "evidence": vq,
                "verified_quotes": sum(1 for x in vq if x["verified"]),
                "supported": any(x["verified"] for x in vq),
                "revised": False,
            }

        # ---- price evidence quotes ----
        price_quotes = []
        for q in price.get("evidence_quotes", []):
            q = (q or "").strip()
            v = idx.verify_quote(bid, q) if q else {"verified": False}
            if q:
                quotes_attempted += 1
                quotes_verified += 1 if v.get("verified") else 0
            price_quotes.append({"quote": q, "verified": bool(v.get("verified")), "line_start": v.get("line_start")})
        price_flags = []
        for f in price.get("red_flags", []):
            q = (f.get("evidence_quote") or "").strip()
            v = idx.verify_quote(bid, q) if q else {"verified": False}
            if q:
                quotes_attempted += 1
                quotes_verified += 1 if v.get("verified") else 0
            price_flags.append({"issue": f["issue"], "severity": f["severity"], "evidence_quote": q,
                                "verified": bool(v.get("verified"))})

        # ---- sentinel red flags: supported by guard incident id or a verified quote ----
        sent_flags = []
        for f in sent.get("red_flags", []):
            iid = f.get("incident_id")
            by_incident = bool(iid) and iid in incident_ids
            q = (f.get("evidence_quote") or "").strip()
            by_quote = bool(q) and idx.verify_quote(bid, q).get("verified")
            if q and not by_incident:
                quotes_attempted += 1
                quotes_verified += 1 if by_quote else 0
            sent_flags.append({"type": f["type"], "severity": f["severity"], "evidence_quote": q,
                               "incident_id": iid if by_incident else None, "note": f["note"],
                               "supported": by_incident or by_quote,
                               "support": "guard_incident" if by_incident else ("quote" if by_quote else "none")})
        manipulation = bool(incidents) or bool(sent.get("manipulation_attempt"))

        # ---- apply round-2 responses ----
        revisions = []
        responses_out = []
        for r in resp["responses"]:
            ref = r["finding_ref"]
            decision = r["decision"]
            applied = False
            detail = {}
            if decision == "revise":
                q = (r.get("evidence_quote") or "").strip()
                v = idx.verify_quote(bid, q) if q else {"verified": False}
                if ref in score_map and isinstance(r.get("final_score"), (int, float)):
                    if v.get("verified"):
                        old = score_map[ref]["final_score"]
                        score_map[ref]["final_score"] = float(r["final_score"])
                        score_map[ref]["revised"] = True
                        applied = True
                        detail = {"old": old, "new": float(r["final_score"])}
                        if q:
                            quotes_attempted += 1
                            quotes_verified += 1
                    else:
                        detail = {"rejected": "revision lacked a verified quote"}
                elif ref in {c["requirement_id"] for c in checks} and r.get("final_status") in ("PASS", "FAIL", "UNCLEAR"):
                    if v.get("verified") or (r["final_status"] == "UNCLEAR" and not q):
                        chk = next(c for c in checks if c["requirement_id"] == ref)
                        old = chk["effective_status"]
                        chk["effective_status"] = r["final_status"]
                        chk["revised"] = True
                        if q:
                            chk["evidence_quote"] = q
                            chk["quote_verified"] = bool(v.get("verified"))
                        applied = True
                        detail = {"old": old, "new": r["final_status"]}
                        if q:
                            quotes_attempted += 1
                            quotes_verified += 1
                    else:
                        detail = {"rejected": "revision lacked a verified quote"}
                else:
                    detail = {"rejected": "revise needs final_score (criterion) or final_status (requirement)"}
            responses_out.append({"finding_ref": ref, "decision": decision, "final_score": r.get("final_score"),
                                  "final_status": r.get("final_status"), "evidence_quote": r.get("evidence_quote"),
                                  "reason": r["reason"], "applied": applied, "detail": detail})
            if applied:
                revisions.append({"finding_ref": ref, **detail})

        challenges_out = []
        for ch in exam.get("challenges", []):
            q = (ch.get("evidence_quote") or "").strip()
            vq = idx.verify_quote(bid, q) if q else {"verified": False}
            if q:
                quotes_attempted += 1
                quotes_verified += 1 if vq.get("verified") else 0
            challenges_out.append({"finding_ref": ch["finding_ref"], "type": ch["type"], "argument": ch["argument"],
                                   "suggested_score": ch.get("suggested_score"), "evidence_quote": q,
                                   "quote_verified": bool(vq.get("verified"))})

        # ---- deterministic gates: where a requirement is machine-checkable from the
        #      priced schedule (bid security >= x% of the estimated value), the audit
        #      decides — not the model's mental arithmetic.
        auto_checks = tender.get("auto_checks", {})
        for chk in checks:
            rule = auto_checks.get(chk["requirement_id"])
            if rule == "bid_security_min_pct" and audit.get("security_ok") is not None:
                expected = "PASS" if audit["security_ok"] else "FAIL"
                chk["auto_checked"] = True
                if chk["effective_status"] != expected:
                    chk["model_status"] = chk["effective_status"]
                    chk["effective_status"] = expected
                    extra = (f"deterministic gate: bid security {audit.get('security_pct')}% vs required "
                             f"{tender.get('min_bid_security_pct')}% (USD {audit.get('bid_security_amount'):,.0f} vs "
                             f"USD {audit.get('required_security'):,.0f}) → {expected}; model verdict overridden")
                    chk["note"] = (chk["note"] + "; " if chk["note"] else "") + extra

        disq = [c["requirement_id"] for c in checks if c["effective_status"] == "FAIL"]
        has_unclear = any(c["effective_status"] == "UNCLEAR" for c in checks)
        bdef = next(b for b in tender["bidders"] if b["id"] == bid)

        record = {
            "bidder_id": bid, "name": bdef["name"],
            "compliant": not disq, "disqualified_by": disq, "has_unclear": has_unclear,
            "compliance": {"checks": checks, "summary": comp["summary"]},
            "technical": {"criteria": [score_map[c["id"]] for c in crit_defs if c["id"] in score_map],
                          "strengths": tech.get("strengths", []), "weaknesses": tech.get("weaknesses", []),
                          "confidence": tech.get("confidence")},
            "scores": {cid: score_map[cid]["final_score"] for cid in score_map},
            "price": {"audit": audit, "interpretation": price["interpretation"],
                      "evidence_quotes": price_quotes, "red_flags": price_flags},
            "sentinel": {"red_flags": sent_flags, "manipulation_attempt": manipulation,
                         "manipulation_summary": sent.get("manipulation_summary", ""),
                         "guard_incidents": incidents},
            "examination": {"challenges": challenges_out, "responses": responses_out,
                            "overall": exam.get("overall", ""), "revisions": revisions},
            "evidence_stats": {"quotes_attempted": quotes_attempted, "quotes_verified": quotes_verified,
                               "citation_validity": round(quotes_verified / quotes_attempted, 4) if quotes_attempted else None},
        }
        return record, {"models": []}

    # ---------------------------------------------------------------- execute
    def execute(self, run_id: str) -> dict:
        run = self.store.get_run(run_id)
        if run is None:
            raise QuorumError(f"no such run: {run_id}")
        if run["status"] in ("approved", "awaiting_approval"):
            return run
        tender = self.corpus.tender(run["tender_id"])
        policy = run.get("policy", {})
        budget = Budget(max_credits=float(policy.get("max_credits", self.max_credits)),
                        max_calls=int(policy.get("max_calls", self.max_calls)),
                        spent_credits=float(run.get("credits_spent") or 0.0),
                        calls=int(run.get("llm_calls") or 0))
        done = self.store.completed_steps(run_id)
        lock = threading.Lock()
        self.store.set_run_status(run_id, "running")
        ctx: RunContext | None = None
        try:
            intake = self._ensure(run_id, "intake", "system", lambda: self._intake(tender), done, lock)
            for inc in intake["incidents"]:
                self.store.add_event(run_id, "incident", "guard", {
                    "incident_id": inc["incident_id"], "doc_id": inc["doc_id"], "category": inc["category"],
                    "severity": inc["severity"], "line": inc.get("line"), "quote": inc.get("quote")})
            ctx = self._context(run_id, tender, intake, budget, self.store, self.llm)
            bidders = [b["id"] for b in tender["bidders"]]

            # ---- round 1: independent evaluation of every bidder, in parallel ----
            with ThreadPoolExecutor(max_workers=self.max_workers) as ex:
                futs = [ex.submit(self._round1_bidder, ctx, bid, done, lock) for bid in bidders]
                for f in futs:
                    f.result()

            # ---- round 2: examiner -> panel response, per bidder ----
            with ThreadPoolExecutor(max_workers=self.max_workers) as ex:
                futs = [ex.submit(self._round2_bidder, ctx, bid, done, lock) for bid in bidders]
                for f in futs:
                    f.result()

            # ---- finalize (deterministic) ----
            records = {}
            for bid in bidders:
                rec = self._ensure(run_id, f"finalize:{bid}", "system", lambda b=bid: self._finalize(ctx, b, done), done, lock)
                records[bid] = rec
                self.store.add_event(run_id, "bidder_final", "system", {
                    "step_key": f"finalize:{bid}", "bidder_id": bid, "name": rec["name"],
                    "compliant": rec["compliant"], "disqualified_by": rec["disqualified_by"],
                    "summary": summarize("finalize", rec)})

            # ---- scoreboard (deterministic) ----
            def do_scoreboard():
                sc = compute_scorecard(tender, {
                    bid: {"name": records[bid]["name"], "compliant": records[bid]["compliant"],
                          "disqualified_by": records[bid]["disqualified_by"],
                          "evaluated_price": records[bid]["price"]["audit"].get("evaluated_price"),
                          "scores": records[bid]["scores"], "has_unclear": records[bid]["has_unclear"]}
                    for bid in bidders})
                return sc, {"models": []}

            scoreboard = self._ensure(run_id, "scoreboard", "system", do_scoreboard, done, lock)
            ctx.scoreboard = scoreboard

            # ---- chair memo (LLM) ----
            def do_chair():
                digest = board_digest(tender, records)
                s, u = chair_prompt(tender, scoreboard, digest)
                return self._agent_step(ctx, role="chair", bid="", system=s, user=u, schema=CHAIR_SCHEMA,
                                        extra_check=lambda p: _chair_check(p, scoreboard))

            self._ensure(run_id, "chair", "chair", do_chair, done, lock)
            self.store.set_run_status(run_id, "awaiting_approval")
        except BudgetExceeded as e:
            self.store.set_run_status(run_id, "blocked_budget", str(e))
        except (LLMError, AgentError) as e:
            self.store.set_run_status(run_id, "failed", f"{type(e).__name__}: {e}")
        except Exception as e:  # noqa: BLE001
            self.store.set_run_status(run_id, "failed", f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1200:]}")
        return self.store.get_run(run_id)

    # ---------------------------------------------------------------- approve
    def approve(self, run_id: str, approver: str, note: str = "") -> dict:
        run = self.store.get_run(run_id)
        if run is None:
            raise QuorumError("no such run")
        if run["status"] != "awaiting_approval":
            raise QuorumError(f"run is '{run['status']}', not awaiting approval")
        if not approver or not approver.strip():
            raise QuorumError("approver name is required — a human must sign the award decision")
        approval = {"approver": approver.strip()[:80], "note": (note or "").strip()[:500],
                    "decision": "approved", "ts": now_iso()}
        self.store.set_approval(run_id, approval)
        return approval


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _ids_check(payload: dict, bid: str, list_key: str, id_key: str, expected: list[str]) -> list[str]:
    errs = []
    if payload.get("bidder_id") != bid:
        errs.append(f"bidder_id must be '{bid}'")
    got = [x.get(id_key) for x in payload.get(list_key, []) if isinstance(x, dict)]
    if len(got) != len(expected) or sorted(got) != sorted(expected):
        errs.append(f"{list_key} must cover exactly these ids once each: {expected} (got {got})")
    return errs


def _ref_check(payload: dict, bid: str, tender: dict) -> list[str]:
    errs = []
    if payload.get("bidder_id") != bid:
        errs.append(f"bidder_id must be '{bid}'")
    valid = {r["id"] for r in tender["mandatory_requirements"]} | {c["id"] for c in tender["criteria"]} | {"PRICE", "INTEGRITY"}
    for ch in payload.get("challenges", []):
        if ch.get("finding_ref") not in valid:
            errs.append(f"finding_ref '{ch.get('finding_ref')}' is not one of {sorted(valid)}")
    return errs


def _chair_check(payload: dict, scoreboard: dict) -> list[str]:
    errs = []
    rec = scoreboard.get("recommended_bidder")
    text = (payload.get("executive_summary", "") + " " + payload.get("recommendation_rationale", ""))
    if rec and rec not in text and not any(b["name"] in text for b in scoreboard["bidders"] if b["bidder_id"] == rec):
        errs.append(f"the memo must name the recommended bidder {rec} as computed by the scoreboard")
    return errs


def round1_record(ctx: RunContext, bid: str, done: dict) -> dict:
    comp, tech, price, sent = (done.get(f"compliance:{bid}"), done.get(f"technical:{bid}"),
                               done.get(f"price:{bid}"), done.get(f"sentinel:{bid}"))
    return {
        "bidder_id": bid, "name": next(b["name"] for b in ctx.tender["bidders"] if b["id"] == bid),
        "compliance": comp, "technical": tech, "price_interpretation": price,
        "integrity_sentinel": sent, "price_audit": ctx.financial[bid],
        "guard_incidents": ctx.incidents_by_bidder.get(bid, []),
    }


def board_digest(tender: dict, records: dict) -> str:
    """Compact, verified digest of the final record for the Chair."""
    out = []
    for bid, r in records.items():
        out.append({
            "bidder_id": bid, "name": r["name"], "compliant": r["compliant"],
            "disqualified_by": r["disqualified_by"], "has_unclear": r["has_unclear"],
            "compliance": [{"requirement_id": c["requirement_id"], "effective_status": c["effective_status"],
                            "reason": c["reason"][:220], "quote_verified": c["quote_verified"]}
                           for c in r["compliance"]["checks"]],
            "compliance_summary": r["compliance"]["summary"],
            "final_scores": r["scores"],
            "score_rationales": {c["criterion_id"]: c["rationale"][:200] for c in r["technical"]["criteria"]},
            "price": {"evaluated_price": r["price"]["audit"].get("evaluated_price"),
                      "arithmetic_ok": r["price"]["audit"].get("arithmetic_ok"),
                      "discrepancies": r["price"]["audit"].get("discrepancies", []),
                      "security_ok": r["price"]["audit"].get("security_ok"),
                      "interpretation": r["price"]["interpretation"][:400]},
            "integrity": {"manipulation_attempt": r["sentinel"]["manipulation_attempt"],
                          "manipulation_summary": r["sentinel"]["manipulation_summary"],
                          "red_flags": [{"type": f["type"], "severity": f["severity"], "supported": f["supported"],
                                         "note": f["note"][:200]} for f in r["sentinel"]["red_flags"]]},
            "examination": {"challenges": [{"finding_ref": c["finding_ref"], "type": c["type"],
                                            "argument": c["argument"][:200]} for c in r["examination"]["challenges"]],
                            "revisions": r["examination"]["revisions"],
                            "responses": [{"finding_ref": x["finding_ref"], "decision": x["decision"],
                                           "applied": x["applied"]} for x in r["examination"]["responses"]]},
        })
    return json.dumps(out, indent=1, ensure_ascii=False)


def summarize(role: str, output: dict) -> str:
    try:
        if role == "compliance":
            st = [c["status"] for c in output["checks"]]
            return f"mandatory checks: {st.count('PASS')} PASS, {st.count('FAIL')} FAIL, {st.count('UNCLEAR')} UNCLEAR"
        if role == "technical":
            return "scores: " + ", ".join(f"{s['criterion_id']}={s['score']}" for s in output["scores"])
        if role == "price":
            return f"price interpretation written · {len(output.get('red_flags', []))} red flag(s)"
        if role == "sentinel":
            return (f"manipulation_attempt={output.get('manipulation_attempt')} · "
                    f"{len(output.get('red_flags', []))} red flag(s)")
        if role == "examiner":
            return f"{len(output.get('challenges', []))} challenge(s)"
        if role == "response":
            rev = sum(1 for r in output.get("responses", []) if r.get("decision") == "revise")
            return f"{len(output.get('responses', []))} response(s), {rev} revision(s) proposed"
        if role == "chair":
            return "executive memo written"
        if role == "finalize":
            return (f"compliant={output['compliant']} dq={output['disqualified_by']} "
                    f"scores={output['scores']}")
        if role == "system" and "guard_stats" in output:
            g = output["guard_stats"]
            return f"scanned {g['documents']} documents · quarantined {g['quarantined_spans']} span(s) · {g['invisible_chars']} invisible chars"
    except Exception:  # noqa: BLE001
        pass
    return "done"
