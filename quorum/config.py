"""Quorum configuration: models, prices, role routing, budgets.

Prices are Adaption's published inference prices in credits per 1,000,000 tokens
(input, output), read from docs.adaptionlabs.ai/inference-stacks/models on 2026-12-27.
"""
from __future__ import annotations

import os

API_BASE = os.environ.get("ADAPTION_API_BASE", "https://api.prod.adaptionlabs.ai/api/v1").rstrip("/")
CHAT_URL = API_BASE + "/chat/completions"

# credits per 1M tokens: (input, output)
PRICES = {
    "gemma-4-31b-it": (0.09, 0.34),
    "gemma-4-26b-a4b-it": (0.077, 0.26),
    "glm-5.2": (1.40, 4.40),
    "qwen3.5-397b": (0.55, 3.50),
    "qwen4-35b-a3b": (0.06, 0.36),
    "deepseek-v4.1-flash-1017": (0.30, 1.20),
    "glm-5.3-flash": (0.15, 0.50),
    "nemotron-SEA-LION-v4.8-120b-a12b": (0.08, 0.45),
    "qwen-SEA-LION-v5-397b-a17b-plus": (0.55, 3.50),
}

# When a model fails (5xx / 429 / timeout / error), the client falls back along this chain.
FALLBACKS = {
    "qwen3.5-397b": ["glm-5.3-flash", "gemma-4-31b-it", "qwen4-35b-a3b"],
    "glm-5.3-flash": ["gemma-4-31b-it", "qwen4-35b-a3b", "gemma-4-26b-a4b-it"],
    "gemma-4-31b-it": ["qwen4-35b-a3b", "gemma-4-26b-a4b-it", "glm-5.3-flash"],
    "qwen4-35b-a3b": ["gemma-4-31b-it", "gemma-4-26b-a4b-it", "glm-5.3-flash"],
    "gemma-4-26b-a4b-it": ["gemma-4-31b-it", "qwen4-35b-a3b", "glm-5.3-flash"],
    "deepseek-v4.1-flash-1017": ["glm-5.3-flash", "gemma-4-31b-it"],
    "glm-5.2": ["qwen3.5-397b", "glm-5.3-flash", "gemma-4-31b-it"],
}

WORKER_MODEL = os.environ.get("QUORUM_MODEL_WORKER", "gemma-4-31b-it")
JUDGE_MODEL = os.environ.get("QUORUM_MODEL_JUDGE", "qwen3.5-397b")

# Role -> primary model. (Every role falls back along FALLBACKS.)
ROLE_MODELS = {
    "compliance": WORKER_MODEL,
    "technical": WORKER_MODEL,
    "price": WORKER_MODEL,
    "sentinel": WORKER_MODEL,
    "examiner": JUDGE_MODEL,
    "response": WORKER_MODEL,
    "chair": JUDGE_MODEL,
    "baseline": WORKER_MODEL,
}

# Generous output ceilings: reasoning models (qwen3.5-397b, deepseek) spend completion
# tokens on hidden reasoning before emitting their JSON.
ROLE_MAX_TOKENS = {
    "compliance": 3000,
    "technical": 3500,
    "price": 1600,
    "sentinel": 2200,
    "examiner": 7000,
    "response": 3500,
    "chair": 7000,
    "baseline": 3500,
}

DEFAULT_MAX_CREDITS = float(os.environ.get("QUORUM_MAX_CREDITS", "2.0"))
DEFAULT_MAX_LLM_CALLS = int(os.environ.get("QUORUM_MAX_LLM_CALLS", "260"))

# Retry / resilience defaults
HTTP_TIMEOUT_S = float(os.environ.get("QUORUM_HTTP_TIMEOUT", "120"))
MAX_ATTEMPTS_PER_MODEL = int(os.environ.get("QUORUM_MAX_ATTEMPTS", "3"))
BACKOFF_BASE_S = float(os.environ.get("QUORUM_BACKOFF_BASE", "1.5"))
CIRCUIT_BREAKER_THRESHOLD = int(os.environ.get("QUORUM_BREAKER_THRESHOLD", "3"))
AGENT_MAX_TURNS = int(os.environ.get("QUORUM_AGENT_MAX_TURNS", "10"))
# hard cap on tool calls per agent step (role -> n); default below
TOOL_BUDGET = {"compliance": 4, "technical": 4, "price": 2, "sentinel": 3, "examiner": 3, "response": 3, "chair": 1}
DEFAULT_TOOL_BUDGET = 4


def credits_for(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    pin, pout = PRICES.get(model, (0.30, 1.0))
    return round((prompt_tokens * pin + completion_tokens * pout) / 1_000_000.0, 6)


def estimate_tokens(text: str) -> int:
    """Cheap conservative token estimate (chars/4 + 8 per message overhead)."""
    return max(1, int(len(text) / 4) + 8)
