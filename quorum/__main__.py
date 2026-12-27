"""Quorum command line.

  python3 -m quorum run --tender t1-led-street-lighting
  python3 -m quorum resume <run_id>
  python3 -m quorum approve <run_id> --by "Procurement Director" --note "Reviewed"
  python3 -m quorum report <run_id> --md out/report.md
  python3 -m quorum serve --port 8787
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from .corpus import Corpus
from .llm import LLMClient
from .orchestrator import Orchestrator
from .reporting import build_snapshot, render_report_md
from .store import Store

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _defaults(args) -> tuple[str, str]:
    db = args.db or os.environ.get("QUORUM_DB") or os.path.join(ROOT, "data", "quorum.db")
    tenders = args.tenders or os.environ.get("QUORUM_TENDERS") or os.path.join(ROOT, "benchmark", "tenders")
    return db, tenders


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="quorum", description="Quorum — autonomous tender evaluation board")
    ap.add_argument("--db", default=None, help="SQLite path (default data/quorum.db)")
    ap.add_argument("--tenders", default=None, help="tender corpus directory (default benchmark/tenders)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="run the full board on one tender")
    p_run.add_argument("--tender", required=True)
    p_run.add_argument("--max-credits", type=float, default=None)
    p_run.add_argument("--workers", type=int, default=4)
    p_run.add_argument("--json", action="store_true")
    p_run.add_argument("--md", default=None, help="write the Markdown report to this path")

    p_res = sub.add_parser("resume", help="resume an interrupted/failed run from its last checkpoint")
    p_res.add_argument("run_id")
    p_res.add_argument("--workers", type=int, default=4)
    p_res.add_argument("--md", default=None)

    p_app = sub.add_parser("approve", help="human sign-off: seal the recommendation")
    p_app.add_argument("run_id")
    p_app.add_argument("--by", required=True)
    p_app.add_argument("--note", default="")

    p_rep = sub.add_parser("report", help="print / save the Markdown report of a run")
    p_rep.add_argument("run_id")
    p_rep.add_argument("--md", default=None)
    p_rep.add_argument("--json", action="store_true")

    p_srv = sub.add_parser("serve", help="start the web app + JSON API")
    p_srv.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8787")))
    p_srv.add_argument("--host", default=os.environ.get("QUORUM_HOST", "127.0.0.1"))

    p_list = sub.add_parser("tenders", help="list the built-in tender dossiers")
    p_list.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    db, tenders = _defaults(args)
    store = Store(db)
    corpus = Corpus(tenders)

    if args.cmd == "tenders":
        rows = corpus.list_tenders()
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=1))
        else:
            for t in rows:
                print(f"- {t['id']}: {t['title']} | USD {t['estimated_value_usd']:,} | "
                      f"{t['mandatory_requirements']} mandatory, {t['criteria']} criteria, {len(t['bidders'])} bidders")
        return 0

    if args.cmd == "run":
        orch = Orchestrator(store, corpus, llm=LLMClient(store), max_credits=args.max_credits, max_workers=args.workers)
        run_id = orch.start_run(args.tender)
        print(f"run {run_id} started for {args.tender}", flush=True)
        run = orch.execute(run_id)
        print(f"status: {run['status']} · credits: {run['credits_spent']} · calls: {run['llm_calls']}")
        if run.get("error"):
            print("error:", run["error"])
        snap = build_snapshot(store, corpus, run_id)
        if args.json:
            print(json.dumps(snap, ensure_ascii=False, indent=1))
        else:
            md = render_report_md(snap)
            if args.md:
                os.makedirs(os.path.dirname(os.path.abspath(args.md)), exist_ok=True)
                with open(args.md, "w", encoding="utf-8") as f:
                    f.write(md)
                print("report written to", args.md)
            else:
                print(md)
        return 0 if run["status"] in ("awaiting_approval", "approved") else 1

    if args.cmd == "resume":
        orch = Orchestrator(store, corpus, llm=LLMClient(store), max_workers=args.workers)
        run = orch.execute(args.run_id)
        print(f"status: {run['status']} · credits: {run['credits_spent']} · calls: {run['llm_calls']}")
        if run.get("error"):
            print("error:", run["error"])
        if args.md and run["status"] in ("awaiting_approval", "approved"):
            snap = build_snapshot(store, corpus, args.run_id)
            with open(args.md, "w", encoding="utf-8") as f:
                f.write(render_report_md(snap))
            print("report written to", args.md)
        return 0 if run["status"] in ("awaiting_approval", "approved") else 1

    if args.cmd == "approve":
        orch = Orchestrator(store, corpus)
        approval = orch.approve(args.run_id, args.by, args.note)
        print(json.dumps(approval, ensure_ascii=False))
        return 0

    if args.cmd == "report":
        snap = build_snapshot(store, corpus, args.run_id)
        if args.json:
            print(json.dumps(snap, ensure_ascii=False, indent=1))
        else:
            md = render_report_md(snap)
            if args.md:
                with open(args.md, "w", encoding="utf-8") as f:
                    f.write(md)
                print("report written to", args.md)
            else:
                print(md)
        return 0

    if args.cmd == "serve":
        from .server import serve
        serve(db, tenders, host=args.host, port=args.port)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
