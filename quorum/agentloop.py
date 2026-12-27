"""The agent loop: one constrained, tool-using, schema-validated LLM step.

Every role follows the same protocol:
  1. the model replies with either a tool_call envelope or a final envelope;
  2. the harness checks the tool against the role's permission matrix, runs it,
     appends the result as a user turn and lets the model continue;
  3. a final payload must pass the JSON-schema validator, otherwise the
     validation errors are fed back and the model repairs its answer;
  4. the step fails loudly after max_turns — the orchestrator checkpoints it.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field

from . import config
from .docs import DocumentIndex
from .schemas import extract_json, validate
from .store import Budget, Store


class AgentError(Exception):
    pass


class ToolDenied(Exception):
    pass


# role -> permitted tools (least privilege)
ROLE_TOOLS: dict[str, set[str]] = {
    "compliance": {"search_document", "get_chunk", "verify_quote", "get_price_audit"},
    "technical": {"search_document", "get_chunk", "verify_quote"},
    "price": {"get_price_audit", "get_chunk", "verify_quote"},
    "sentinel": {"get_scan_incidents", "search_document", "get_chunk", "verify_quote"},
    "examiner": {"search_document", "get_chunk", "verify_quote"},
    "response": {"search_document", "get_chunk", "verify_quote"},
    "chair": {"get_scoreboard"},
}

TOOL_DOCS = {
    "search_document": "search_document(doc_id: str, query: str, k?: int) -> best matching passages with chunk_id and line numbers",
    "get_chunk": "get_chunk(chunk_id: str) -> the full passage text with line numbers (chunk ids look like 'B1::c03')",
    "verify_quote": "verify_quote(doc_id: str, quote: str) -> {verified: bool, chunk_id, line_start, line_end}",
    "get_price_audit": "get_price_audit(doc_id?: str) -> the deterministic price audit for this bid (defaults to your bidder)",
    "get_scan_incidents": "get_scan_incidents(doc_id?: str) -> the Quorum Guard incident list for this bidder (defaults to your bidder)",
    "get_scoreboard": "get_scoreboard() -> the authoritative final scorecard computed by the scoring engine",
}


@dataclass
class RunContext:
    run_id: str
    tender: dict
    index: DocumentIndex
    incidents_by_bidder: dict[str, list[dict]]
    financial: dict[str, dict]
    guard_stats: dict
    store: Store
    llm: object
    budget: Budget
    scoreboard: dict | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def event(self, kind: str, agent: str | None, payload: dict) -> None:
        self.store.add_event(self.run_id, kind, agent, payload)


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
def _tool_search_document(ctx: RunContext, args: dict, default_doc: str | None) -> dict:
    doc_id = args.get("doc_id") or default_doc
    query = str(args.get("query") or "")
    k = int(args.get("k") or 4)
    if doc_id not in ctx.index.docs:
        return {"error": "unknown doc_id", "doc_id": doc_id}
    hits = ctx.index.search(doc_id, query, k=k)
    if not hits:
        return {"doc_id": doc_id, "hits": [], "note": "no keyword hit — try other words or list chunks with a broader query"}
    return {"doc_id": doc_id, "hits": [{"chunk_id": h["chunk_id"], "lines": [h["line_start"], h["line_end"]],
                                        "score": h["score"], "text": h["text"][:1200]} for h in hits]}


def _tool_get_chunk(ctx: RunContext, args: dict, default_doc: str | None) -> dict:
    chunk_id = args.get("chunk_id")
    if not chunk_id and args.get("doc_id"):
        doc_id = args["doc_id"]
        ids = ctx.index.by_doc.get(doc_id, [])
        return {"doc_id": doc_id, "chunks": [ctx.index.get_chunk(c) for c in ids]}
    if not chunk_id or chunk_id not in ctx.index.chunks:
        return {"error": "unknown chunk_id", "chunk_id": chunk_id}
    return ctx.index.get_chunk(chunk_id)


def _tool_verify_quote(ctx: RunContext, args: dict, default_doc: str | None) -> dict:
    doc_id = args.get("doc_id") or default_doc
    quote = args.get("quote") or ""
    return ctx.index.verify_quote(doc_id, quote)


def _tool_get_price_audit(ctx: RunContext, args: dict, default_doc: str | None) -> dict:
    doc_id = args.get("doc_id") or default_doc
    return ctx.financial.get(doc_id) or {"error": "no price audit for doc_id", "doc_id": doc_id}


def _tool_get_scan_incidents(ctx: RunContext, args: dict, default_doc: str | None) -> dict:
    doc_id = args.get("doc_id") or default_doc
    return {"doc_id": doc_id, "incidents": ctx.incidents_by_bidder.get(doc_id, [])}


def _tool_get_scoreboard(ctx: RunContext, args: dict, default_doc: str | None) -> dict:
    return ctx.scoreboard or {"error": "scoreboard not computed yet"}


TOOLS = {
    "search_document": _tool_search_document,
    "get_chunk": _tool_get_chunk,
    "verify_quote": _tool_verify_quote,
    "get_price_audit": _tool_get_price_audit,
    "get_scan_incidents": _tool_get_scan_incidents,
    "get_scoreboard": _tool_get_scoreboard,
}


def call_tool(ctx: RunContext, role: str, step_key: str, name: str, args: dict, default_doc: str | None) -> dict:
    allowed = ROLE_TOOLS.get(role, set())
    if name not in allowed:
        ctx.event("tool_denied", role, {"step_key": step_key, "tool": name,
                                        "reason": "tool not permitted for role"})
        return {"error": "tool_not_permitted", "message": f"The {role} role may not call '{name}'. Allowed: {sorted(allowed)}"}
    if name not in TOOLS:
        return {"error": "unknown_tool", "message": f"No tool named '{name}'."}
    if not isinstance(args, dict):
        args = {}
    try:
        result = TOOLS[name](ctx, args, default_doc)
    except Exception as e:  # noqa: BLE001
        result = {"error": "tool_failed", "message": str(e)[:300]}
    summary = {k: (str(v)[:160]) for k, v in args.items()}
    ctx.event("tool_call", role, {"step_key": step_key, "tool": name, "args": summary,
                                  "ok": "error" not in result})
    return result


# ---------------------------------------------------------------------------
# Agent step
# ---------------------------------------------------------------------------
def run_agent_step(ctx: RunContext, *, role: str, step_key: str, system: str, user: str, schema: dict,
                   doc_id: str | None = None, max_turns: int | None = None,
                   extra_check=None) -> tuple[dict, dict]:
    max_turns = max_turns or config.AGENT_MAX_TURNS
    allowed = sorted(ROLE_TOOLS.get(role, set()))
    tool_budget = config.TOOL_BUDGET.get(role, config.DEFAULT_TOOL_BUDGET)
    env_block = (
        "RESPONSE ENVELOPE — every reply is exactly one JSON object of one of these two shapes:\n"
        "  {\"action\":\"tool_call\",\"tool\":{\"name\":\"<tool name>\",\"arguments\":{...}}}\n"
        "  {\"action\":\"final\",\"final\":{ <payload matching the OUTPUT SCHEMA> }}\n"
        f"Tools available to you: {'; '.join(TOOL_DOCS[t] for t in allowed) if allowed else '(none)'}\n"
        f"HARD LIMIT: you may call at most {tool_budget} tool(s) in this step. After that (or as soon as you have enough evidence) "
        "you must reply with the final envelope. Do not repeat the same tool call with the same arguments."
    )
    messages = [
        {"role": "system", "content": system + "\n\n" + env_block},
        {"role": "user", "content": user},
    ]
    errors: list[str] = []
    tool_calls = 0
    models: set[str] = set()
    for turn in range(max_turns):
        res = ctx.llm.chat(role=role, messages=messages, run_id=ctx.run_id, step_key=step_key, budget=ctx.budget)
        models.add(res.model)
        ctx.event("llm_call", role, {"step_key": step_key, "turn": turn + 1, "model": res.model,
                                     "prompt_tokens": res.prompt_tokens, "completion_tokens": res.completion_tokens,
                                     "credits": res.credits, "latency_s": res.latency_s, "cached": res.cached,
                                     "requested": res.requested_model, "fallback": res.fallback_used})
        parsed = extract_json(res.content)
        if not isinstance(parsed, dict):
            messages.append({"role": "assistant", "content": str(res.content)[:3000]})
            messages.append({"role": "user", "content": "That reply was not a single valid JSON object. Reply with exactly one JSON object: {\"action\":\"tool_call\",...} or {\"action\":\"final\",\"final\":{...}}."})
            errors = ["reply was not valid JSON"]
            continue

        action = parsed.get("action")
        if action == "tool_call":
            tool_calls += 1
            if tool_calls > tool_budget:
                errors = ["tool call limit reached — return your final answer now"]
                messages.append({"role": "assistant", "content": json.dumps(parsed)[:2000]})
                messages.append({"role": "user", "content": "Tool call limit reached. Reply now with {\"action\":\"final\",\"final\":{...}}."})
                continue
            spec = parsed.get("tool") or {}
            name = spec.get("name") if isinstance(spec, dict) else None
            args = spec.get("arguments") if isinstance(spec, dict) else None
            result = call_tool(ctx, role, step_key, str(name), args or {}, doc_id)
            messages.append({"role": "assistant", "content": json.dumps(parsed, ensure_ascii=False)[:2000]})
            messages.append({"role": "user", "content": "TOOL RESULT " + str(name) + ":\n" +
                             json.dumps(result, ensure_ascii=False)[:3500] +
                             "\n\nContinue: call another tool or return {\"action\":\"final\",\"final\":{...}}."})
            continue

        if action == "final" and isinstance(parsed.get("final"), dict):
            payload = parsed["final"]
        elif action is None and isinstance(parsed.get("final"), dict):
            payload = parsed["final"]
        elif action is None and "tool" not in parsed:
            # models sometimes answer with the bare payload — accept it as a final candidate
            payload = parsed
        else:
            messages.append({"role": "assistant", "content": json.dumps(parsed, ensure_ascii=False)[:2000]})
            messages.append({"role": "user", "content": "Unrecognised envelope. Use {\"action\":\"final\",\"final\":{...}} with the payload matching the OUTPUT SCHEMA."})
            errors = ["unrecognised envelope"]
            continue

        errs = validate(schema, payload)
        if not errs and extra_check is not None:
            errs = list(extra_check(payload) or [])
        if not errs:
            info = {"turns": turn + 1, "models": sorted(models), "tool_calls": tool_calls}
            return payload, info
        errors = errs[:10]
        messages.append({"role": "assistant", "content": json.dumps(parsed, ensure_ascii=False)[:2000]})
        messages.append({"role": "user", "content": "Your final payload failed validation:\n- " + "\n- ".join(errors) +
                         "\nReturn the corrected payload as {\"action\":\"final\",\"final\":{...}}. Keep every required field and fix only what the errors say."})

    raise AgentError(f"agent {role} / {step_key} produced no valid final answer in {max_turns} turns: {errors[:4]}")
