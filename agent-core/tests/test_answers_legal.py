"""answers.resolve must escalate legal questions (CONTRACT §6.3 / Phase 5 §2).

Gemini embeddings and the DB are mocked, so this runs without keys or a database.
"""

from __future__ import annotations

import asyncio

import pytest

from app import learning
from app.schemas import AnswerQuery


def _mock_boundaries(monkeypatch: pytest.MonkeyPatch, matches: list) -> None:
    monkeypatch.setattr(learning, "embed", lambda _text: [0.0] * 768)

    async def fake_fetch(*_args, **_kwargs):
        return matches

    monkeypatch.setattr(learning, "fetch", fake_fetch)


def test_legal_question_escalates(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_boundaries(monkeypatch, matches=[])  # no stored answers
    result = asyncio.run(
        learning.resolve(AnswerQuery(question="Have you ever been convicted of a felony?"))
    )
    assert result.needs_human is True
    assert result.source == "none"
    assert result.answer is None
    assert result.confidence == 0.0


def test_salary_question_answered_from_preferences(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_boundaries(monkeypatch, matches=[])  # no stored answers → falls to knowledge

    async def fake_prefs():
        return {"minimum_salary": "3500 USD"}

    monkeypatch.setattr(learning, "_load_preferences", fake_prefs)

    result = asyncio.run(
        learning.resolve(AnswerQuery(question="What are your salary expectations?"))
    )
    assert result.needs_human is False
    assert result.source == "preferences"
    assert result.answer == "3500 USD"


def test_is_legal_detector() -> None:
    assert learning._is_legal_or_sensitive("do you consent to a background check")
    assert learning._is_legal_or_sensitive("are you a protected veteran")
    assert not learning._is_legal_or_sensitive("what is your expected salary")
