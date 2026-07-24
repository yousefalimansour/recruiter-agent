"""Thin wrapper over the Google Gemini SDK (``google-genai``).

Two capabilities are exposed:

- :func:`generate_json` — structured output. Always uses
  ``response_mime_type='application/json'`` plus a ``response_schema`` so parsed
  results are schema-validated rather than scraped from free text
  (CONTRACT.md §0). Model comes from ``GEMINI_MODEL``.
- :func:`embed` — 768-dim embeddings via ``GEMINI_EMBED_MODEL`` for the
  question/answer semantic memory (schema ``questions.embedding VECTOR(768)``).

The API client is created lazily and cached, so *importing this module never
requires an API key*. A missing key raises a clear error only when a call is
actually made (CONTRACT.md §7).

See ../PRoject-Plans/Arch/01-SYSTEM-ARCHITECTURE.md §4 (Gemini structured output).
"""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from google import genai
from google.genai import types

from app.config import get_settings

# Embedding dimensionality is fixed by the DB schema (VECTOR(768)).
EMBED_DIM = 768


class GeminiConfigError(RuntimeError):
    """Raised when Gemini is used but no API key is configured."""


@lru_cache(maxsize=1)
def _client() -> genai.Client:
    """Return a cached Gemini client, or raise if no API key is set.

    Cached so the client is built once per process. The key check happens here
    (call time), never at import time.
    """

    settings = get_settings()
    if not settings.gemini_api_key:
        raise GeminiConfigError(
            "GEMINI_API_KEY is not set; cannot call the Gemini API. "
            "Set it in the environment (see CONTRACT.md §3)."
        )
    return genai.Client(api_key=settings.gemini_api_key)


def generate_json(system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
    """Generate a JSON object from Gemini constrained to ``schema``.

    Args:
        system: System instruction (rubric / hard rules) for the model.
        prompt: The user prompt (e.g. job description + profile summary).
        schema: A JSON Schema ``dict`` passed as ``response_schema`` to force a
            structured, parseable response.

    Returns:
        The parsed JSON object as a ``dict``.

    Raises:
        GeminiConfigError: If no API key is configured.
        ValueError: If the model returns an empty or non-JSON body.
    """

    settings = get_settings()
    response = _client().models.generate_content(
        model=settings.gemini_model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=schema,
        ),
    )

    text = getattr(response, "text", None)
    if not text:
        raise ValueError("Gemini returned an empty response body.")

    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError(
            f"Expected a JSON object from Gemini, got {type(parsed).__name__}."
        )
    return parsed


def embed(text: str) -> list[float]:
    """Return a 768-dimension embedding vector for ``text``.

    Uses ``GEMINI_EMBED_MODEL`` and requests ``output_dimensionality=768`` to
    match the ``questions.embedding VECTOR(768)`` column.

    Raises:
        GeminiConfigError: If no API key is configured.
        ValueError: If no embedding is returned.
    """

    settings = get_settings()
    result = _client().models.embed_content(
        model=settings.gemini_embed_model,
        contents=text,
        config=types.EmbedContentConfig(output_dimensionality=EMBED_DIM),
    )

    embeddings = getattr(result, "embeddings", None)
    if not embeddings:
        raise ValueError("Gemini returned no embedding for the given text.")
    return list(embeddings[0].values)
