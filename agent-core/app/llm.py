"""LLM dispatcher — picks a provider, paces calls, and fails over.

Every structured-generation call in the pipeline goes through
:func:`generate_json` here rather than talking to a provider directly, so the
choice of model is one env var and neither provider's quota can stall the run.

Why the pacing matters
----------------------
Both free tiers are *request*-limited, not token-limited, so a wasted request
costs real capacity:

* Gemini free: throttles aggressively per minute (observed HTTP 429 after ~13
  calls inside one minute during batch scoring).
* OpenRouter ``:free``: 20 requests/minute, and a daily cap that depends on
  lifetime credits (see ``OPENROUTER_DAILY_CAP``). Failed requests still count.

So we (a) space calls to stay under the per-minute ceiling, (b) keep a local
daily counter so we notice the cap before the API does, and (c) fail over to the
other provider on a rate-limit error instead of hammering the same one.

``embed`` deliberately stays Gemini-only: the configured OpenRouter chat model
is not an embedding model, and ``questions.embedding`` is a fixed VECTOR(768).
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import date
from typing import Any, Callable

from app.config import get_settings

logger = logging.getLogger(__name__)


class AllProvidersFailedError(RuntimeError):
    """Raised when every configured provider failed for one request."""


class SchemaViolationError(ValueError):
    """Raised when a provider returns JSON that ignores the requested schema.

    This is not hypothetical: ``openai/gpt-oss-20b:free`` on OpenRouter accepts
    ``response_format=json_schema`` and then returns a completely different
    object (flat invented keys, no ``match_score``/``decision``). Callers use
    ``.get()`` with defaults, so an unvalidated response silently becomes a
    score of 0 and writes a bogus 'rejected' row. Validating here turns a silent
    data-corruption bug into an ordinary failover.
    """


def _validate(result: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    """Reject a response that omits the schema's required top-level keys."""
    required = schema.get("required") or []
    missing = [k for k in required if k not in result]
    if missing:
        raise SchemaViolationError(
            f"response ignored the schema; missing required keys {missing}. "
            f"Got keys: {sorted(result)[:12]}"
        )
    return result


class _Pacer:
    """Thread-safe minimum-interval pacer plus a per-day request counter.

    Generation runs inside ``asyncio.to_thread``, so several worker threads can
    enter concurrently; the lock keeps the spacing and the counter honest.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last: dict[str, float] = {}
        self._day: dict[str, date] = {}
        self._count: dict[str, int] = {}

    def acquire(self, provider: str, min_interval: float, daily_cap: int) -> None:
        """Block until the next call may proceed; count it against today."""
        with self._lock:
            today = date.today()
            if self._day.get(provider) != today:
                self._day[provider] = today
                self._count[provider] = 0

            if daily_cap > 0 and self._count[provider] >= daily_cap:
                raise RuntimeError(
                    f"{provider}: local daily cap of {daily_cap} requests reached "
                    f"(set {provider.upper()}_DAILY_CAP to change). Nothing was sent."
                )

            now = time.monotonic()
            last = self._last.get(provider)
            if last is not None and min_interval > 0:
                wait = min_interval - (now - last)
                if wait > 0:
                    time.sleep(wait)
                    now = time.monotonic()
            self._last[provider] = now
            self._count[provider] += 1

    def used_today(self, provider: str) -> int:
        with self._lock:
            if self._day.get(provider) != date.today():
                return 0
            return self._count.get(provider, 0)


_pacer = _Pacer()


def _is_rate_limited(exc: BaseException) -> bool:
    """True when the failure looks like a quota/rate problem worth failing over."""
    text = str(exc).lower()
    return (
        "429" in text
        or "rate limit" in text
        or "resource_exhausted" in text
        or "quota" in text
        or "daily cap" in text
    )


def _providers() -> list[str]:
    """Ordered provider list from LLM_PROVIDER, skipping unconfigured ones.

    ``LLM_PROVIDER`` is an explicit, ordered, comma-separated list:

        gemini              -> Gemini only, NO fallback
        gemini,openrouter   -> Gemini first, OpenRouter as backup
        auto                -> whatever is configured, Gemini preferred

    A single name means exactly that provider. This matters because a bad
    fallback is worse than no fallback: the free OpenRouter models either ignore
    the response schema (gpt-oss-20b) or satisfy it with empty values
    (nemotron returns match_score 0 with no reasons), and a silent 0 writes a
    bogus 'rejected' row. Opting into a fallback must therefore be deliberate.
    """
    settings = get_settings()
    raw = (settings.llm_provider or "auto").strip().lower()
    available = {
        "openrouter": bool(settings.openrouter_api_key),
        "gemini": bool(settings.gemini_api_key),
    }

    if raw == "auto":
        order = ["gemini", "openrouter"]
    else:
        order = [p.strip() for p in raw.split(",") if p.strip() in available]

    return [p for p in order if available[p]]


def _call(provider: str, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
    settings = get_settings()
    if provider == "openrouter":
        from app import openrouter

        _pacer.acquire(
            "openrouter",
            60.0 / max(settings.openrouter_rpm, 1),
            settings.openrouter_daily_cap,
        )
        return _validate(openrouter.generate_json(system, prompt, schema), schema)

    from app import gemini

    _pacer.acquire("gemini", settings.gemini_min_interval_sec, settings.gemini_daily_cap)
    return _validate(gemini.generate_json(system, prompt, schema), schema)


def generate_json(system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
    """Generate a schema-constrained JSON object using the configured provider.

    Tries each configured provider in order, failing over on rate-limit errors.
    Signature is identical to the provider-level functions, so callers are
    unchanged.

    Raises:
        AllProvidersFailedError: If no provider is configured, or all failed.
    """

    providers = _providers()
    if not providers:
        raise AllProvidersFailedError(
            "No LLM provider is configured. Set GEMINI_API_KEY and/or "
            "OPENROUTER_API_KEY (see CONTRACT.md §3)."
        )

    errors: list[str] = []
    for provider in providers:
        try:
            return _call(provider, system, prompt, schema)
        except Exception as exc:  # noqa: BLE001 — try the next provider
            errors.append(f"{provider}: {type(exc).__name__}: {str(exc)[:180]}")
            if _is_rate_limited(exc):
                logger.warning("%s rate-limited; failing over. %s", provider, exc)
                continue
            logger.warning("%s failed; failing over. %s", provider, exc)
            continue

    raise AllProvidersFailedError(
        "Every LLM provider failed for this request:\n  " + "\n  ".join(errors)
    )


def usage_snapshot() -> dict[str, Any]:
    """Requests spent today per provider — useful for the batch runner/CLI."""
    settings = get_settings()
    return {
        "openrouter": {
            "used_today": _pacer.used_today("openrouter"),
            "daily_cap": settings.openrouter_daily_cap,
            "model": settings.openrouter_model,
        },
        "gemini": {
            "used_today": _pacer.used_today("gemini"),
            "daily_cap": settings.gemini_daily_cap,
            "model": settings.gemini_model,
        },
        "order": _providers(),
    }


# Re-exported so callers can keep importing embeddings from one place.
def embed(text: str) -> list[float]:
    """768-dim embedding (Gemini only — the OpenRouter chat model can't embed)."""
    from app import gemini

    return gemini.embed(text)
