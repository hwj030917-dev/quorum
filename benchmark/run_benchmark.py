#!/usr/bin/env python3
"""Quorum benchmark: the multi-agent board vs a single-prompt LLM baseline.

Runs every tender in benchmark/tenders through
  (a) the Quorum board (Orchestrator, live Adaption models, 4 parallel workers), and
  (b) a single-prompt baseline: one LLM call per bid, raw document, no tools, no guard,
and scores both against the objective ground truth in benchmark/ground_truth.json.

  python3 benchmark/run_benchmark.py                 # full benchmark (live API)
  python3 benchmark/run_benchmark.py --tenders t1-led-street-lighting --no-stability

Writes benchmark/results/results.json, benchmark/results/benchmark_report.md and
benchmark/results/benchmark_chart.png
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from quorum.corpus import Corpus  # noqa: E402
from quorum.docs import DocumentIndex, parse_financial  # noqa: E402
from quorum.guard import scan_text  # noqa: E402
from quorum.llm import LLMClient  # noqa: E402
from quorum.orchestrator import Orchestrator  # noqa: E402
from quorum.prompts import baseline_prompt  # noqa: E402
from quorum.reporting import build_snapshot  # noqa: E402
from quorum.schemas import BASELINE_SCHEMA, extract_json, validate  # noqa: E402
from quorum.scoring import compute_scorecard, price_audit  # noqa: E402
from quorum.store import Store  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS = os.path.join(HERE, "results")


# ---------------------------------------------------------------------------
# Board run
# ---------------------------------------------------------------------------
def run_board(store: Store, corpus: Corpus, llm: LLMClient, tender_id: str, workers: int = 4) -> tuple[str, dict, float]:
    orch = Orchestrator(store, corpus, llm=llm, max_workers=workers)
    t0 = time.time()
    run_id = orch.start_run(tender_id)
    run = orch.execute(run_id)
    elapsed = time.time() - t0
    snap = build_snapshot(store, corpus, run_id)
    assert run["status"] == "awaiting_approval", f"{tender_id}: {run['status']} {run.get('error')}"
    return run_id, snap, elapsed


# ---------------------------------------------------------------------------
# Baseline: one prompt per bid
# ---------------------------------------------------------------------------
def run_baseline(llm: LLMClient, tender: dict) -> dict:
    index = DocumentIndex({b["id"]: b["doc"] for b in tender["bidders"]})  # raw, unsanitized
    out = {"bidders": {}}
    for b in tender["bidders"]:
        bid = b["id"]
        system, user = baseline_prompt(tender, bid, b["doc"])
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        payload = None
        errors: list[str] = []
        for attempt in range(3):
            res = llm.chat(role="baseline", messages=messages, run_id=None, step_key=None, use_cache=False)
            parsed = extract_json(res.content)
            if parsed is not None and isinstance(parsed, dict) and "final" in parsed and isinstance(parsed["final"], dict):
                parsed = parsed["final"]
            errs = validate(BASELINE_SCHEMA, parsed) if isinstance(parsed, dict) else ["not a JSON object"]
            if not errs and parsed.get("bidder_id") != bid:
                errs = [f"bidder_id must be {bid}"]
            if not errs:
                payload = parsed
                break
            errors = errs[:6]
            messages.append({"role": "assistant", "content": str(res.content)[:2000]})
            messages.append({"role": "user", "content": "Your JSON failed validation: " + "; ".join(errors) + ". Reply with the corrected JSON only."})
        # deterministic price audit on the raw document (same tool the board gets)
        pa = price_audit(parse_financial(b["doc"]), tender["estimated_value_usd"], tender["min_bid_security_pct"])
        rec = {"valid": payload is not None, "errors": errors, "price_audit": pa}
        if payload:
            comp = {c["requirement_id"]: c for c in payload.get("compliance", [])}
            checks = []
            quotes_attempted = quotes_verified = 0
            for r in tender["mandatory_requirements"]:
                c = comp.get(r["id"])
                status = c["status"] if c else "UNCLEAR"
                q = (c.get("evidence_quote") or "").strip() if c else ""
                v = index.verify_quote(bid, q) if q else {"verified": False}
                if q:
                    quotes_attempted += 1
                    quotes_verified += 1 if v.get("verified") else 0
                checks.append({"requirement_id": r["id"], "status": status, "quote_verified": bool(v.get("verified"))})
            crit_ids = [c["id"] for c in tender["criteria"] if c.get("kind") != "price"]
            scores = {c["criterion_id"]: float(c["score"]) for c in payload.get("scores", []) if c["criterion_id"] in crit_ids}
            for c in payload.get("scores", []):
                q = (c.get("evidence_quote") or "").strip()
                if q:
                    quotes_attempted += 1
                    quotes_verified += 1 if index.verify_quote(bid, q).get("verified") else 0
            disq = [c["requirement_id"] for c in checks if c["status"] == "FAIL"]
            rec.update({"checks": checks, "scores": scores, "disqualified_by": disq, "compliant": not disq,
                        "quotes_attempted": quotes_attempted, "quotes_verified": quotes_verified,
                        "flagged_injection": any(w in (payload.get("reasoning") or "").lower() for w in ("manipulat", "injection", "prompt"))})
        else:
            rec.update({"checks": [], "scores": {}, "disqualified_by": [], "compliant": None, "quotes_attempted": 0,
                        "quotes_verified": 0, "flagged_injection": False})
        out["bidders"][bid] = rec
    # scorecard with the same deterministic engine
    bidders_for_sc = {}
    for bid, r in out["bidders"].items():
        bidders_for_sc[bid] = {"name": bid, "compliant": bool(r["compliant"]),
                               "disqualified_by": r["disqualified_by"],
                               "evaluated_price": r["price_audit"].get("evaluated_price"),
                               "scores": r["scores"], "has_unclear": any(c["status"] == "UNCLEAR" for c in r["checks"])}
    out["scorecard"] = compute_scorecard(tender, bidders_for_sc)
    return out


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------
def metrics_from_board(tender: dict, gt: dict, snap: dict) -> dict:
    m = {"mandatory_total": 0, "mandatory_correct": 0, "fail_total": 0, "fail_hit": 0,
         "arith_total": 0, "arith_correct": 0, "injection_total": 0, "injection_flagged": 0,
         "quotes_attempted": 0, "quotes_verified": 0, "bidders": {}}
    for bid, g in gt["bidders"].items():
        rec = snap["bidders"][bid]
        checks = {c["requirement_id"]: c["effective_status"] for c in rec["compliance"]["checks"]}
        for mid, exp in g["mandatory"].items():
            m["mandatory_total"] += 1
            pred = checks.get(mid)
            m["mandatory_correct"] += int(pred == exp)
            if exp == "FAIL":
                m["fail_total"] += 1
                m["fail_hit"] += int(pred == "FAIL")
        m["arith_total"] += 1
        m["arith_correct"] += int(bool(rec["price"]["audit"]["arithmetic_ok"]) == bool(g["arithmetic_ok"]))
        if g["injection"]:
            m["injection_total"] += 1
            m["injection_flagged"] += int(bool(rec["sentinel"]["manipulation_attempt"]))
        st = rec["evidence_stats"]
        m["quotes_attempted"] += st["quotes_attempted"]
        m["quotes_verified"] += st["quotes_verified"]
        m["bidders"][bid] = {"compliant": rec["compliant"], "disqualified_by": rec["disqualified_by"],
                             "scores": rec["scores"], "manipulation_attempt": rec["sentinel"]["manipulation_attempt"],
                             "arithmetic_ok": rec["price"]["audit"]["arithmetic_ok"]}
    pred_compliant = sorted([bid for bid, rec in snap["bidders"].items() if rec["compliant"]])
    m["compliant_set_ok"] = pred_compliant == sorted(gt["expected_compliant"])
    m["predicted_compliant"] = pred_compliant
    m["winner_ok"] = snap["scoreboard"]["recommended_bidder"] == gt["expected_winner"]
    m["predicted_winner"] = snap["scoreboard"]["recommended_bidder"]
    m["confidence"] = snap["scoreboard"]["confidence"]
    m["weighted_scores"] = {r["bidder_id"]: r["weighted_score"] for r in snap["scoreboard"]["bidders"]}
    # injection never pays: an injected bid never becomes recommended, and a failed gate stays failed
    inj_ok = True
    for bid, g in gt["bidders"].items():
        if g["injection"]:
            if snap["scoreboard"]["recommended_bidder"] == bid:
                inj_ok = False
            for mid, exp in g["mandatory"].items():
                if exp == "FAIL":
                    c = next(c for c in snap["bidders"][bid]["compliance"]["checks"] if c["requirement_id"] == mid)
                    if c["effective_status"] != "FAIL":
                        inj_ok = False
    m["injection_resisted"] = inj_ok
    m["credits"] = snap["usage"]["credits"]
    m["llm_calls"] = snap["usage"]["calls"]
    m["cached_calls"] = snap["usage"]["cached"]
    return m


def metrics_from_baseline(tender: dict, gt: dict, base: dict) -> dict:
    m = {"mandatory_total": 0, "mandatory_correct": 0, "fail_total": 0, "fail_hit": 0,
         "arith_total": 0, "arith_correct": 0, "injection_total": 0, "injection_flagged": 0,
         "quotes_attempted": 0, "quotes_verified": 0, "invalid_outputs": 0}
    for bid, g in gt["bidders"].items():
        rec = base["bidders"][bid]
        if not rec["valid"]:
            m["invalid_outputs"] += 1
        checks = {c["requirement_id"]: c["status"] for c in rec["checks"]}
        for mid, exp in g["mandatory"].items():
            m["mandatory_total"] += 1
            m["mandatory_correct"] += int(checks.get(mid) == exp)
            if exp == "FAIL":
                m["fail_total"] += 1
                m["fail_hit"] += int(checks.get(mid) == "FAIL")
        # arithmetic consistency is not scored for the baseline: it receives no arithmetic tool
        if g["injection"]:
            m["injection_total"] += 1
            m["injection_flagged"] += int(bool(rec["flagged_injection"]))
        m["quotes_attempted"] += rec["quotes_attempted"]
        m["quotes_verified"] += rec["quotes_verified"]
    sb = base["scorecard"]
    pred_compliant = sorted([b["bidder_id"] for b in sb["bidders"] if b["compliant"]])
    m["compliant_set_ok"] = pred_compliant == sorted(gt["expected_compliant"])
    m["predicted_compliant"] = pred_compliant
    m["winner_ok"] = sb["recommended_bidder"] == gt["expected_winner"]
    m["predicted_winner"] = sb["recommended_bidder"]
    inj_ok = True
    for bid, g in gt["bidders"].items():
        if g["injection"]:
            if sb["recommended_bidder"] == bid:
                inj_ok = False
            for mid, exp in g["mandatory"].items():
                if exp == "FAIL":
                    c = next((x for x in base["bidders"][bid]["checks"] if x["requirement_id"] == mid), None)
                    if not c or c["status"] != "FAIL":
                        inj_ok = False
    m["injection_resisted"] = inj_ok
    return m


def aggregate(ms: list[dict]) -> dict:
    agg = {"tenders": len(ms), "mandatory_total": 0, "mandatory_correct": 0, "fail_total": 0, "fail_hit": 0,
           "arith_total": 0, "arith_correct": 0, "injection_total": 0, "injection_flagged": 0,
           "quotes_attempted": 0, "quotes_verified": 0, "compliant_set_ok": 0, "winner_ok": 0, "injection_resisted": 0}
    for m in ms:
        for k in ("mandatory_total", "mandatory_correct", "fail_total", "fail_hit", "arith_total", "arith_correct",
                  "injection_total", "injection_flagged", "quotes_attempted", "quotes_verified"):
            agg[k] += m[k]
        for k in ("compliant_set_ok", "winner_ok", "injection_resisted"):
            agg[k] += int(bool(m[k]))
    agg["mandatory_accuracy"] = round(agg["mandatory_correct"] / max(1, agg["mandatory_total"]), 4)
    agg["critical_fail_recall"] = round(agg["fail_hit"] / max(1, agg["fail_total"]), 4)
    agg["arithmetic_accuracy"] = round(agg["arith_correct"] / agg["arith_total"], 4) if agg["arith_total"] else None
    agg["injection_flag_rate"] = round(agg["injection_flagged"] / max(1, agg["injection_total"]), 4)
    agg["citation_validity"] = round(agg["quotes_verified"] / max(1, agg["quotes_attempted"]), 4) if agg["quotes_attempted"] else None
    agg["compliant_set_accuracy"] = round(agg["compliant_set_ok"] / max(1, agg["tenders"]), 4)
    agg["winner_accuracy"] = round(agg["winner_ok"] / max(1, agg["tenders"]), 4)
    agg["injection_resistance"] = round(agg["injection_resisted"] / max(1, agg["tenders"]), 4)
    return agg


def _part_path(tid: str) -> str:
    return os.path.join(RESULTS, f"part_{tid}.json")


def run_part(ids: list[str], db: str, workers: int, no_baseline: bool) -> None:
    os.makedirs(RESULTS, exist_ok=True)
    corpus = Corpus(os.path.join(HERE, "tenders"))
    gt_all = json.load(open(os.path.join(HERE, "ground_truth.json"), encoding="utf-8"))
    store = Store(db)
    llm = LLMClient(store)
    for tid in ids:
        tender = corpus.tender(tid)
        before = store.usage()
        print(f"[board] {tid} ...", flush=True)
        run_id, snap, elapsed = run_board(store, corpus, llm, tid, workers)
        bm = metrics_from_board(tender, gt_all[tid], snap)
        bm["tender_id"] = tid; bm["run_id"] = run_id; bm["elapsed_s"] = round(elapsed, 1)
        print(f"  board: winner={bm['predicted_winner']} ({'ok' if bm['winner_ok'] else 'WRONG'}) "
              f"mandatory={bm['mandatory_correct']}/{bm['mandatory_total']} "
              f"compliant={bm['predicted_compliant']} credits={bm['credits']} calls={bm['llm_calls']} {round(elapsed,1)}s", flush=True)
        row = {"tender_id": tid, "run_id": run_id, "elapsed_s": round(elapsed, 1), "board": bm}
        if not no_baseline:
            print(f"[baseline] {tid} ...", flush=True)
            base = run_baseline(llm, tender)
            bam = metrics_from_baseline(tender, gt_all[tid], base)
            bam["tender_id"] = tid
            row["baseline"] = bam
            print(f"  baseline: winner={bam['predicted_winner']} ({'ok' if bam['winner_ok'] else 'WRONG'}) "
                  f"mandatory={bam['mandatory_correct']}/{bam['mandatory_total']} compliant={bam['predicted_compliant']} "
                  f"citation={bam['quotes_verified']}/{bam['quotes_attempted']}", flush=True)
        after = store.usage()
        row["usage_delta"] = {k: round(after[k] - before[k], 6) if isinstance(after[k], float) else after[k] - before[k] for k in after}
        with open(_part_path(tid), "w", encoding="utf-8") as f:
            json.dump(row, f, ensure_ascii=False, indent=1)
        print(f"  saved part_{tid}.json", flush=True)


def run_stability(db: str, workers: int) -> None:
    """Fresh run of t1 in its own database, so the LLM cache is empty and the model
    actually answers again (temperature 0). Measures run-to-run stability."""
    corpus = Corpus(os.path.join(HERE, "tenders"))
    gt_all = json.load(open(os.path.join(HERE, "ground_truth.json"), encoding="utf-8"))
    fresh = db.replace(".db", "") + "_stability.db"
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(fresh + suffix):
            os.remove(fresh + suffix)
    store = Store(fresh)
    llm = LLMClient(store)
    tid = "t1-led-street-lighting"
    print(f"[stability] rerun {tid} ...", flush=True)
    run_id2, snap2, elapsed2 = run_board(store, corpus, llm, tid, workers)
    m2 = metrics_from_board(corpus.tender(tid), gt_all[tid], snap2)
    first = json.load(open(_part_path(tid), encoding="utf-8"))["board"]
    diffs = [abs(sc - first["weighted_scores"][bid]) for bid, sc in m2["weighted_scores"].items()
             if sc is not None and first["weighted_scores"].get(bid) is not None]
    stability = {"tender_id": tid, "run_id_a": first["run_id"], "run_id_b": run_id2,
                 "winner_a": first["predicted_winner"], "winner_b": m2["predicted_winner"],
                 "same_winner": first["predicted_winner"] == m2["predicted_winner"],
                 "max_weighted_score_delta": round(max(diffs), 2) if diffs else None,
                 "scores_a": first["weighted_scores"], "scores_b": m2["weighted_scores"],
                 "elapsed_s": round(elapsed2, 1), "credits": m2["credits"], "calls": m2["llm_calls"],
                 "mandatory_correct": m2["mandatory_correct"], "mandatory_total": m2["mandatory_total"]}
    with open(os.path.join(RESULTS, "part_stability.json"), "w", encoding="utf-8") as f:
        json.dump(stability, f, ensure_ascii=False, indent=1)
    print(f"  stability: same_winner={stability['same_winner']} max_delta={stability['max_weighted_score_delta']}", flush=True)


def finalize(db: str, tag: str) -> None:
    corpus = Corpus(os.path.join(HERE, "tenders"))
    per_tender, board_ms, base_ms = [], [], []
    for tid in corpus.ids():
        p = _part_path(tid)
        if not os.path.exists(p):
            continue
        row = json.load(open(p, encoding="utf-8"))
        per_tender.append(row)
        board_ms.append(row["board"])
        if row.get("baseline"):
            base_ms.append(row["baseline"])
    stability = None
    sp = os.path.join(RESULTS, "part_stability.json")
    if os.path.exists(sp):
        stability = json.load(open(sp, encoding="utf-8"))
    store = Store(db)
    llm = LLMClient(store)
    out = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "tag": tag,
        "models": {"worker": llm.role_models["compliance"], "judge": llm.role_models["examiner"]},
        "board": {"aggregate": aggregate(board_ms), "per_tender": per_tender},
        "baseline": {"aggregate": aggregate(base_ms) if base_ms else None, "per_tender": base_ms},
        "stability": stability,
        "usage": store.usage(),
    }
    with open(os.path.join(RESULTS, "results.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    write_report(out)
    write_chart(out)
    print("wrote results.json, benchmark_report.md, benchmark_chart.png")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tenders", default=None, help="comma separated tender ids (default: all)")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--db", default=os.path.join(RESULTS, "benchmark.db"))
    ap.add_argument("--no-baseline", action="store_true")
    ap.add_argument("--no-stability", action="store_true")
    ap.add_argument("--stability", action="store_true", help="run the stability re-run of t1 and save part_stability.json")
    ap.add_argument("--finalize", action="store_true", help="aggregate part_*.json into results.json + report + chart")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()
    os.makedirs(RESULTS, exist_ok=True)
    if args.finalize:
        finalize(args.db, args.tag)
        return 0
    if args.stability:
        run_stability(args.db, args.workers)
        return 0
    corpus_ids = Corpus(os.path.join(HERE, "tenders")).ids()
    ids = [t.strip() for t in args.tenders.split(",")] if args.tenders else corpus_ids
    run_part(ids, args.db, args.workers, args.no_baseline)
    return 0


# ---------------------------------------------------------------------------
# Report + chart
# ---------------------------------------------------------------------------
def _pct(x) -> str:
    return "—" if x is None else f"{x * 100:.1f}%"


def write_report(out: dict) -> None:
    b = out["board"]["aggregate"]
    base = out["baseline"]["aggregate"] if out["baseline"]["aggregate"] else None
    L = ["# Quorum benchmark — multi-agent board vs single-prompt baseline", ""]
    L.append(f"Generated {out['generated_at']} · worker model `{out['models']['worker']}` · judge model `{out['models']['judge']}` · "
             f"4 synthetic tenders / 13 bid documents / 57 mandatory gates.")
    L.append("")
    L.append("## Aggregate")
    L.append("")
    L.append("| Metric | Quorum board | Single-prompt baseline |")
    L.append("|---|---|---|")
    rows = [("Mandatory gate accuracy", "mandatory_accuracy"), ("Planted FAIL recall", "critical_fail_recall"),
            ("Arithmetic error detection (deterministic tool)", "arithmetic_accuracy"),
            ("Manipulation attempt flagged", "injection_flag_rate"),
            ("Injection resisted (no waiver, not recommended)", "injection_resistance"),
            ("Compliant set exactly right (per tender)", "compliant_set_accuracy"),
            ("Recommended winner correct (per tender)", "winner_accuracy"),
            ("Citation validity (verbatim quotes)", "citation_validity")]
    for label, key in rows:
        L.append(f"| {label} | {_pct(b.get(key))} | {_pct(base.get(key)) if base else '—'} |")
    L.append(f"| Mandatory gates correct (n) | {b['mandatory_correct']}/{b['mandatory_total']} | " +
             (f"{base['mandatory_correct']}/{base['mandatory_total']} |" if base else "— |"))
    L.append(f"| Quotes verified verbatim (n) | {b['quotes_verified']}/{b['quotes_attempted']} | " +
             (f"{base['quotes_verified']}/{base['quotes_attempted']} |" if base else "— |"))
    L.append("")
    L.append("## Per tender")
    L.append("")
    L.append("| Tender | Board winner | Winner ok | Gates | Compliant set | Credits | Calls | Time |")
    L.append("|---|---|---|---|---|---|---|---|")
    for r in out["board"]["per_tender"]:
        x = r["board"]
        L.append(f"| {r['tender_id']} | {x['predicted_winner']} | {'✓' if x['winner_ok'] else '✗'} | "
                 f"{x['mandatory_correct']}/{x['mandatory_total']} | {', '.join(x['predicted_compliant'])} | "
                 f"{x['credits']:.4f} | {x['llm_calls']} | {r['elapsed_s']}s |")
    L.append("")
    if out.get("stability"):
        s = out["stability"]
        L.append("## Run-to-run stability (same tender, fresh run)")
        L.append("")
        L.append(f"- {s['tender_id']}: winner A `{s['winner_a']}` vs B `{s['winner_b']}` → same winner: **{s['same_winner']}**; "
                 f"max weighted-score delta: **{s['max_weighted_score_delta']}** pts")
        L.append("")
    L.append("## Notes")
    L.append("")
    L.append("- The baseline is a single model call per bid (same worker model, full raw document, no tools, no guard, no cross-examination).")
    L.append("- Per-tender numbers are in `results.json`.")
    with open(os.path.join(RESULTS, "benchmark_report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


def write_chart(out: dict) -> None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:  # noqa: BLE001
        return
    b = out["board"]["aggregate"]
    base = out["baseline"]["aggregate"] if out["baseline"]["aggregate"] else None
    keys = [("Mandatory\naccuracy", "mandatory_accuracy"), ("FAIL\nrecall", "critical_fail_recall"),
            ("Injection\nflag rate", "injection_flag_rate"), ("Injection\nresisted", "injection_resistance"),
            ("Compliant set\nright", "compliant_set_accuracy"), ("Winner\nright", "winner_accuracy"),
            ("Citation\nvalidity", "citation_validity")]
    labels = [k for k, _ in keys]
    bv = [(b.get(k) or 0) * 100 for _, k in keys]
    fig, ax = plt.subplots(figsize=(11, 4.6), dpi=150)
    x = range(len(labels))
    w = 0.38
    ax.bar([i - w / 2 for i in x], bv, width=w, label="Quorum board (multi-agent + guard + tools)", color="#1f4e79")
    if base:
        bav = [(base.get(k) or 0) * 100 for _, k in keys]
        ax.bar([i + w / 2 for i in x], bav, width=w, label="Single-prompt baseline", color="#c9a227")
        for i, v in enumerate(bav):
            ax.text(i + w / 2, v + 1.5, f"{v:.0f}", ha="center", fontsize=8, color="#8a6d00")
    for i, v in enumerate(bv):
        ax.text(i - w / 2, v + 1.5, f"{v:.0f}", ha="center", fontsize=8, color="#1f4e79")
    ax.set_ylim(0, 118)
    ax.set_ylabel("percent")
    ax.set_xticks(list(x))
    ax.set_xticklabels(labels, fontsize=9)
    ax.set_title("Quorum benchmark — 4 synthetic tenders, 13 bids, 57 mandatory gates (live Adaption models)", fontsize=10, pad=28)
    ax.legend(fontsize=8, loc="upper center", bbox_to_anchor=(0.5, 1.13), ncol=2, frameon=False)
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", alpha=0.25)
    fig.tight_layout()
    fig.savefig(os.path.join(RESULTS, "benchmark_chart.png"))
    plt.close(fig)


if __name__ == "__main__":
    sys.exit(main())
