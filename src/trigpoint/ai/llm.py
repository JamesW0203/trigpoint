"""One structured-output call to the Claude API, with usage accounting.

The AI layer makes many small, independent, schema-shaped requests (one per
module, a few for directory names), so it calls the Messages API directly with
the official SDK instead of going through the pi agent: no Node runtime is
needed, requests run in parallel, and ``output_config.format`` guarantees the
reply is JSON matching our schema.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field

from trigpoint import config

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_EFFORT = "low"  # short, factual summaries; raise with TRIGPOINT_AI_EFFORT

# USD per million tokens (input, output), first-party API list prices.
PRICES = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.0, 40.0),
}
# Used for budget accounting when a model's price is unknown: the most expensive one above,
# so the budget still stops a run (it overstates the cost rather than ignoring it).
UNKNOWN_PRICE = (8.0, 40.0)
# Models that accept the server-side refusal fallback (others simply stop on a refusal).
FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class LLMError(RuntimeError):
    pass


class AuthError(LLMError):
    """The key is wrong or lacks access: every request would fail the same way."""


class ContentError(LLMError):
    """Caused by what was sent (refused, too long, malformed answer, rejected request): likely to
    happen again for the same content, unlike a bad key or a network outage."""


class RateLimited(LLMError):
    """429 even after the SDK's own retries."""


def model() -> str:
    return os.environ.get("TRIGPOINT_AI_MODEL") or config.load_config().get("ai_model") or DEFAULT_MODEL


def effort() -> str | None:
    """None (TRIGPOINT_AI_EFFORT=off) sends a plain request: no effort, no fallback beta.
    An escape hatch if a model or SDK version rejects those parameters."""
    v = os.environ.get("TRIGPOINT_AI_EFFORT") or DEFAULT_EFFORT
    return None if v.lower() in ("off", "none", "0") else v


def price(model_id: str) -> tuple[float, float] | None:
    if model_id in PRICES:
        return PRICES[model_id]
    # dated or suffixed ids (`claude-opus-5-5-20261101`) price like their family
    best = max((k for k in PRICES if model_id.startswith(k + "-")), key=len, default=None)
    return PRICES[best] if best else None


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    by_model: dict[str, list[int]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, model_id: str, inp: int, out: int) -> None:
        with self._lock:
            self.input_tokens += inp
            self.output_tokens += out
            self.calls += 1
            m = self.by_model.setdefault(model_id, [0, 0])
            m[0] += inp
            m[1] += out

    @property
    def cost_usd(self) -> float | None:
        """Cost at list prices, or None if some model's price is unknown."""
        with self._lock:
            models = list(self.by_model)
        if any(price(m) is None for m in models):
            return None
        return self.budget_usd

    @property
    def budget_usd(self) -> float:
        """What the budget counts: list prices, unknown models at the highest known price."""
        total = 0.0
        with self._lock:
            rows = [(m, i, o) for m, (i, o) in self.by_model.items()]
        for m, i, o in rows:
            p = price(m) or UNKNOWN_PRICE
            total += i / 1e6 * p[0] + o / 1e6 * p[1]
        return round(total, 4)


class LLM:
    def __init__(self, api_key: str, model_id: str | None = None, usage: Usage | None = None):
        import anthropic  # imported lazily so the map starts without it being touched

        self._anthropic = anthropic
        # ANTHROPIC_BASE_URL is honoured by the SDK (used by the tests' mock server).
        self.client = anthropic.Anthropic(api_key=api_key, max_retries=4, timeout=300)
        self.model = model_id or model()
        self.usage = usage or Usage()

    def close(self) -> None:
        """Drop the connection pool: requests in flight fail at once (used to stop a run)."""
        try:
            self.client.close()
        except Exception:
            pass

    def json(self, system: str, prompt: str, schema: dict, max_tokens: int = 16000) -> dict:
        """Send one request and return the parsed JSON object the schema describes."""
        kwargs: dict = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
            "output_config": {"format": {"type": "json_schema", "schema": schema}},
        }
        eff = effort()
        if eff is not None:
            kwargs["output_config"]["effort"] = eff
        if eff is not None and self.model in FALLBACK_MODELS:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        a = self._anthropic
        try:
            resp = self.client.beta.messages.create(**kwargs)
        except a.AuthenticationError as e:
            raise AuthError("API key 无效或已过期") from e
        except a.PermissionDeniedError as e:
            raise AuthError(f"这个 key 没有权限调用 {self.model}") from e
        except a.NotFoundError as e:
            raise LLMError(f"模型 {self.model} 不存在或不可用") from e
        except a.RateLimitError as e:
            raise RateLimited("模型服务限流，稍后重试") from e
        except a.APIStatusError as e:
            cls = ContentError if e.status_code in (400, 413, 422) else LLMError
            raise cls(f"模型服务返回 {e.status_code}：{e.message}") from e
        except a.APIConnectionError as e:
            raise LLMError("连不上模型服务，检查网络或代理") from e
        u = resp.usage
        self.usage.add(resp.model or self.model, (u.input_tokens or 0) + (u.cache_read_input_tokens or 0)
                       + (u.cache_creation_input_tokens or 0), u.output_tokens or 0)
        if resp.stop_reason == "refusal":
            raise ContentError("模型拒绝了这个请求")
        if resp.stop_reason == "max_tokens":
            raise ContentError("回答超出长度上限")
        text = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            data = json.loads(text)
        except ValueError as e:
            raise ContentError("模型没有返回合法 JSON") from e
        if not isinstance(data, dict):
            raise ContentError("模型返回的不是 JSON 对象")
        return data
