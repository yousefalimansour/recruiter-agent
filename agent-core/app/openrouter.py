"""OpenRouter provider — structured JSON generation, API-compatible with app.gemini.

Exposes :func:`generate_json` with the same signature as the Gemini wrapper so
either provider can back the pipeline (see :mod:`app.llm` for the dispatcher).

Why this exists: the Gemini free tier throttles hard (HTTP 429 after ~13 calls
in a minute), which stalls batch scoring. OpenRouter's ``:free`` endpoints give
a second lane at $0/token — with their own, different limits (see app.llm).

Structured output: we request ``response_format=json_schema`` with
``strict: true``. Not every upstream provider behind OpenRouter honours a strict
schema, so on a 4xx that mentions the schema we retry once with the looser
``json_object`` mode and the schema inlined into the system prompt. That keeps a
malformed-schema rejection from costing the whole request budget.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.config import get_settings

API_URL = "https://openrouter.ai/api/v1/chat/completions"
_TIMEOUT = 120.0


class OpenRouterConfigError(RuntimeError):
    """Raised when OpenRouter is used but no API key is configured."""


class OpenRouterError(RuntimeError):
    """Raised when OpenRouter returns an error or an unusable body."""


def _headers(settings: Any) -> dict[str, str]:
    """Auth + the attribution headers OpenRouter asks integrations to send."""
    return {
        "Authorization": f"Bearer {settings.openrouter_api_key}",
        "Content-Type": "application/json",
        # Optional but recommended by OpenRouter; also improves rate-limit
        # treatment for identified apps.
        "HTTP-Referer": settings.openrouter_site_url or "https://github.com",
        "X-Title": settings.openrouter_app_name or "recruiter-agent",
    }


def _post(payload: dict[str, Any], settings: Any) -> dict[str, Any]:
    with httpx.Client(timeout=_TIMEOUT) as client:
        resp = client.post(API_URL, headers=_headers(settings), json=payload)
    if resp.status_code >= 400:
        raise OpenRouterError(f"HTTP {resp.status_code}: {resp.text[:400]}")
    return resp.json()


def _extract(body: dict[str, Any]) -> str:
    """Pull the assistant message text out of a chat-completions response."""
    # OpenRouter surfaces upstream failures in a top-level `error` even on 200.
    if isinstance(body.get("error"), dict):
        raise OpenRouterError(str(body["error"])[:400])
    choices = body.get("choices") or []
    if not choices:
        raise OpenRouterError(f"No choices returned: {str(body)[:300]}")
    message = choices[0].get("message") or {}
    content = message.get("content")
    if not content:
        raise OpenRouterError("OpenRouter returned an empty message body.")
    return content


def _loads_object(text: str) -> dict[str, Any]:
    """Parse a JSON object, tolerating ```json fences some models emit."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3]
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected a JSON object, got {type(parsed).__name__}.")
    return parsed


def generate_json(system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
    """Generate a JSON object constrained to ``schema`` via OpenRouter.

    Mirrors :func:`app.gemini.generate_json` exactly so the two are drop-in
    interchangeable.

    Raises:
        OpenRouterConfigError: If no API key is configured.
        OpenRouterError: On a transport/API error or an unusable body.
        ValueError: If the model returns non-JSON.
    """

    settings = get_settings()
    if not settings.openrouter_api_key:
        raise OpenRouterConfigError(
            "OPENROUTER_API_KEY is not set; cannot call OpenRouter. "
            "Set it in the environment (see CONTRACT.md §3)."
        )

    base: dict[str, Any] = {
        "model": settings.openrouter_model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
    }

    strict = dict(base)
    strict["response_format"] = {
        "type": "json_schema",
        "json_schema": {"name": "result", "strict": True, "schema": schema},
    }

    try:
        return _loads_object(_extract(_post(strict, settings)))
    except OpenRouterError as exc:
        # Retry once in the looser mode only when the schema itself was the
        # problem; rate limits and auth errors must surface to the caller so
        # app.llm can fail over rather than burn another request.
        text = str(exc).lower()
        if "429" in text or "401" in text or "403" in text or "402" in text:
            raise
        if "schema" not in text and "response_format" not in text:
            raise

    loose = dict(base)
    loose["response_format"] = {"type": "json_object"}
    loose["messages"] = [
        {
            "role": "system",
            "content": (
                f"{system}\n\nReply with a single JSON object conforming to this "
                f"JSON Schema. Output JSON only, no prose or code fences.\n"
                f"{json.dumps(schema)}"
            ),
        },
        {"role": "user", "content": prompt},
    ]
    return _loads_object(_extract(_post(loose, settings)))
