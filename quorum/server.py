"""Quorum web app + JSON API (standard library only).

  GET  /                          the single-page app (web/)
  GET  /api/health                liveness + configuration
  GET  /api/tenders               tender dossiers
  GET  /api/tenders/<id>          one tender with its bid documents
  POST /api/runs                  {"tender_id": ...} -> start a board run (async)
  GET  /api/runs                  recent runs
  GET  /api/runs/<id>             snapshot: steps, findings, scorecard, chair memo, events
  GET  /api/runs/<id>/events?after=N   event tail for live polling
  POST /api/runs/<id>/approve     {"approver": ..., "note": ...} -> human sign-off
  GET  /api/runs/<id>/report.md   Markdown report
  GET  /api/usage                 ledger totals
"""
from __future__ import annotations

import json
import mimetypes
import os
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import config
from .corpus import Corpus
from .llm import LLMClient
from .orchestrator import Orchestrator
from .reporting import build_snapshot, render_report_md
from .store import Store

WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")


class App:
    def __init__(self, db_path: str, tenders_dir: str, max_workers: int = 4):
        self.store = Store(db_path)
        self.corpus = Corpus(tenders_dir)
        self.max_workers = max_workers
        self.active: set[str] = set()
        self.lock = threading.Lock()

    def start_run(self, tender_id: str) -> str:
        orch = Orchestrator(self.store, self.corpus, llm=LLMClient(self.store), max_workers=self.max_workers)
        run_id = orch.start_run(tender_id)
        with self.lock:
            self.active.add(run_id)
        t = threading.Thread(target=self._execute, args=(run_id,), daemon=True, name=f"quorum-{run_id}")
        t.start()
        return run_id

    def _execute(self, run_id: str) -> None:
        try:
            orch = Orchestrator(self.store, self.corpus, llm=LLMClient(self.store), max_workers=self.max_workers)
            orch.execute(run_id)
        except Exception:  # noqa: BLE001
            self.store.set_run_status(run_id, "failed", traceback.format_exc()[-800:])
        finally:
            with self.lock:
                self.active.discard(run_id)

    def resume(self, run_id: str) -> None:
        with self.lock:
            if run_id in self.active:
                raise RuntimeError("run is already active")
            self.active.add(run_id)
        threading.Thread(target=self._execute, args=(run_id,), daemon=True).start()


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Quorum/1.0"

        def log_message(self, fmt, *args):  # quiet
            pass

        # ------------------------------------------------------------ utils
        def _send(self, code: int, obj, ctype="application/json; charset=utf-8"):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8") if not isinstance(obj, (bytes, str)) else (
                obj.encode("utf-8") if isinstance(obj, str) else obj)
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json_body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if not n:
                return {}
            try:
                return json.loads(self.rfile.read(n).decode("utf-8"))
            except Exception:  # noqa: BLE001
                return {}

        @staticmethod
        def _path_parts(path: str) -> list[str]:
            return [p for p in path.split("/") if p]

        # ------------------------------------------------------------- GET
        def do_GET(self):  # noqa: N802
            parsed = urlparse(self.path)
            path, q = parsed.path, parse_qs(parsed.query)
            try:
                if path.startswith("/api/"):
                    return self._api_get(path, q)
                return self._static(path)
            except Exception as e:  # noqa: BLE001
                return self._send(500, {"error": str(e), "trace": traceback.format_exc()[-600:]})

        def _static(self, path: str):
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            full = os.path.normpath(os.path.join(WEB_DIR, rel))
            if not full.startswith(WEB_DIR) or not os.path.isfile(full):
                return self._send(404, {"error": "not found"}, "application/json")
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml"):
                ctype += "; charset=utf-8"
            with open(full, "rb") as f:
                data = f.read()
            return self._send(200, data, ctype)

        def _api_get(self, path: str, q: dict):
            parts = self._path_parts(path)
            if path == "/api/health":
                return self._send(200, {
                    "ok": True, "engine": "quorum/1.0", "models": {"worker": config.WORKER_MODEL, "judge": config.JUDGE_MODEL},
                    "has_api_key": bool(os.environ.get("ADAPTION_API_KEY")), "tenders": len(app.corpus.ids()),
                    "max_credits": config.DEFAULT_MAX_CREDITS, "approval_required": True,
                })
            if path == "/api/tenders":
                return self._send(200, {"tenders": app.corpus.list_tenders()})
            if len(parts) == 3 and parts[1] == "tenders":
                t = app.corpus.tender(parts[2])
                return self._send(200, {k: v for k, v in t.items()})
            if path == "/api/runs":
                return self._send(200, {"runs": app.store.list_runs(40)})
            if len(parts) == 3 and parts[1] == "runs":
                snap = build_snapshot(app.store, app.corpus, parts[2])
                snap["active"] = parts[2] in app.active
                return self._send(200, snap)
            if len(parts) == 4 and parts[1] == "runs" and parts[3] == "events":
                after = int((q.get("after") or ["0"])[0])
                ev = app.store.events(parts[2], after_id=after)
                run = app.store.get_run(parts[2])
                return self._send(200, {"events": ev, "run": {k: run[k] for k in ("status", "credits_spent", "llm_calls", "error")} if run else None,
                                        "active": parts[2] in app.active})
            if len(parts) == 4 and parts[1] == "runs" and parts[3] == "report.md":
                snap = build_snapshot(app.store, app.corpus, parts[2])
                return self._send(200, render_report_md(snap), "text/markdown; charset=utf-8")
            if path == "/api/usage":
                return self._send(200, app.store.usage())
            return self._send(404, {"error": "unknown endpoint"})

        # ------------------------------------------------------------ POST
        def do_POST(self):  # noqa: N802
            path = urlparse(self.path).path
            parts = self._path_parts(path)
            body = self._json_body()
            try:
                if path == "/api/runs":
                    tid = body.get("tender_id")
                    if not tid:
                        return self._send(400, {"error": "tender_id is required"})
                    if not os.environ.get("ADAPTION_API_KEY"):
                        return self._send(503, {"error": "ADAPTION_API_KEY is not configured on the server. Set it in the environment and restart."})
                    try:
                        app.corpus.tender(tid)
                    except KeyError:
                        return self._send(404, {"error": f"unknown tender '{tid}'"})
                    run_id = app.start_run(tid)
                    return self._send(202, {"run_id": run_id, "status": "queued"})
                if len(parts) == 4 and parts[1] == "runs" and parts[3] == "approve":
                    approver = (body.get("approver") or "").strip()
                    if not approver:
                        return self._send(400, {"error": "approver is required — a named human must sign the award decision"})
                    orch = Orchestrator(app.store, app.corpus)
                    try:
                        approval = orch.approve(parts[2], approver, body.get("note") or "")
                    except Exception as e:  # noqa: BLE001
                        return self._send(409, {"error": str(e)})
                    return self._send(200, {"approval": approval})
                if len(parts) == 4 and parts[1] == "runs" and parts[3] == "resume":
                    try:
                        app.resume(parts[2])
                    except Exception as e:  # noqa: BLE001
                        return self._send(409, {"error": str(e)})
                    return self._send(202, {"run_id": parts[2], "status": "resuming"})
                return self._send(404, {"error": "unknown endpoint"})
            except Exception as e:  # noqa: BLE001
                return self._send(500, {"error": str(e), "trace": traceback.format_exc()[-600:]})

    return Handler


def serve(db_path: str, tenders_dir: str, host: str = "127.0.0.1", port: int = 8787):
    app = App(db_path, tenders_dir)
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    print(f"Quorum web app on http://{host}:{port}  (db={db_path}, tenders={tenders_dir})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
