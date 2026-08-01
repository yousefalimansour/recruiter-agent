"""Tests for the LLM dispatcher: provider order, failover, pacing, daily cap.

These guard real money/quota behaviour: both free tiers are request-limited, so
a wasted or duplicated call costs capacity that the batch run needs.
"""

from __future__ import annotations

import pytest

from app import llm
from app.config import get_settings


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    """Fresh pacer + settings for every test."""
    llm._pacer = llm._Pacer()
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def configure(monkeypatch, **env):
    for k, v in env.items():
        monkeypatch.setenv(k, str(v))
    get_settings.cache_clear()


SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}}


def test_auto_prefers_gemini(monkeypatch):
    """Gemini is the only provider that reliably honours the response schema."""
    configure(monkeypatch, OPENROUTER_API_KEY="or-key", GEMINI_API_KEY="gm-key", LLM_PROVIDER="auto")
    assert llm._providers()[0] == "gemini"


def test_falls_back_to_gemini_when_openrouter_unset(monkeypatch):
    configure(monkeypatch, OPENROUTER_API_KEY="", GEMINI_API_KEY="gm-key", LLM_PROVIDER="auto")
    assert llm._providers() == ["gemini"]


def test_single_provider_means_no_fallback(monkeypatch):
    """A bad fallback is worse than none — naming one provider must isolate it."""
    configure(monkeypatch, OPENROUTER_API_KEY="or-key", GEMINI_API_KEY="gm-key", LLM_PROVIDER="gemini")
    assert llm._providers() == ["gemini"], "must NOT silently fall back to OpenRouter"


def test_explicit_ordered_list_is_honoured(monkeypatch):
    configure(
        monkeypatch, OPENROUTER_API_KEY="or-key", GEMINI_API_KEY="gm-key",
        LLM_PROVIDER="gemini,openrouter",
    )
    assert llm._providers() == ["gemini", "openrouter"]


def test_rate_limited_provider_fails_over(monkeypatch):
    """A 429 on the first provider must not abort the request."""
    configure(monkeypatch, OPENROUTER_API_KEY="or-key", GEMINI_API_KEY="gm-key", LLM_PROVIDER="openrouter,gemini")
    calls: list[str] = []

    def fake_call(provider, system, prompt, schema):
        calls.append(provider)
        if provider == "openrouter":
            raise RuntimeError("HTTP 429: rate limit exceeded")
        return {"ok": True}

    monkeypatch.setattr(llm, "_call", fake_call)
    assert llm.generate_json("s", "p", SCHEMA) == {"ok": True}
    assert calls == ["openrouter", "gemini"], "should try OpenRouter then fail over"


def test_raises_when_every_provider_fails(monkeypatch):
    configure(monkeypatch, OPENROUTER_API_KEY="or-key", GEMINI_API_KEY="gm-key")

    def always_fail(provider, system, prompt, schema):
        raise RuntimeError("HTTP 429: rate limit exceeded")

    monkeypatch.setattr(llm, "_call", always_fail)
    with pytest.raises(llm.AllProvidersFailedError):
        llm.generate_json("s", "p", SCHEMA)


def test_raises_when_no_provider_configured(monkeypatch):
    configure(monkeypatch, OPENROUTER_API_KEY="", GEMINI_API_KEY="")
    with pytest.raises(llm.AllProvidersFailedError, match="No LLM provider"):
        llm.generate_json("s", "p", SCHEMA)


def test_daily_cap_blocks_before_sending(monkeypatch):
    """The local cap must trip without a request leaving the process."""
    pacer = llm._Pacer()
    pacer.acquire("openrouter", 0.0, 2)
    pacer.acquire("openrouter", 0.0, 2)
    with pytest.raises(RuntimeError, match="daily cap"):
        pacer.acquire("openrouter", 0.0, 2)
    assert pacer.used_today("openrouter") == 2


def test_pacer_spaces_calls():
    """Minimum interval is enforced between consecutive calls."""
    import time

    pacer = llm._Pacer()
    pacer.acquire("openrouter", 0.0, 0)
    start = time.monotonic()
    pacer.acquire("openrouter", 0.25, 0)
    assert time.monotonic() - start >= 0.2


def test_schema_violating_response_fails_over(monkeypatch):
    """A provider that ignores the schema must fail over, not return garbage.

    Regression: openai/gpt-oss-20b:free accepts response_format=json_schema and
    then returns invented flat keys. Callers use .get() with defaults, so this
    silently became match_score=0 and wrote bogus 'rejected' rows.
    """
    configure(monkeypatch, OPENROUTER_API_KEY="or-key", GEMINI_API_KEY="gm-key", LLM_PROVIDER="openrouter,gemini")
    real_schema = {
        "type": "object",
        "properties": {"match_score": {"type": "integer"}, "decision": {"type": "string"}},
        "required": ["match_score", "decision"],
    }
    calls: list[str] = []

    def fake_provider_call(provider, system, prompt, schema):
        calls.append(provider)
        if provider == "openrouter":
            # The exact shape observed in production.
            return llm._validate(
                {"location_visa_fit": 70, "seniority_fit": 90, "apply": 0}, schema
            )
        return llm._validate({"match_score": 78, "decision": "human_review"}, schema)

    monkeypatch.setattr(llm, "_call", fake_provider_call)
    result = llm.generate_json("s", "p", real_schema)
    assert result["match_score"] == 78, "must use the valid Gemini response"
    assert calls == ["openrouter", "gemini"]


def test_validate_rejects_missing_required_keys():
    schema = {"required": ["match_score", "decision"]}
    with pytest.raises(llm.SchemaViolationError, match="match_score"):
        llm._validate({"apply": 0, "seniority_fit": 90}, schema)
    # A complete response passes through untouched.
    good = {"match_score": 80, "decision": "apply"}
    assert llm._validate(good, schema) is good


def test_daily_cap_error_is_treated_as_rate_limit():
    """Hitting the local cap should fail over, not abort the whole run."""
    assert llm._is_rate_limited(RuntimeError("openrouter: local daily cap of 50 requests reached"))
    assert llm._is_rate_limited(RuntimeError("429 RESOURCE_EXHAUSTED"))
    assert not llm._is_rate_limited(RuntimeError("invalid schema"))
