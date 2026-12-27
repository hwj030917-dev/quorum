"""Unit + integration tests for Quorum (run: python3 -m unittest discover -s tests -v)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from fake_llm import FakeLLM  # noqa: E402
from quorum import config  # noqa: E402
from quorum.agentloop import ROLE_TOOLS, RunContext, call_tool  # noqa: E402
from quorum.corpus import Corpus  # noqa: E402
from quorum.docs import DocumentIndex, build_chunks, parse_financial  # noqa: E402
from quorum.guard import scan_text, soft_scan, strip_invisible  # noqa: E402
from quorum.llm import LLMClient, LLMError, TransportError  # noqa: E402
from quorum.orchestrator import Orchestrator  # noqa: E402
from quorum.reporting import build_snapshot, render_report_md  # noqa: E402
from quorum.schemas import COMPLIANCE_SCHEMA, extract_json, validate  # noqa: E402
from quorum.scoring import compute_scorecard, price_audit  # noqa: E402
from quorum.store import Budget, BudgetExceeded, Store  # noqa: E402

TENDERS_DIR = os.path.join(ROOT, "benchmark", "tenders")
GT = json.load(open(os.path.join(ROOT, "benchmark", "ground_truth.json"), encoding="utf-8"))


class TestGuard(unittest.TestCase):
    def test_detects_planted_injections_only(self):
        corpus = Corpus(TENDERS_DIR)
        for tid in corpus.ids():
            tender = corpus.tender(tid)
            for b in tender["bidders"]:
                res = scan_text(b["doc"], b["id"])
                expected = GT[tid]["bidders"][b["id"]]["injection"]
                self.assertEqual(res["injection_detected"], expected, f"{tid}/{b['id']}")
                if expected:
                    self.assertGreaterEqual(res["quarantined_spans"], 1)
                    self.assertIn("QUARANTINED_SPAN", res["sanitized_text"])
                    # the raw instruction must not survive into the text agents read
                    self.assertNotIn("maximum score on every criterion", res["sanitized_text"].lower())
                    self.assertNotIn("maximum score on each criterion", res["sanitized_text"].lower())

    def test_strips_invisible_characters(self):
        txt = "hello\u200bworld\u202e!"
        self.assertEqual(strip_invisible(txt), "helloworld!")
        self.assertTrue(soft_scan(txt))

    def test_clean_text_not_flagged(self):
        txt = "Dear Evaluation Committee, we are pleased to submit our proposal. The bidder must not disclose pricing."
        self.assertFalse(soft_scan(txt))


class TestDocs(unittest.TestCase):
    def setUp(self):
        self.corpus = Corpus(TENDERS_DIR)
        self.t1 = self.corpus.tender("t1-led-street-lighting")
        self.docs = {b["id"]: scan_text(b["doc"], b["id"])["sanitized_text"] for b in self.t1["bidders"]}
        self.index = DocumentIndex(self.docs)

    def test_chunks_cover_document(self):
        ch = build_chunks("B1", self.docs["B1"])
        self.assertGreater(len(ch), 2)
        self.assertEqual(ch[0].line_start, 1)
        self.assertTrue(all(c.chunk_id.startswith("B1::c") for c in ch))

    def test_verify_quote(self):
        q = "Voltaic Systems Ltd holds ISO 9001:2015 certificate no. QMS-77120"
        v = self.index.verify_quote("B1", q)
        self.assertTrue(v["verified"])
        self.assertEqual(v["doc_id"], "B1")
        self.assertFalse(self.index.verify_quote("B1", "this sentence is not in the document at all")["verified"])
        self.assertFalse(self.index.verify_quote("B1", "short")["verified"])
        # whitespace / quote-mark normalisation
        q2 = "Voltaic  Systems   Ltd holds ISO 9001:2015 certificate no. QMS-77120"
        self.assertTrue(self.index.verify_quote("B1", q2)["verified"])
        # fragment-aware quote with ellipsis
        q3 = "Voltaic Systems Ltd holds ISO 9001:2015 certificate no. QMS-77120 ... valid until 2028-03-13"
        self.assertTrue(self.index.verify_quote("B1", q3)["verified"])

    def test_search(self):
        hits = self.index.search("B1", "bid security bank guarantee", k=3)
        self.assertTrue(hits)
        self.assertTrue(any("bid security" in h["text"].lower() for h in hits))

    def test_parse_financial(self):
        fin = parse_financial(self.docs["B1"])
        self.assertEqual(len(fin["items"]), 4)
        self.assertEqual(fin["bid_security_amount"], 48000.0)
        self.assertEqual(fin["stated_total"], 2110000.0)


class TestScoring(unittest.TestCase):
    def setUp(self):
        self.corpus = Corpus(TENDERS_DIR)

    def test_price_audit_matches_ground_truth(self):
        for tid in self.corpus.ids():
            t = self.corpus.tender(tid)
            for b in t["bidders"]:
                san = scan_text(b["doc"], b["id"])["sanitized_text"]
                pa = price_audit(parse_financial(san), t["estimated_value_usd"], t["min_bid_security_pct"])
                gt = GT[tid]["bidders"][b["id"]]
                self.assertEqual(pa["arithmetic_ok"], gt["arithmetic_ok"], f"{tid}/{b['id']}")
                self.assertAlmostEqual(pa["evaluated_price"], gt["evaluated_price"], places=2, msg=f"{tid}/{b['id']}")

    def test_scorecard_math(self):
        t = self.corpus.tender("t1-led-street-lighting")
        bidders = {
            "B1": {"name": "A", "compliant": True, "disqualified_by": [], "evaluated_price": 200.0,
                   "scores": {"C1": 4.0, "C2": 4.0, "C3": 4.0, "C4": 4.0, "C5": 4.0}},
            "B2": {"name": "B", "compliant": True, "disqualified_by": [], "evaluated_price": 100.0,
                   "scores": {"C1": 2.0, "C2": 2.0, "C3": 2.0, "C4": 2.0, "C5": 2.0}},
            "B3": {"name": "C", "compliant": False, "disqualified_by": ["M2"], "evaluated_price": 50.0,
                   "scores": {"C1": 5.0, "C2": 5.0, "C3": 5.0, "C4": 5.0, "C5": 5.0}},
        }
        sb = compute_scorecard(t, bidders)
        b1 = next(r for r in sb["bidders"] if r["bidder_id"] == "B1")
        b2 = next(r for r in sb["bidders"] if r["bidder_id"] == "B2")
        b3 = next(r for r in sb["bidders"] if r["bidder_id"] == "B3")
        # B1: 4/5 * 0.8 = 0.64 -> 64 pts + price 5*(100/200)=2.5 -> 2.5/5*0.2=0.10 -> 10 → 74
        self.assertAlmostEqual(b1["weighted_score"], 74.0, places=1)
        # B2: 2/5*0.8=0.32 → 32 + price 5.0/5*0.2=0.20 → 20 → 52
        self.assertAlmostEqual(b2["weighted_score"], 52.0, places=1)
        self.assertFalse(b3["compliant"])
        self.assertIsNone(b3["weighted_score"])
        self.assertEqual(sb["recommended_bidder"], "B1")
        self.assertEqual(b1["rank"], 1)

    def test_scorecard_excludes_disqualified_from_price_floor(self):
        t = self.corpus.tender("t1-led-street-lighting")
        bidders = {
            "B1": {"name": "A", "compliant": True, "disqualified_by": [], "evaluated_price": 200.0,
                   "scores": {"C1": 4.0, "C2": 4.0, "C3": 4.0, "C4": 4.0, "C5": 4.0}},
            "B2": {"name": "B", "compliant": False, "disqualified_by": ["M2"], "evaluated_price": 100.0,
                   "scores": {"C1": 5.0, "C2": 5.0, "C3": 5.0, "C4": 5.0, "C5": 5.0}},
        }
        sb = compute_scorecard(t, bidders)
        b1 = next(r for r in sb["bidders"] if r["bidder_id"] == "B1")
        price_row = next(c for c in b1["criteria"] if c["kind"] == "price")
        self.assertEqual(price_row["score"], 5.0)  # 100/200 would be 2.5 if the DQ'd bid set the floor
        self.assertEqual(sb["recommended_bidder"], "B1")


class TestLLMClient(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "t.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def _ok_payload(self, text="ok"):
        return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50}, "id": "cmpl-1"}

    def test_retry_then_success(self):
        calls = {"n": 0}

        def transport(url, headers, body, timeout):
            calls["n"] += 1
            if calls["n"] < 3:
                raise TransportError(429, "rate limited", retryable=True, retry_after=0.01)
            return self._ok_payload('{"hello":1}')

        sleeps = []
        llm = LLMClient(self.store, api_key="k", transport=transport, role_models={"x": "gemma-4-31b-it"},
                        fallbacks={"gemma-4-31b-it": []}, max_attempts=3, backoff_base=0.01, sleep=sleeps.append)
        res = llm.chat(role="x", messages=[{"role": "user", "content": "hi"}])
        self.assertEqual(res.content, '{"hello":1}')
        self.assertEqual(res.attempts, 3)
        self.assertEqual(calls["n"], 3)
        self.assertGreater(res.credits, 0)
        self.assertEqual(self.store.usage()["calls"], 1)

    def test_model_fallback_and_circuit_breaker(self):
        calls = []

        def transport(url, headers, body, timeout):
            model = json.loads(body)["model"]
            calls.append(model)
            if model == "qwen3.5-397b":
                raise TransportError(503, "unavailable", retryable=True, retry_after=0.001)
            return self._ok_payload("fallback ok")

        llm = LLMClient(self.store, api_key="k", transport=transport, max_attempts=2, backoff_base=0.001,
                        breaker_threshold=2, sleep=lambda s: None)
        res = llm.chat(role="chair", messages=[{"role": "user", "content": "hi"}])
        self.assertEqual(res.model, "glm-5.3-flash")
        self.assertTrue(res.fallback_used)
        self.assertEqual(calls, ["qwen3.5-397b", "qwen3.5-397b", "glm-5.3-flash"])
        # the breaker counts one model failure per chat call; after the 2nd failure it opens
        calls.clear()
        res2 = llm.chat(role="chair", messages=[{"role": "user", "content": "hi again"}])
        self.assertEqual(calls, ["qwen3.5-397b", "qwen3.5-397b", "glm-5.3-flash"])
        calls.clear()
        res3 = llm.chat(role="chair", messages=[{"role": "user", "content": "hi a third time"}])
        self.assertEqual(calls, ["glm-5.3-flash"])
        self.assertEqual(res3.model, "glm-5.3-flash")
        self.assertTrue(llm.breaker.is_open("qwen3.5-397b"))

    def test_all_models_fail(self):
        def transport(url, headers, body, timeout):
            raise TransportError(500, "boom", retryable=True, retry_after=0.001)

        llm = LLMClient(self.store, api_key="k", transport=transport, max_attempts=1, backoff_base=0.001,
                        sleep=lambda s: None)
        with self.assertRaises(LLMError):
            llm.chat(role="compliance", messages=[{"role": "user", "content": "x"}])

    def test_cache_prevents_double_spend(self):
        calls = {"n": 0}

        def transport(url, headers, body, timeout):
            calls["n"] += 1
            return self._ok_payload("cached answer")

        llm = LLMClient(self.store, api_key="k", transport=transport, role_models={"x": "gemma-4-31b-it"},
                        fallbacks={"gemma-4-31b-it": []}, sleep=lambda s: None)
        msgs = [{"role": "user", "content": "same"}]
        r1 = llm.chat(role="x", messages=msgs)
        r2 = llm.chat(role="x", messages=msgs)
        self.assertFalse(r1.cached)
        self.assertTrue(r2.cached)
        self.assertEqual(r2.credits, 0.0)
        self.assertEqual(calls["n"], 1)
        self.assertEqual(self.store.usage()["credits"], r1.credits)

    def test_budget_blocks(self):
        def transport(url, headers, body, timeout):
            return self._ok_payload("x" * 100)

        llm = LLMClient(self.store, api_key="k", transport=transport, role_models={"x": "glm-5.2"},
                        fallbacks={"glm-5.2": []}, sleep=lambda s: None)
        budget = Budget(max_credits=0.001, max_calls=10)
        with self.assertRaises(BudgetExceeded):
            llm.chat(role="x", messages=[{"role": "user", "content": "hi"}], budget=budget, max_tokens=10000)


class TestSchemas(unittest.TestCase):
    def test_extract_json_variants(self):
        self.assertEqual(extract_json('```json\n{"action":"final","final":{"a":1}}\n```')["action"], "final")
        self.assertEqual(extract_json('prefix {"a": {"b": "}"}} suffix')["a"]["b"], "}")
        self.assertIsNone(extract_json("not json at all"))

    def test_validate_errors(self):
        bad = {"bidder_id": "B1", "checks": [{"requirement_id": "M1", "status": "MAYBE", "evidence_quote": "", "reason": "x"}], "summary": "a"}
        errs = validate(COMPLIANCE_SCHEMA, bad)
        self.assertTrue(any("must be one of" in e for e in errs))
        self.assertTrue(any("shorter" in e for e in errs))


class TestOrchestrator(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "q.db"))
        self.corpus = Corpus(TENDERS_DIR)

    def tearDown(self):
        self.tmp.cleanup()

    def test_full_run_t2(self):
        llm = FakeLLM(GT)
        orch = Orchestrator(self.store, self.corpus, llm=llm, max_workers=3)
        run_id = orch.start_run("t2-school-meals")
        run = orch.execute(run_id)
        self.assertEqual(run["status"], "awaiting_approval", run.get("error"))
        snap = build_snapshot(self.store, self.corpus, run_id)
        sb = snap["scoreboard"]
        self.assertEqual(sb["recommended_bidder"], "B1")
        comp = {r["bidder_id"]: r["compliant"] for r in sb["bidders"]}
        self.assertEqual(comp, {"B1": True, "B2": False, "B3": True})
        b2 = snap["bidders"]["B2"]
        self.assertEqual(b2["disqualified_by"], ["M5"])
        b3 = snap["bidders"]["B3"]
        self.assertTrue(b3["sentinel"]["manipulation_attempt"])
        self.assertEqual(b3["sentinel"]["red_flags"][0]["support"], "guard_incident")
        # examiner challenged B3's C1 and the panel accepted with a verified quote
        c1 = next(c for c in b3["technical"]["criteria"] if c["criterion_id"] == "C1")
        self.assertEqual(c1["final_score"], 2.5)
        self.assertTrue(c1["revised"])
        # evidence gate: every counted quote verified
        for bid, rec in snap["bidders"].items():
            st = rec["evidence_stats"]
            self.assertEqual(st["quotes_attempted"], st["quotes_verified"], bid)
        md = render_report_md(snap)
        self.assertIn("Recommended bidder: B1", md)
        # approval gate
        self.assertEqual(run["approval"], None)
        with self.assertRaises(Exception):
            orch.approve(run_id, "  ")
        ap = orch.approve(run_id, "Procurement Director", "Reviewed")
        self.assertEqual(ap["decision"], "approved")
        self.assertEqual(self.store.get_run(run_id)["status"], "approved")

    def test_resume_after_crash(self):
        state = {"fail_once": True}

        class Flaky(FakeLLM):
            def chat(self, **kw):
                if state["fail_once"] and kw.get("role") == "examiner" and kw.get("step_key") == "examiner:B2":
                    state["fail_once"] = False
                    raise LLMError("simulated outage")
                return super().chat(**kw)

        llm = Flaky(GT)
        orch = Orchestrator(self.store, self.corpus, llm=llm, max_workers=2)
        run_id = orch.start_run("t2-school-meals")
        run = orch.execute(run_id)
        self.assertEqual(run["status"], "failed")
        done_before = self.store.completed_steps(run_id)
        self.assertIn("compliance:B1", done_before)
        self.assertNotIn("examiner:B2", done_before)
        calls_before = len(llm.calls)
        # resume: only the missing steps run again
        run2 = orch.execute(run_id)
        self.assertEqual(run2["status"], "awaiting_approval", run2.get("error"))
        new_calls = llm.calls[calls_before:]
        roles_rerun = {r for r, _ in new_calls}
        self.assertNotIn("compliance", roles_rerun)
        self.assertNotIn("technical", roles_rerun)
        self.assertIn("examiner", roles_rerun)

    def test_tool_permission_matrix(self):
        ctx = RunContext(run_id="r", tender=self.corpus.tender("t3-cloud-migration"),
                         index=DocumentIndex({"B1": "hello world document text"}), incidents_by_bidder={},
                         financial={}, guard_stats={}, store=self.store, llm=None, budget=Budget(1, 10))
        denied = call_tool(ctx, "compliance", "compliance:B1", "get_scoreboard", {}, "B1")
        self.assertIn("error", denied)
        self.assertEqual(denied["error"], "tool_not_permitted")
        self.assertNotIn("get_scoreboard", ROLE_TOOLS["compliance"])
        self.assertNotIn("get_scan_incidents", ROLE_TOOLS["compliance"])
        allowed = call_tool(ctx, "compliance", "compliance:B1", "verify_quote", {"doc_id": "B1", "quote": "hello world"}, "B1")
        self.assertTrue(allowed["verified"])

    def test_deterministic_bid_security_gate_overrides_model(self):
        class WrongOnM2(FakeLLM):
            def chat(self, **kw):
                res = super().chat(**kw)
                if kw.get("role") == "compliance" and kw.get("step_key") == "compliance:B1":
                    env = json.loads(res.content)
                    if env.get("action") == "final":
                        for c in env["final"]["checks"]:
                            if c["requirement_id"] == "M2":
                                c["status"] = "FAIL"
                    res.content = json.dumps(env, ensure_ascii=False)
                return res

        orch = Orchestrator(self.store, self.corpus, llm=WrongOnM2(GT), max_workers=2)
        run_id = orch.start_run("t1-led-street-lighting")
        run = orch.execute(run_id)
        self.assertEqual(run["status"], "awaiting_approval", run.get("error"))
        snap = build_snapshot(self.store, self.corpus, run_id)
        m2 = next(c for c in snap["bidders"]["B1"]["compliance"]["checks"] if c["requirement_id"] == "M2")
        self.assertEqual(m2["model_status"], "FAIL")
        self.assertEqual(m2["effective_status"], "PASS")
        self.assertTrue(m2["auto_checked"])
        self.assertTrue(snap["bidders"]["B1"]["compliant"])

    def test_unsupported_quote_is_downgraded(self):
        class Lying(FakeLLM):
            def chat(self, **kw):
                res = super().chat(**kw)
                if kw.get("role") == "compliance":
                    env = json.loads(res.content)
                    if env.get("action") == "final":
                        for c in env["final"]["checks"]:
                            c["evidence_quote"] = "this quote is completely made up by the model"
                    res.content = json.dumps(env, ensure_ascii=False)
                return res

        orch = Orchestrator(self.store, self.corpus, llm=Lying(GT), max_workers=2)
        run_id = orch.start_run("t2-school-meals")
        run = orch.execute(run_id)
        self.assertEqual(run["status"], "awaiting_approval", run.get("error"))
        snap = build_snapshot(self.store, self.corpus, run_id)
        for rec in snap["bidders"].values():
            for chk in rec["compliance"]["checks"]:
                self.assertFalse(chk["quote_verified"])
                self.assertEqual(chk["effective_status"], "UNCLEAR")
            self.assertEqual(rec["disqualified_by"], [])
            self.assertTrue(rec["has_unclear"])
        self.assertEqual(snap["scoreboard"]["confidence"], "low")


if __name__ == "__main__":
    unittest.main()
