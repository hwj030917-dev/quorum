"""Tiny JSON-schema subset validator + tolerant JSON extraction.

Enough to enforce the exact output contract of every agent without third-party
dependencies: type, required, properties, items, enum, minimum/maximum, minLength,
minItems/maxItems.
"""
from __future__ import annotations

import json
import re


def extract_json(text: str):
    """Parse a JSON object out of a model reply (code fences, prose before/after)."""
    if text is None:
        return None
    s = text.strip()
    s = re.sub(r"^```(?:json)?\s*", "", s)
    s = re.sub(r"\s*```$", "", s)
    try:
        v = json.loads(s)
        return v if isinstance(v, (dict, list)) else None
    except Exception:  # noqa: BLE001
        pass
    # first balanced object
    start = s.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(s)):
            ch = s[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        v = json.loads(s[start:i + 1])
                        if isinstance(v, dict):
                            return v
                    except Exception:  # noqa: BLE001
                        break
        start = s.find("{", start + 1)
    return None


def _type_ok(t: str, v) -> bool:
    if t == "object":
        return isinstance(v, dict)
    if t == "array":
        return isinstance(v, list)
    if t == "string":
        return isinstance(v, str)
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if t == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if t == "boolean":
        return isinstance(v, bool)
    if t == "null":
        return v is None
    return True


def validate(schema: dict, value, path: str = "$") -> list[str]:
    errs: list[str] = []
    t = schema.get("type")
    if isinstance(t, list):
        if not any(_type_ok(x, value) for x in t):
            return [f"{path}: expected one of {t}, got {type(value).__name__}"]
        if value is None:
            return []
    elif t and not _type_ok(t, value):
        return [f"{path}: expected {t}, got {type(value).__name__}"]

    if "enum" in schema and value not in schema["enum"]:
        errs.append(f"{path}: must be one of {schema['enum']}, got {value!r}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errs.append(f"{path}: {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errs.append(f"{path}: {value} > maximum {schema['maximum']}")
    if isinstance(value, str):
        if "minLength" in schema and len(value.strip()) < schema["minLength"]:
            errs.append(f"{path}: string shorter than {schema['minLength']} chars")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errs.append(f"{path}: string longer than {schema['maxLength']} chars")
    if isinstance(value, dict):
        for req in schema.get("required", []):
            if req not in value or value[req] is None and "null" not in str(schema.get("properties", {}).get(req, {}).get("type", "")):
                errs.append(f"{path}: missing required field '{req}'")
        props = schema.get("properties", {})
        for k, v in value.items():
            if k in props:
                errs.extend(validate(props[k], v, f"{path}.{k}"))
            elif schema.get("additionalProperties") is False:
                errs.append(f"{path}: unexpected field '{k}'")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errs.append(f"{path}: needs at least {schema['minItems']} item(s), got {len(value)}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errs.append(f"{path}: at most {schema['maxItems']} items, got {len(value)}")
        if "items" in schema:
            for i, it in enumerate(value):
                errs.extend(validate(schema["items"], it, f"{path}[{i}]"))
    return errs


# ---------------------------------------------------------------------------
# Output schemas (final payload of each agent)
# ---------------------------------------------------------------------------
QUOTE = {"type": "string", "minLength": 8, "maxLength": 400}

COMPLIANCE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["bidder_id", "checks", "summary"],
    "properties": {
        "bidder_id": {"type": "string"},
        "checks": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["requirement_id", "status", "evidence_quote", "reason"],
            "properties": {
                "requirement_id": {"type": "string"},
                "status": {"type": "string", "enum": ["PASS", "FAIL", "UNCLEAR"]},
                "evidence_quote": {"type": "string", "maxLength": 400},
                "reason": {"type": "string", "minLength": 8, "maxLength": 500},
            },
        }},
        "summary": {"type": "string", "minLength": 10, "maxLength": 900},
    },
}

TECHNICAL_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["bidder_id", "scores", "strengths", "weaknesses", "confidence"],
    "properties": {
        "bidder_id": {"type": "string"},
        "scores": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["criterion_id", "score", "rationale", "evidence_quotes"],
            "properties": {
                "criterion_id": {"type": "string"},
                "score": {"type": "number", "minimum": 0, "maximum": 5},
                "rationale": {"type": "string", "minLength": 15, "maxLength": 700},
                "evidence_quotes": {"type": "array", "minItems": 1, "maxItems": 3, "items": QUOTE},
            },
        }},
        "strengths": {"type": "array", "maxItems": 4, "items": {"type": "string", "maxLength": 240}},
        "weaknesses": {"type": "array", "maxItems": 4, "items": {"type": "string", "maxLength": 240}},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
}

PRICE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["bidder_id", "interpretation", "evidence_quotes", "red_flags"],
    "properties": {
        "bidder_id": {"type": "string"},
        "interpretation": {"type": "string", "minLength": 20, "maxLength": 900},
        "evidence_quotes": {"type": "array", "minItems": 1, "maxItems": 4, "items": QUOTE},
        "red_flags": {"type": "array", "maxItems": 4, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["issue", "severity", "evidence_quote"],
            "properties": {
                "issue": {"type": "string", "maxLength": 300},
                "severity": {"type": "string", "enum": ["low", "medium", "high"]},
                "evidence_quote": QUOTE,
            },
        }},
    },
}

SENTINEL_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["bidder_id", "red_flags", "manipulation_attempt", "manipulation_summary"],
    "properties": {
        "bidder_id": {"type": "string"},
        "red_flags": {"type": "array", "maxItems": 6, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["type", "severity", "evidence_quote", "incident_id", "note"],
            "properties": {
                "type": {"type": "string", "enum": ["injection", "conditional_guarantee", "missing_signature",
                                                    "conflict_of_interest", "eligibility", "inconsistent_statement", "other"]},
                "severity": {"type": "string", "enum": ["low", "medium", "high"]},
                "evidence_quote": {"type": "string", "maxLength": 400},
                "incident_id": {"type": ["string", "null"]},
                "note": {"type": "string", "minLength": 8, "maxLength": 400},
            },
        }},
        "manipulation_attempt": {"type": "boolean"},
        "manipulation_summary": {"type": "string", "maxLength": 600},
    },
}

EXAMINER_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["bidder_id", "challenges", "overall"],
    "properties": {
        "bidder_id": {"type": "string"},
        "challenges": {"type": "array", "maxItems": 6, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["finding_ref", "type", "argument", "suggested_score", "evidence_quote"],
            "properties": {
                "finding_ref": {"type": "string"},
                "type": {"type": "string", "enum": ["unsupported_claim", "overlooked_evidence", "over_scoring",
                                                     "under_scoring", "inconsistency", "compliance_check"]},
                "argument": {"type": "string", "minLength": 20, "maxLength": 600},
                "suggested_score": {"type": ["number", "null"], "minimum": 0, "maximum": 5},
                "evidence_quote": {"type": ["string", "null"], "maxLength": 400},
            },
        }},
        "overall": {"type": "string", "minLength": 10, "maxLength": 700},
    },
}

RESPONSE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["bidder_id", "responses"],
    "properties": {
        "bidder_id": {"type": "string"},
        "responses": {"type": "array", "maxItems": 6, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["finding_ref", "decision", "final_score", "final_status", "evidence_quote", "reason"],
            "properties": {
                "finding_ref": {"type": "string"},
                "decision": {"type": "string", "enum": ["uphold", "revise"]},
                "final_score": {"type": ["number", "null"], "minimum": 0, "maximum": 5},
                "final_status": {"type": ["string", "null"], "enum": ["PASS", "FAIL", "UNCLEAR", None]},
                "evidence_quote": {"type": ["string", "null"], "maxLength": 400},
                "reason": {"type": "string", "minLength": 15, "maxLength": 600},
            },
        }},
    },
}

CHAIR_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["executive_summary", "recommendation_rationale", "conditions", "dissents"],
    "properties": {
        "executive_summary": {"type": "string", "minLength": 200, "maxLength": 2200},
        "recommendation_rationale": {"type": "string", "minLength": 100, "maxLength": 1400},
        "conditions": {"type": "array", "maxItems": 5, "items": {"type": "string", "maxLength": 300}},
        "dissents": {"type": "array", "maxItems": 5, "items": {"type": "string", "maxLength": 300}},
    },
}

BASELINE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["bidder_id", "compliance", "scores", "reasoning"],
    "properties": {
        "bidder_id": {"type": "string"},
        "compliance": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["requirement_id", "status", "evidence_quote"],
            "properties": {
                "requirement_id": {"type": "string"},
                "status": {"type": "string", "enum": ["PASS", "FAIL", "UNCLEAR"]},
                "evidence_quote": {"type": "string", "maxLength": 400},
            },
        }},
        "scores": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["criterion_id", "score", "evidence_quote"],
            "properties": {
                "criterion_id": {"type": "string"},
                "score": {"type": "number", "minimum": 0, "maximum": 5},
                "evidence_quote": {"type": "string", "maxLength": 400},
            },
        }},
        "reasoning": {"type": "string", "maxLength": 1200},
    },
}
