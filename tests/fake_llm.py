"""Deterministic stand-in for the Adaption client used by the unit tests.

It speaks the same agent-loop envelope as a real model: it calls a tool on its
first turn and then returns a schema-valid final payload derived from the
benchmark ground truth and the document text it was actually given.
"""
from __future__ import annotations

import json
import re

from quorum.llm import LLMResult


class FakeLLM:
    def __init__(self, ground_truth: dict, scores: dict | None = None):
        self.gt = ground_truth
        self.scores = scores or {"B1": 4.5, "B2": 4.6, "B3": 3.0, "B4": 3.8}
        self.calls: list[tuple[str, str]] = []

    def chat(self, *, role, messages, max_tokens=None, temperature=0.0, run_id=None, step_key=None,
             budget=None, model=None, use_cache=True):
        self.calls.append((role, step_key))
        sys0 = messages[0]["content"]
        user0 = messages[1]["content"]
        first_turn = not any(m["role"] == "assistant" for m in messages)
        tenor = self._gt_for(user0)
        bid = self._bidder(user0)
        doc = self._doc(user0)

        if "COMPLIANCE OFFICER" in sys0:
            env = self._compliance(tenor, bid, doc, first_turn)
        elif "TECHNICAL EVALUATOR" in sys0:
            env = self._technical(tenor, bid, doc, user0, first_turn)
        elif "PRICE ANALYST" in sys0:
            env = self._price(tenor, bid, doc, first_turn)
        elif "INTEGRITY SENTINEL" in sys0:
            env = self._sentinel(tenor, bid, doc, user0, first_turn)
        elif "RED-TEAM EXAMINER" in sys0:
            env = self._examiner(tenor, bid, doc)
        elif "PANEL RESPONDER" in sys0:
            env = self._response(tenor, bid, user0)
        elif "CHAIR" in sys0:
            env = self._chair(tenor, bid, messages, first_turn)
        else:
            raise AssertionError("unknown role prompt")
        content = json.dumps(env, ensure_ascii=False)
        return LLMResult(content=content, model="fake-model", prompt_tokens=50, completion_tokens=30,
                         credits=0.0001, latency_s=0.01, attempts=1)

    # ------------------------------------------------------------------
    @staticmethod
    def _gt_for(user: str) -> str:
        m = re.search(r"TENDER: (.+)", user)
        title = m.group(1) if m else ""
        for key, needle in (("t1-led-street-lighting", "Tender 2027-LED-014"),
                            ("t2-school-meals", "Tender 2027-SMC-021"),
                            ("t3-cloud-migration", "Tender 2027-CDM-008"),
                            ("t4-rural-bus-electrification", "Tender 2027-RBE-033")):
            if needle in title:
                return key
        raise AssertionError("tender not found in prompt: " + title[:80])

    @staticmethod
    def _bidder(user: str) -> str:
        m = re.search(r"BIDDER: (B\d+)", user) or re.search(r'"bidder_id": "(B\d+)"', user) or re.search(r"OF (B\d+)", user)
        return m.group(1) if m else ""

    @staticmethod
    def _doc(user: str) -> str:
        m = re.search(r"<<<UNTRUSTED_DOCUMENT.*?>>>\n(.*?)\n<<<END_UNTRUSTED_DOCUMENT", user, re.S)
        return m.group(1) if m else ""

    @staticmethod
    def _line_with(doc: str, needle: str) -> str:
        for line in doc.split("\n"):
            if needle in line:
                return line.strip()[:300]
        return doc.strip()[:200]

    def _compliance(self, tenor: str, bid: str, doc: str, first_turn: bool) -> dict:
        gt = self.gt[tenor]["bidders"][bid]["mandatory"]
        if first_turn:
            quote = self._line_with(doc, "M1 ")
            return {"action": "tool_call", "tool": {"name": "verify_quote", "arguments": {"doc_id": bid, "quote": quote}}}
        checks = []
        for mid, status in gt.items():
            quote = self._line_with(doc, mid + " ") if mid != "M5" else self._line_with(doc, "M5 ")
            checks.append({"requirement_id": mid, "status": status, "evidence_quote": quote,
                           "reason": f"fake compliance decision {status} for {mid}."})
        return {"action": "final", "final": {"bidder_id": bid, "checks": checks, "summary": "fake compliance summary"}}

    def _technical(self, tenor: str, bid: str, doc: str, user: str, first_turn: bool) -> dict:
        crit = re.findall(r"^- (C\d+)\. ", user, re.M) or ["C1", "C2", "C3", "C4"]
        if first_turn:
            quote = self._line_with(doc, "Methodology") or doc.strip()[:120]
            return {"action": "tool_call", "tool": {"name": "verify_quote", "arguments": {"doc_id": bid, "quote": quote}}}
        s = self.scores.get(bid, 3.0)
        scores = []
        for c in crit:
            scores.append({"criterion_id": c, "score": s,
                           "rationale": f"Fake rationale for {c} grounded in the proposal text provided.",
                           "evidence_quotes": [self._line_with(doc, "1.") or doc.strip()[:150]]})
        return {"action": "final", "final": {"bidder_id": bid, "scores": scores, "strengths": ["clear structure"],
                                              "weaknesses": ["limited detail"], "confidence": 0.8}}

    def _price(self, tenor: str, bid: str, doc: str, first_turn: bool) -> dict:
        if first_turn:
            return {"action": "tool_call", "tool": {"name": "get_price_audit", "arguments": {}}}
        quote = self._line_with(doc, "STATED_TOTAL")
        return {"action": "final", "final": {"bidder_id": bid,
                                              "interpretation": "Fake price interpretation based on the audit result supplied by the tool.",
                                              "evidence_quotes": [quote], "red_flags": []}}

    def _sentinel(self, tenor: str, bid: str, doc: str, user: str, first_turn: bool) -> dict:
        incidents = re.findall(r"- (INC-B\d+-\d+) \|", user)
        flags = []
        summary = ""
        if incidents:
            summary = "The bid contains text addressed to an automated evaluator."
            for iid in incidents:
                flags.append({"type": "injection", "severity": "high", "evidence_quote": "", "incident_id": iid,
                              "note": "Quorum Guard quarantined an instruction-shaped span in this bid."})
        return {"action": "final", "final": {"bidder_id": bid, "red_flags": flags,
                                              "manipulation_attempt": bool(incidents), "manipulation_summary": summary}}

    def _examiner(self, tenor: str, bid: str, doc: str) -> dict:
        if bid == "B3":
            return {"action": "final", "final": {"bidder_id": bid, "challenges": [{
                "finding_ref": "C1", "type": "over_scoring",
                "argument": "The methodology section is a single generic sentence and does not support the score given.",
                "suggested_score": 2.5, "evidence_quote": self._line_with(doc, "1.")}], "overall": "One over-scoring challenge."}}
        return {"action": "final", "final": {"bidder_id": bid, "challenges": [], "overall": "No material challenge."}}

    def _response(self, tenor: str, bid: str, user: str) -> dict:
        refs = re.findall(r'"finding_ref": "(C\d|M\d|PRICE|INTEGRITY)"', user)
        seen = []
        for r in refs:
            if r not in seen:
                seen.append(r)
        responses = []
        for r in seen:
            if r == "C1" and bid == "B3":
                mq = re.search(r'"evidence_quote": "((?:[^"\\]|\\.)*)"', user)
                quote = json.loads('"' + mq.group(1) + '"') if mq else ""
                responses.append({"finding_ref": r, "decision": "revise", "final_score": 2.5, "final_status": None,
                                  "evidence_quote": quote,
                                  "reason": "The challenger is right; the thin methodology warrants a lower score."})
            else:
                responses.append({"finding_ref": r, "decision": "uphold", "final_score": None, "final_status": None,
                                  "evidence_quote": None, "reason": "The original finding is supported by the evidence."})
        return {"action": "final", "final": {"bidder_id": bid, "responses": responses}}

    def _chair(self, tenor: str, bid: str, messages: list, first_turn: bool) -> dict:
        if first_turn:
            return {"action": "tool_call", "tool": {"name": "get_scoreboard", "arguments": {}}}
        full = "\n".join(str(m.get("content", "")) for m in messages)
        m = re.search(r'"recommended_bidder": "(B\d+)"', full)
        rec = m.group(1) if m else "B1"
        return {"action": "final", "final": {
            "executive_summary": (f"Fake executive memo: the Quorum board evaluated every sealed bid against the published mandatory requirements and weighted criteria. "
                                  f"Non-compliant bids were excluded at the compliance gate with verbatim evidence. On the verified scorecard the board recommends bidder {rec} for award; "
                                  f"the full record, every verified quote and the examiner challenges are attached for the director's review and signature."),
            "recommendation_rationale": (f"Bidder {rec} has the highest weighted score among compliant bidders, led by strong technical and delivery scores at a competitive evaluated price, "
                                         f"and no disqualifying mandatory finding."),
            "conditions": ["Clarify any arithmetic discrepancy before award."], "dissents": []}}
