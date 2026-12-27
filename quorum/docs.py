"""Document index: paragraph-aware chunking with line numbers, keyword search,
verbatim quote verification, and parsing of the financial schedule block.

No external dependencies — the whole module is the standard library.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, asdict

_QUOTE_MAP = {
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2018": "'", "\u2019": "'",
    "\u2013": "-", "\u2014": "-", "\u2212": "-", "\u00a0": " ", "\u2026": "...",
}


def norm_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    for a, b in _QUOTE_MAP.items():
        s = s.replace(a, b)
    s = re.sub(r"\s+", " ", s)
    return s.strip().lower()


_TOKEN_RE = re.compile(r"[a-z0-9]+")


def tokens(s: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(s.lower()) if len(t) >= 3]


@dataclass
class Chunk:
    chunk_id: str
    doc_id: str
    line_start: int
    line_end: int
    text: str

    def as_dict(self) -> dict:
        return asdict(self)


def build_chunks(doc_id: str, text: str, max_chars: int = 950) -> list[Chunk]:
    """Group the document into paragraph blocks, then merge blocks up to max_chars."""
    lines = text.split("\n")
    blocks: list[tuple[int, int, str]] = []
    cur_start, cur_lines = None, []
    for i, line in enumerate(lines, 1):
        if line.strip() == "":
            if cur_lines:
                blocks.append((cur_start, i - 1, "\n".join(cur_lines)))
                cur_lines = []
                cur_start = None
        else:
            if cur_start is None:
                cur_start = i
            cur_lines.append(line)
    if cur_lines:
        blocks.append((cur_start, len(lines), "\n".join(cur_lines)))

    chunks: list[Chunk] = []
    buf_start, buf_end, buf_text = None, None, ""
    n = 0
    for (s, e, t) in blocks:
        if buf_text and len(buf_text) + 1 + len(t) > max_chars:
            n += 1
            chunks.append(Chunk(f"{doc_id}::c{n:02d}", doc_id, buf_start, buf_end, buf_text))
            buf_start, buf_text = None, ""
        if buf_start is None:
            buf_start, buf_end, buf_text = s, e, t
        else:
            buf_end, buf_text = e, buf_text + "\n" + t
    if buf_text:
        n += 1
        chunks.append(Chunk(f"{doc_id}::c{n:02d}", doc_id, buf_start, buf_end, buf_text))
    return chunks


class DocumentIndex:
    def __init__(self, docs: dict[str, str]):
        self.docs = dict(docs)
        self.chunks: dict[str, Chunk] = {}
        self.by_doc: dict[str, list[str]] = {}
        self.norm_doc: dict[str, str] = {}
        self.norm_chunk: dict[str, str] = {}
        for doc_id, text in self.docs.items():
            chs = build_chunks(doc_id, text)
            self.by_doc[doc_id] = [c.chunk_id for c in chs]
            for c in chs:
                self.chunks[c.chunk_id] = c
                self.norm_chunk[c.chunk_id] = norm_text(c.text)
            self.norm_doc[doc_id] = norm_text(text)

    # ---- reading tools ---------------------------------------------------
    def get_chunk(self, chunk_id: str) -> dict | None:
        c = self.chunks.get(chunk_id)
        return c.as_dict() if c else None

    def search(self, doc_id: str, query: str, k: int = 4) -> list[dict]:
        q_terms = tokens(query)
        if not q_terms:
            return []
        ids = self.by_doc.get(doc_id, [])
        if not ids:
            return []
        # idf over the document's chunks
        scored = []
        for cid in ids:
            text = self.norm_chunk[cid]
            toks = tokens(text)
            score = 0.0
            for term in set(q_terms):
                tf = sum(1 for t in toks if t == term or t.startswith(term[: max(4, len(term) - 2)]))
                if tf:
                    score += (1.0 + math.log(1 + tf)) * (1.0 + math.log(1 + len(ids)))
            nq = norm_text(query)
            if len(nq) >= 6 and nq in text:
                score += 6.0
            if score > 0:
                scored.append((score, cid))
        scored.sort(reverse=True)
        out = []
        for sc, cid in scored[:k]:
            c = self.chunks[cid]
            out.append({"chunk_id": cid, "line_start": c.line_start, "line_end": c.line_end,
                        "score": round(sc, 2), "text": c.text})
        return out

    def verify_quote(self, doc_id: str, quote: str) -> dict:
        """Check a quote verbatim against the document (whitespace/case-normalised)."""
        if doc_id not in self.docs:
            return {"verified": False, "reason": "unknown document"}
        nq = norm_text(quote or "")
        if len(nq) < 8:
            return {"verified": False, "reason": "quote too short to verify (min 8 chars)"}
        # fragment-aware: allow "..." / "…" between verified fragments
        frags = [f.strip() for f in re.split(r"\.\.\.|…", nq) if f.strip()]
        if any(len(f) < 8 for f in frags):
            frags = [nq]
        nd = self.norm_doc[doc_id]
        ok_all = all(f in nd for f in frags)
        if not ok_all:
            return {"verified": False, "reason": "quote text not found verbatim in document"}
        # locate the first verifying chunk for the audit trail
        chunk = None
        for cid in self.by_doc[doc_id]:
            nc = self.norm_chunk[cid]
            if all(f in nc for f in frags):
                chunk = self.chunks[cid]
                break
        return {
            "verified": True,
            "doc_id": doc_id,
            "chunk_id": chunk.chunk_id if chunk else None,
            "line_start": chunk.line_start if chunk else None,
            "line_end": chunk.line_end if chunk else None,
            "normalized_quote": nq[:300],
            "fragments": len(frags),
        }

    def doc(self, doc_id: str) -> str:
        return self.docs[doc_id]


# ---------------------------------------------------------------------------
# Financial schedule parsing
# ---------------------------------------------------------------------------
_FIN_ITEM_RE = re.compile(
    r"^(L\d+)\s*\|\s*(.+?)\s*\|\s*qty=([\d,]+)\s*\|\s*unit=([\d,.]+)\s*\|\s*line_total=([\d,.]+)\s*$",
    re.M,
)
_NUM_RE = re.compile(r"^[\s$]*([\d,]+(?:\.\d+)?)")


def _num(s: str) -> float:
    return float(s.replace(",", "").replace("$", "").strip())


def _find_amount(text: str, label: str) -> float | None:
    m = re.search(rf"{label}\s*:\s*\$?\s*([\d,]+(?:\.\d+)?)", text)
    return _num(m.group(1)) if m else None


def parse_financial(text: str) -> dict | None:
    """Read the [FINANCIAL SCHEDULE] block of a bid document."""
    items = []
    for m in _FIN_ITEM_RE.finditer(text):
        items.append({
            "code": m.group(1),
            "description": m.group(2).strip(),
            "qty": _num(m.group(3)),
            "unit_price": _num(m.group(4)),
            "line_total": _num(m.group(5)),
        })
    if not items:
        return None
    return {
        "items": items,
        "bid_security_amount": _find_amount(text, "BID_SECURITY_AMOUNT"),
        "stated_subtotal": _find_amount(text, "STATED_SUBTOTAL"),
        "stated_total": _find_amount(text, "STATED_TOTAL"),
    }
