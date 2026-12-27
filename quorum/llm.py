"""Resilient Adaption chat client for Quorum.

Production concerns handled here, in one place:
  * retries with exponential backoff + jitter on 429 / 5xx / network errors;
  * model fallback chain (primary -> cheaper / smaller models) when a model keeps failing;
  * per-model circuit breaker so a dead model stops burning latency for the rest of the run;
  * content-addressed cache: a resumed or repeated call never pays twice;
  * per-run credit + call budget (BudgetExceeded stops the run before it overspends);
  * append-only ledger of tokens, credits and latency for every call.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from . import config


class TransportError(Exception):
    def __init__(self, status: int | None, body: str, retryable: bool = True, retry_after: float | None = None):
        super().__init__(f"HTTP {status}: {body[:300]}" if status else f"network error: {body[:300]}")
        self.status = status
        self.body = body
        self.retryable = retryable
        self.retry_after = retry_after


class LLMError(Exception):
    pass


@dataclass
class LLMResult:
    content: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    credits: float = 0.0
    latency_s: float = 0.0
    attempts: int = 1
    cached: bool = False
    fallback_used: bool = False
    requested_model: str | None = None
    extra: dict = field(default_factory=dict)


def default_transport(url: str, headers: dict, body: bytes, timeout: float) -> dict:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = ""
        try:
            raw = e.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            pass
        retry_after = None
        try:
            ra = e.headers.get("Retry-After") if e.headers else None
            retry_after = float(ra) if ra else None
        except Exception:  # noqa: BLE001
            retry_after = None
        retryable = e.code in (408, 409, 425, 429, 500, 502, 503, 504)
        raise TransportError(e.code, raw, retryable=retryable, retry_after=retry_after) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise TransportError(None, str(e), retryable=True) from None


class CircuitBreaker:
    def __init__(self, threshold: int):
        self.threshold = threshold
        self.failures: dict[str, int] = {}
        self._lock = threading.Lock()

    def is_open(self, model: str) -> bool:
        with self._lock:
            return self.failures.get(model, 0) >= self.threshold

    def record_failure(self, model: str) -> None:
        with self._lock:
            self.failures[model] = self.failures.get(model, 0) + 1

    def record_success(self, model: str) -> None:
        with self._lock:
            self.failures[model] = 0


class LLMClient:
    def __init__(self, store, api_key: str | None = None, *, transport=default_transport,
                 role_models: dict | None = None, fallbacks: dict | None = None,
                 max_attempts: int | None = None, backoff_base: float | None = None,
                 breaker_threshold: int | None = None, timeout: float | None = None,
                 url: str | None = None, sleep=time.sleep):
        self.store = store
        self.api_key = api_key if api_key is not None else os.environ.get("ADAPTION_API_KEY", "")
        self.transport = transport
        self.role_models = dict(config.ROLE_MODELS if role_models is None else role_models)
        self.fallbacks = dict(config.FALLBACKS if fallbacks is None else fallbacks)
        self.max_attempts = config.MAX_ATTEMPTS_PER_MODEL if max_attempts is None else max_attempts
        self.backoff_base = config.BACKOFF_BASE_S if backoff_base is None else backoff_base
        self.breaker = CircuitBreaker(config.CIRCUIT_BREAKER_THRESHOLD if breaker_threshold is None else breaker_threshold)
        self.timeout = config.HTTP_TIMEOUT_S if timeout is None else timeout
        self.url = url or config.CHAT_URL
        self.sleep = sleep

    # ------------------------------------------------------------------
    def _chain(self, requested: str) -> list[str]:
        chain = [requested]
        for m in self.fallbacks.get(requested, []):
            if m not in chain:
                chain.append(m)
        return chain

    @staticmethod
    def cache_key(model: str, messages: list[dict], temperature: float, max_tokens: int) -> str:
        blob = json.dumps({"m": model, "t": temperature, "x": max_tokens, "msgs": messages},
                          ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def chat(self, *, role: str, messages: list[dict], max_tokens: int | None = None,
             temperature: float = 0.0, run_id: str | None = None, step_key: str | None = None,
             budget=None, model: str | None = None, use_cache: bool = True) -> LLMResult:
        requested = model or self.role_models.get(role, config.WORKER_MODEL)
        max_tokens = max_tokens or config.ROLE_MAX_TOKENS.get(role, 2000)
        chain = self._chain(requested)

        if use_cache:
            for candidate in chain[:1]:
                key = self.cache_key(candidate, messages, temperature, max_tokens)
                hit = self.store.cache_get(key)
                if hit:
                    res = LLMResult(content=hit["content"], model=hit["model"], prompt_tokens=hit["prompt_tokens"],
                                    completion_tokens=hit["completion_tokens"], credits=0.0, latency_s=0.0,
                                    attempts=0, cached=True, requested_model=requested)
                    self.store.record_llm_call(run_id, step_key, role, hit["model"], hit["prompt_tokens"],
                                               hit["completion_tokens"], 0.0, 0.0, 0, True)
                    return res

        prompt_est = sum(config.estimate_tokens(m.get("content", "")) for m in messages) + 16
        last_error: Exception | None = None
        tried: list[str] = []
        for mi, model_id in enumerate(chain):
            if self.breaker.is_open(model_id):
                tried.append(f"{model_id}:circuit-open")
                continue
            est = config.credits_for(model_id, prompt_est, max_tokens)
            reserved = 0.0
            if budget is not None:
                budget.reserve(est)
                reserved = est
            ok = False
            attempts_here = 0
            for attempt in range(1, self.max_attempts + 1):
                attempts_here = attempt
                body = json.dumps({
                    "model": model_id, "messages": messages,
                    "max_tokens": max_tokens, "temperature": temperature,
                }).encode("utf-8")
                headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
                t0 = time.time()
                try:
                    payload = self.transport(self.url, headers, body, self.timeout)
                    latency = round(time.time() - t0, 3)
                    msg = payload["choices"][0]["message"]
                    content = msg.get("content")
                    if content is None or not str(content).strip():
                        raise TransportError(None, "empty content (reasoning budget likely exhausted)", retryable=False)
                    usage = payload.get("usage") or {}
                    pt = int(usage.get("prompt_tokens") or prompt_est)
                    ct = int(usage.get("completion_tokens") or 0)
                    credits = config.credits_for(model_id, pt, ct)
                    if budget is not None:
                        budget.settle(reserved, credits)
                        reserved = 0.0
                    self.breaker.record_success(model_id)
                    if use_cache:
                        self.store.cache_put(self.cache_key(model_id, messages, temperature, max_tokens),
                                             model_id, str(content), pt, ct)
                    self.store.record_llm_call(run_id, step_key, role, model_id, pt, ct, credits,
                                               latency, attempts_here, False)
                    ok = True
                    return LLMResult(content=str(content), model=model_id, prompt_tokens=pt,
                                     completion_tokens=ct, credits=credits, latency_s=latency,
                                     attempts=attempts_here, fallback_used=mi > 0, requested_model=requested,
                                     extra={"finish_reason": payload["choices"][0].get("finish_reason"),
                                            "id": payload.get("id")})
                except TransportError as e:
                    last_error = e
                    if e.retryable and attempt < self.max_attempts:
                        delay = e.retry_after or (self.backoff_base * (2 ** (attempt - 1)) + random.uniform(0, 0.5))
                        self.sleep(min(delay, 20.0))
                        continue
                    break
                except (KeyError, IndexError, ValueError) as e:  # malformed payload
                    last_error = LLMError(f"malformed response from {model_id}: {e}")
                    break
            # this model is exhausted
            if budget is not None and reserved:
                budget.settle(reserved, 0.0)
            if not ok:
                self.breaker.record_failure(model_id)
                tried.append(f"{model_id}:failed")
        raise LLMError(f"all models failed for role '{role}' ({'; '.join(tried)}): {last_error}")
