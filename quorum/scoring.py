"""Deterministic arithmetic: price audit and weighted scorecard.

Agents never do the maths. They supply evidence, interpretations and scores;
these functions compute every number the report shows, so a reasoning slip in a
language model cannot change a price total, a disqualification or a ranking.
"""
from __future__ import annotations

from .docs import parse_financial

EPS = 0.005


def price_audit(financial: dict | None, estimated_value: float, min_security_pct: float) -> dict:
    """Recompute a bid's priced schedule from its quantity x unit-price lines."""
    if not financial:
        return {"available": False, "arithmetic_ok": None, "evaluated_price": None,
                "discrepancies": ["no financial schedule found in the document"]}
    items = financial["items"]
    line_errors = []
    computed_subtotal = 0.0
    for it in items:
        computed_line = round(it["qty"] * it["unit_price"], 2)
        computed_subtotal += computed_line
        if abs(computed_line - it["line_total"]) > EPS:
            line_errors.append({
                "code": it["code"], "description": it["description"], "qty": it["qty"],
                "unit_price": it["unit_price"], "qty_x_unit": computed_line,
                "stated_line_total": it["line_total"], "difference": round(it["line_total"] - computed_line, 2),
            })
    computed_subtotal = round(computed_subtotal, 2)
    stated_subtotal = financial.get("stated_subtotal")
    stated_total = financial.get("stated_total")
    subtotal_ok = stated_subtotal is not None and abs(computed_subtotal - stated_subtotal) <= EPS
    total_ok = (stated_subtotal is not None and stated_total is not None and abs(stated_total - stated_subtotal) <= EPS)

    discrepancies = []
    for e in line_errors:
        discrepancies.append(
            f"{e['code']}: qty {e['qty']:,.0f} x unit {e['unit_price']:,.2f} = {e['qty_x_unit']:,.2f}, "
            f"but the stated line total is {e['stated_line_total']:,.2f} (difference {e['difference']:,.2f})")
    if not subtotal_ok:
        discrepancies.append(
            f"stated subtotal {stated_subtotal:,.2f} != sum of qty x unit price {computed_subtotal:,.2f}"
            if stated_subtotal is not None else "stated subtotal is missing")
    if not total_ok:
        discrepancies.append(
            f"stated total {stated_total:,.2f} != stated subtotal {stated_subtotal:,.2f}"
            if stated_total is not None and stated_subtotal is not None else "stated total is missing")

    arith_ok = (not line_errors) and subtotal_ok and total_ok
    sec_amount = financial.get("bid_security_amount")
    if min_security_pct and min_security_pct > 0:
        required_security = round(estimated_value * min_security_pct / 100.0, 2)
        security_pct = round(sec_amount / estimated_value * 100.0, 3) if (sec_amount is not None and estimated_value) else None
        security_ok = sec_amount is not None and sec_amount + EPS >= required_security
    else:
        required_security, security_pct, security_ok = None, None, None

    return {
        "available": True,
        "item_count": len(items),
        "line_item_errors": line_errors,
        "computed_subtotal": computed_subtotal,
        "stated_subtotal": stated_subtotal,
        "stated_total": stated_total,
        "subtotal_ok": subtotal_ok,
        "total_ok": total_ok,
        "arithmetic_ok": arith_ok,
        "evaluated_price": computed_subtotal,
        "bid_security_amount": sec_amount,
        "required_security": required_security,
        "security_pct": security_pct,
        "security_ok": security_ok,
        "discrepancies": discrepancies,
    }


def compute_scorecard(tender: dict, bidders: dict[str, dict]) -> dict:
    """bidders: bidder_id -> {"name", "compliant", "disqualified_by", "scores": {cid: float}}"""
    criteria = tender["criteria"]
    max_score = float(tender.get("max_score", 5))
    quals = [c for c in criteria if c.get("kind", "qualitative") != "price"]
    price_c = next((c for c in criteria if c.get("kind") == "price"), None)

    compliant = [bid for bid, b in bidders.items() if b.get("compliant")]
    prices = {bid: bidders[bid].get("evaluated_price") for bid in compliant if bidders[bid].get("evaluated_price")}
    lowest = min(prices.values()) if prices else None

    rows = []
    for bid, b in bidders.items():
        row = {
            "bidder_id": bid, "name": b.get("name"), "compliant": bool(b.get("compliant")),
            "disqualified_by": b.get("disqualified_by", []),
            "evaluated_price": b.get("evaluated_price"),
            "criteria": [], "weighted_score": None, "rank": None,
        }
        if b.get("compliant"):
            total = 0.0
            for c in criteria:
                w = float(c["weight"])
                if c.get("kind") == "price":
                    sc = round(max_score * (lowest / b["evaluated_price"]), 2) if (lowest and b.get("evaluated_price")) else 0.0
                else:
                    sc = b.get("scores", {}).get(c["id"])
                    sc = None if sc is None else float(sc)
                pts = 0.0 if sc is None else (sc / max_score) * w * 100.0
                total += pts
                row["criteria"].append({"criterion_id": c["id"], "name": c["name"], "weight": w,
                                        "score": sc, "max_score": max_score, "points": round(pts, 2),
                                        "kind": c.get("kind", "qualitative")})
            row["weighted_score"] = round(total, 2)
        rows.append(row)

    ranked = sorted([r for r in rows if r["compliant"]], key=lambda r: -(r["weighted_score"] or 0))
    for i, r in enumerate(ranked, 1):
        r["rank"] = i

    recommendation = ranked[0]["bidder_id"] if ranked else None
    margin = round(ranked[0]["weighted_score"] - ranked[1]["weighted_score"], 2) if len(ranked) >= 2 else None
    unclear = sum(1 for b in bidders.values() if b.get("has_unclear"))
    if recommendation is None:
        confidence = "none"
    elif unclear > 0:
        confidence = "low"          # an unresolved gate can never be a confident recommendation
    elif margin is None:
        confidence = "medium"
    elif margin >= 6.0:
        confidence = "high"
    elif margin >= 2.5:
        confidence = "medium"
    else:
        confidence = "low"

    return {
        "tender_id": tender["id"],
        "criteria": [{"id": c["id"], "name": c["name"], "weight": c["weight"], "kind": c.get("kind", "qualitative")} for c in criteria],
        "bidders": rows,
        "recommended_bidder": recommendation,
        "margin": margin,
        "confidence": confidence,
        "lowest_compliant_price": lowest,
        "unclear_requirements": unclear,
        "price": price_c["id"] if price_c else None,
    }


_ = parse_financial
