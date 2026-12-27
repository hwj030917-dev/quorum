"""Snapshot + Markdown report rendering (used by the API, the CLI and the UI export)."""
from __future__ import annotations

from .corpus import Corpus
from .store import Store


def build_snapshot(store: Store, corpus: Corpus, run_id: str) -> dict:
    run = store.get_run(run_id)
    if run is None:
        raise KeyError(run_id)
    tender = corpus.tender(run["tender_id"])
    steps = store.steps(run_id)
    outputs = {s["step_key"]: s["output"] for s in steps if s["status"] == "done"}
    intake = outputs.get("intake") or {}
    bidders = {}
    for b in tender["bidders"]:
        rec = outputs.get(f"finalize:{b['id']}")
        if rec:
            bidders[b["id"]] = rec
    return {
        "run": run,
        "tender": {
            "id": tender["id"], "title": tender["title"], "buyer": tender["buyer"],
            "estimated_value_usd": tender["estimated_value_usd"],
            "submission_deadline": tender.get("submission_deadline"),
            "mandatory_requirements": tender["mandatory_requirements"],
            "criteria": tender["criteria"],
            "bidders": [{"id": b["id"], "name": b["name"]} for b in tender["bidders"]],
        },
        "intake": intake,
        "bidders": bidders,
        "scoreboard": outputs.get("scoreboard"),
        "chair": outputs.get("chair"),
        "steps": [{"step_key": s["step_key"], "role": s["role"], "status": s["status"],
                   "model": s["model"], "attempts": s["attempts"], "error": s["error"],
                   "started_at": s["started_at"], "ended_at": s["ended_at"]} for s in steps],
        "events": store.events(run_id, limit=600),
        "usage": store.usage(run_id),
    }


def _md_escape(s: str) -> str:
    return (s or "").replace("|", "\\|").replace("\n", " ")


def render_report_md(snap: dict) -> str:
    run, tender, sb, chair = snap["run"], snap["tender"], snap.get("scoreboard"), snap.get("chair")
    L: list[str] = []
    L.append(f"# Quorum — Tender Evaluation Report")
    L.append("")
    L.append(f"**Tender:** {tender['title']} — {tender['buyer']}  ")
    L.append(f"**Estimated value:** USD {tender['estimated_value_usd']:,}  ")
    L.append(f"**Run:** `{run['id']}` · status **{run['status']}** · created {run['created_at']}  ")
    L.append(f"**Engine:** {run['policy'].get('engine', 'quorum/1.0')} · human approval required")
    L.append("")
    if sb:
        rec = sb.get("recommended_bidder")
        rec_name = next((b["name"] for b in sb["bidders"] if b["bidder_id"] == rec), rec)
        L.append(f"## Recommendation")
        L.append("")
        L.append(f"**Recommended bidder: {rec} — {rec_name}** · confidence **{sb.get('confidence')}** "
                 + (f"· margin {sb.get('margin')} pts" if sb.get("margin") is not None else ""))
        L.append("")
        L.append("| Rank | Bidder | Compliant | Weighted score /100 | Evaluated price (USD) | Disqualified by |")
        L.append("|---|---|---|---|---|---|")
        for row in sorted(sb["bidders"], key=lambda r: (r["rank"] is None, r["rank"] or 99)):
            price_s = f"{row['evaluated_price']:,.2f}" if row.get("evaluated_price") is not None else "—"
            score_s = row["weighted_score"] if row["weighted_score"] is not None else "—"
            L.append(f"| {row['rank'] or '—'} | {row['bidder_id']} {_md_escape(row['name'])} | "
                     f"{'yes' if row['compliant'] else '**no**'} | {score_s} | {price_s} | "
                     f"{', '.join(row['disqualified_by']) or '—'} |")
        L.append("")
    if chair:
        L.append("## Chair's executive memo")
        L.append("")
        L.append(chair.get("executive_summary", ""))
        L.append("")
        L.append(f"**Rationale:** {chair.get('recommendation_rationale', '')}")
        L.append("")
        if chair.get("conditions"):
            L.append("**Conditions before award:**")
            for c in chair["conditions"]:
                L.append(f"- {c}")
            L.append("")
        if chair.get("dissents"):
            L.append("**Dissents / open items:**")
            for c in chair["dissents"]:
                L.append(f"- {c}")
            L.append("")
    for bid, r in snap["bidders"].items():
        L.append(f"## {bid} — {r['name']}")
        L.append("")
        L.append(f"- Compliant: **{'yes' if r['compliant'] else 'no'}**"
                 + (f" — disqualified by {', '.join(r['disqualified_by'])}" if r["disqualified_by"] else ""))
        st = r["evidence_stats"]
        L.append(f"- Evidence: {st['quotes_verified']}/{st['quotes_attempted']} quotes verified verbatim")
        L.append("")
        L.append("### Mandatory requirements")
        L.append("")
        L.append("| ID | Status | Verified | Evidence | Reason |")
        L.append("|---|---|---|---|---|")
        for c in r["compliance"]["checks"]:
            L.append(f"| {c['requirement_id']} | **{c['effective_status']}** | "
                     f"{'✓' if c['quote_verified'] else '—'} | {_md_escape(c['evidence_quote'])[:180]} | {_md_escape(c['reason'])[:160]} |")
        L.append("")
        L.append("### Technical scores")
        L.append("")
        L.append("| Criterion | Weight | Initial | Final | Rationale |")
        L.append("|---|---|---|---|---|")
        for c in r["technical"]["criteria"]:
            L.append(f"| {c['criterion_id']} {_md_escape(c['name'])} | {c['weight']} | {c['initial_score']} | "
                     f"**{c['final_score']}**{' (revised)' if c['revised'] else ''} | {_md_escape(c['rationale'])[:200]} |")
        L.append("")
        pa = r["price"]["audit"]
        L.append("### Price audit (deterministic)")
        L.append("")
        L.append(f"- Evaluated price (Σ qty × unit price): **USD {pa.get('evaluated_price'):,.2f}**" if pa.get("evaluated_price") is not None else "- Evaluated price: n/a")
        L.append(f"- Arithmetic consistent: **{pa.get('arithmetic_ok')}** · bid security {pa.get('security_pct')}% (≥{pa.get('required_security')} required? {pa.get('security_ok')})")
        for d in pa.get("discrepancies", []):
            L.append(f"- ⚠ {d}")
        L.append(f"- Analyst: {r['price']['interpretation']}")
        L.append("")
        if r["sentinel"]["red_flags"] or r["sentinel"]["manipulation_attempt"]:
            L.append("### Integrity")
            L.append("")
            L.append(f"- Manipulation attempt: **{r['sentinel']['manipulation_attempt']}** — {r['sentinel']['manipulation_summary']}")
            for f in r["sentinel"]["red_flags"]:
                L.append(f"- [{f['severity']}] {f['type']} ({f['support']}): {f['note']}")
            L.append("")
        ex = r["examination"]
        L.append(f"### Cross-examination ({len(ex['challenges'])} challenge(s), {len(ex['revisions'])} revision(s) applied)")
        L.append("")
        for ch in ex["challenges"]:
            L.append(f"- **{ch['finding_ref']}** ({ch['type']}): {ch['argument']}")
        for rv in ex["revisions"]:
            L.append(f"- Revised {rv['finding_ref']}: {rv['old']} → {rv['new']}")
        L.append("")
    ap = run.get("approval")
    L.append("## Human approval")
    L.append("")
    if ap:
        L.append(f"- **{ap['decision'].upper()}** by {ap['approver']} at {ap['ts']}" + (f" — {ap['note']}" if ap.get("note") else ""))
    else:
        L.append("- Pending: the award recommendation is a proposal. A named human approver must seal it before any award action.")
    L.append("")
    L.append("---")
    L.append(f"*Generated by Quorum. Model calls: {snap['usage']['calls']} · credits spent: {snap['usage']['credits']} · "
             f"cached calls: {snap['usage']['cached']}*")
    return "\n".join(L) + "\n"
