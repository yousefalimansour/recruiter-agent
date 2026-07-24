"""JobScore schema validation + scoring pure helpers (CONTRACT §5)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app import scoring
from app.schemas import JobScore, ScoreDimensions


def _dimensions(**over: int) -> ScoreDimensions:
    base = dict(skills_overlap=80, seniority_fit=80, location_visa_fit=80, remote_fit=80, recency=80)
    base.update(over)
    return ScoreDimensions(**base)


def test_jobscore_valid_construction() -> None:
    score = JobScore(
        job_id="00000000-0000-0000-0000-000000000001",
        match_score=87,
        dimensions=_dimensions(),
        required_skills=["Python", "FastAPI"],
        missing_skills=[],
        decision="apply",
    )
    assert score.match_score == 87
    assert score.decision == "apply"
    assert score.red_flags == [] and score.reasons == []  # defaults


def test_jobscore_rejects_bad_decision() -> None:
    with pytest.raises(ValidationError):
        JobScore(
            job_id="j1",
            match_score=50,
            dimensions=_dimensions(),
            required_skills=[],
            missing_skills=[],
            decision="maybe",  # not in the Literal set
        )


def test_score_schema_excludes_job_id() -> None:
    schema = scoring._score_schema()
    assert "job_id" not in schema["properties"]
    assert schema["properties"]["decision"]["enum"] == ["apply", "human_review", "reject"]
    assert set(schema["properties"]["dimensions"]["properties"]) == {
        "skills_overlap", "seniority_fit", "location_visa_fit", "remote_fit", "recency",
    }


def test_weighted_overall_matches_rubric() -> None:
    # All dimensions 100 → weighted overall must be 100 (weights sum to 1.0).
    dims = {k: 100 for k in scoring._WEIGHTS}
    assert scoring._weighted_overall(dims) == 100
    # skills-only high (0.40 weight) → 40.
    dims = {k: (100 if k == "skills_overlap" else 0) for k in scoring._WEIGHTS}
    assert scoring._weighted_overall(dims) == 40


def test_decision_thresholds_and_forced_review() -> None:
    settings = SimpleNamespace(score_apply_threshold=80, score_review_threshold=65)
    assert scoring._decide(90, True, [], settings) == "apply"
    assert scoring._decide(70, True, [], settings) == "human_review"
    assert scoring._decide(40, True, [], settings) == "reject"
    # Strong score but salary below minimum → forced human_review.
    assert scoring._decide(90, False, [], settings) == "human_review"
    # Strong score but a visa red flag → forced human_review.
    assert scoring._decide(90, True, ["US citizens only (visa)"], settings) == "human_review"
