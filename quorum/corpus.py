"""Tender corpus loader (benchmark dossiers)."""
from __future__ import annotations

import json
import os


class Corpus:
    def __init__(self, tenders_dir: str):
        self.dir = tenders_dir
        self._tenders: dict[str, dict] = {}
        if os.path.isdir(tenders_dir):
            for name in sorted(os.listdir(tenders_dir)):
                if name.endswith(".json"):
                    with open(os.path.join(tenders_dir, name), encoding="utf-8") as f:
                        t = json.load(f)
                    self._tenders[t["id"]] = t

    def ids(self) -> list[str]:
        return list(self._tenders)

    def tender(self, tender_id: str) -> dict:
        if tender_id not in self._tenders:
            raise KeyError(f"unknown tender '{tender_id}'")
        return self._tenders[tender_id]

    def list_tenders(self) -> list[dict]:
        out = []
        for t in self._tenders.values():
            out.append({
                "id": t["id"], "title": t["title"], "buyer": t["buyer"],
                "estimated_value_usd": t["estimated_value_usd"],
                "mandatory_requirements": len(t["mandatory_requirements"]),
                "criteria": len(t["criteria"]),
                "bidders": [{"id": b["id"], "name": b["name"], "words": len(b["doc"].split())} for b in t["bidders"]],
                "documents": 1 + len(t["bidders"]),
            })
        return out
