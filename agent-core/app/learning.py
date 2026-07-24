"""Learning memory & auto-answering (Phase 5, WF6).

See ../../../PRoject-Plans/Arch/14-PHASE-5-learning.md. Every screening question is
normalized, embedded (Gemini → ``VECTOR(768)``) and matched by cosine similarity
against the ``questions`` table (pgvector ``<=>``). Resolution ladder:

* similarity >= HIGH  → reuse the stored answer (``answers.times_used++``),
* MID <= sim < HIGH   → adapt the stored answer to the exact wording via Gemini,
* sim < MID (novel)   → answer deterministically from ``user_preferences`` /
  ``master_profile`` where possible, else generate (grounded) via Gemini,
* legal / unknown / low-confidence → escalate (``needs_human=True``).

Confident generated answers are stored so they auto-answer next time; human
answers are stored via :func:`learn`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from app.db import execute, fetch, fetchrow
from app.gemini import embed, generate_json
from app.schemas import AnswerQuery, AnswerResult
from app.tailoring import _load_master_profile

logger = logging.getLogger(__name__)

# Cosine-similarity thresholds (plan §2).
SIM_HIGH = 0.92
SIM_MID = 0.80
# Below this generated-answer confidence we escalate instead of guessing.
CONFIDENCE_FLOOR = 0.6

# Questions that must always go to a human (legal / sensitive), never auto-answered.
# NOTE: the bare token "legally" is deliberately NOT in this list. Routine
# right-to-work questions ("Are you legally authorized to work in the US?") are
# answered truthfully from user_preferences by ``_answer_from_knowledge`` — they
# must not be over-escalated. Only genuinely sensitive/discriminatory topics below
# escalate to a human.
_LEGAL_PATTERNS = (
    "felony", "convicted", "conviction", "criminal", "background check",
    "drug test", "lawsuit", "litigation", "non-compete", "noncompete",
    "nda", "consent to", "authorize the release", "eeo", "equal employment",
    "gender", "race", "ethnicity", "disability", "veteran", "sexual orientation",
    "security clearance", "i-9", "e-verify",
)


class _Match:
    """Lightweight view over one nearest-neighbor row."""

    __slots__ = ("answer_id", "answer_value", "source", "confidence", "company_id", "similarity")

    def __init__(self, row: Any) -> None:
        self.answer_id = row["answer_id"]
        self.answer_value = row["answer_value"]
        self.source = row["source"]
        self.confidence = float(row["confidence"]) if row["confidence"] is not None else None
        self.company_id = str(row["company_id"]) if row["company_id"] is not None else None
        self.similarity = float(row["similarity"])


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
async def resolve(query: AnswerQuery) -> AnswerResult:
    """Resolve one question to an answer + provenance + escalation flag."""

    normalized = _normalize(query.question)
    vector = await asyncio.to_thread(embed, normalized)
    matches = await _nearest(vector)
    best = _pick_best(matches, query.company_id)

    # 1) Strong semantic hit → reuse the stored (previously-vetted) answer.
    if best is not None and best.similarity >= SIM_HIGH:
        await _bump_usage(best.answer_id)
        return AnswerResult(
            answer=_format(best.answer_value, query.field_type),
            source="stored",
            confidence=best.confidence if best.confidence is not None else best.similarity,
            needs_human=False,
        )

    # 2) Legal / sensitive → always escalate (no stored high-confidence match).
    if _is_legal_or_sensitive(normalized):
        return AnswerResult(answer=None, source="none", confidence=0.0, needs_human=True)

    # 3) Mid similarity → adapt the stored answer to the exact wording.
    if best is not None and best.similarity >= SIM_MID:
        adapted = await _adapt_stored(query, best)
        if adapted is not None:
            await _bump_usage(best.answer_id)
            return adapted

    # 4) Novel question → deterministic preference/profile lookup first.
    prefs = await _load_preferences()
    deterministic = _answer_from_knowledge(normalized, query.field_type, prefs)
    if deterministic is not None:
        return deterministic

    # 5) Generate a grounded answer; store it if confident, else escalate.
    return await _generate_answer(query, normalized, prefs)


async def learn(
    question: str,
    field_type: str,
    answer: str,
    company_id: str | None = None,
    source: str = "human",
    confidence: float | None = None,
) -> dict[str, Any]:
    """Persist a question (with embedding) + its answer for future reuse.

    Returns ``{"stored": True, "question_id": str}`` (CONTRACT §2).
    """

    normalized = _normalize(question)
    question_id = await _upsert_question(question, normalized, field_type)
    await execute(
        """
        INSERT INTO answers (question_id, answer_value, source, company_id, confidence, times_used)
        VALUES ($1::uuid, $2, $3, $4, $5, 0)
        """,
        question_id, answer, source,
        company_id, confidence,
    )
    logger.info("Learned answer for question %s (source=%s).", question_id, source)
    return {"stored": True, "question_id": str(question_id)}


# --------------------------------------------------------------------------- #
# Nearest-neighbor search
# --------------------------------------------------------------------------- #
async def _nearest(vector: list[float]) -> list[_Match]:
    rows = await fetch(
        """
        SELECT
            a.id            AS answer_id,
            a.answer_value  AS answer_value,
            a.source        AS source,
            a.confidence    AS confidence,
            a.company_id    AS company_id,
            1 - (q.embedding <=> $1::vector) AS similarity
        FROM questions q
        JOIN answers a ON a.question_id = q.id
        ORDER BY q.embedding <=> $1::vector
        LIMIT 10
        """,
        _vector_literal(vector),
    )
    return [_Match(r) for r in rows]


def _pick_best(matches: list[_Match], company_id: str | None) -> _Match | None:
    """Prefer a company-specific answer, else the best generic one."""

    if not matches:
        return None
    if company_id:
        specific = [m for m in matches if m.company_id == company_id]
        if specific:
            return max(specific, key=lambda m: m.similarity)
    generic = [m for m in matches if m.company_id is None]
    pool = generic or matches
    return max(pool, key=lambda m: m.similarity)


async def _bump_usage(answer_id: Any) -> None:
    await execute("UPDATE answers SET times_used = times_used + 1 WHERE id = $1", answer_id)


# --------------------------------------------------------------------------- #
# Adapt / generate via Gemini
# --------------------------------------------------------------------------- #
async def _adapt_stored(query: AnswerQuery, best: _Match) -> AnswerResult | None:
    """Reword a stored answer to fit the exact new question wording."""

    system = (
        "You adapt a previously-approved answer to a new phrasing of the same "
        "question. Keep the meaning and facts identical; only adjust wording/"
        "format to fit. Never introduce new facts. Return JSON {answer, confidence}."
    )
    prompt = (
        f"STORED ANSWER: {best.answer_value}\n"
        f"NEW QUESTION: {query.question}\n"
        f"FIELD TYPE: {query.field_type}"
    )
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}, "confidence": {"type": "number"}},
        "required": ["answer"],
    }
    try:
        result = await asyncio.to_thread(generate_json, system, prompt, schema)
    except Exception as exc:  # noqa: BLE001 - fall back to raw stored answer
        logger.warning("Adapt step failed (%s); using stored answer verbatim.", exc)
        return AnswerResult(
            answer=_format(best.answer_value, query.field_type),
            source="stored",
            confidence=best.confidence or best.similarity,
            needs_human=False,
        )
    answer = str(result.get("answer") or best.answer_value)
    confidence = float(result.get("confidence", best.similarity))
    return AnswerResult(
        answer=_format(answer, query.field_type),
        source="stored",
        confidence=confidence,
        needs_human=False,
    )


async def _generate_answer(query: AnswerQuery, normalized: str, prefs: dict[str, Any]) -> AnswerResult:
    """Generate a grounded answer from profile+preferences; store if confident."""

    profile = _safe_master_profile()
    system = (
        "You answer a job-application screening question using ONLY the provided "
        "candidate preferences and profile. Never invent facts. If you cannot "
        "answer truthfully and confidently, set needs_human=true. Return JSON "
        "{answer, confidence, needs_human}."
    )
    prompt = (
        f"PREFERENCES:\n{json.dumps(prefs, ensure_ascii=False)}\n\n"
        f"PROFILE (identity/experience/education/skills):\n{json.dumps(_profile_facts(profile), ensure_ascii=False)}\n\n"
        f"QUESTION: {query.question}\nFIELD TYPE: {query.field_type}"
    )
    schema = {
        "type": "object",
        "properties": {
            "answer": {"type": "string", "nullable": True},
            "confidence": {"type": "number"},
            "needs_human": {"type": "boolean"},
        },
        "required": ["confidence", "needs_human"],
    }
    try:
        result = await asyncio.to_thread(generate_json, system, prompt, schema)
    except Exception as exc:  # noqa: BLE001 - never crash the apply flow on a bad answer
        logger.warning("Answer generation failed (%s); escalating.", exc)
        return AnswerResult(answer=None, source="none", confidence=0.0, needs_human=True)

    confidence = float(result.get("confidence", 0.0))
    answer = result.get("answer")
    if result.get("needs_human") or answer is None or confidence < CONFIDENCE_FLOOR:
        return AnswerResult(answer=None, source="none", confidence=confidence, needs_human=True)

    answer_text = _format(str(answer), query.field_type)
    # Persist the confident generated answer so it auto-answers next time.
    try:
        await learn(
            query.question, query.field_type, answer_text,
            company_id=query.company_id, source="generated", confidence=confidence,
        )
    except Exception as exc:  # noqa: BLE001 - storage is best-effort
        logger.warning("Could not store generated answer: %s", exc)
    return AnswerResult(answer=answer_text, source="generated", confidence=confidence, needs_human=False)


# --------------------------------------------------------------------------- #
# Deterministic preference/profile answers (plan §4 priority order)
# --------------------------------------------------------------------------- #
def _answer_from_knowledge(
    normalized: str, field_type: str, prefs: dict[str, Any]
) -> AnswerResult | None:
    """Answer common structured questions straight from preferences/profile."""

    def result(answer: str, source: str, confidence: float) -> AnswerResult:
        return AnswerResult(
            answer=_format(answer, field_type), source=source,
            confidence=confidence, needs_human=False,
        )

    if _has(normalized, "salary", "compensation", "ctc", "pay", "wage", "rate"):
        salary = prefs.get("minimum_salary")
        if salary:
            return result(str(salary), "preferences", 0.9)

    if _has(normalized, "sponsor", "sponsorship", "visa"):
        needs = prefs.get("visa_sponsorship")
        if needs is not None:
            return result("Yes" if needs else "No", "preferences", 0.9)

    if _has(normalized, "authorized to work", "work authorization", "legally authorized", "right to work"):
        authorized = _authorization_for(normalized, prefs)
        if authorized is not None:
            return result("Yes" if authorized else "No", "preferences", 0.85)

    if _has(normalized, "relocate", "relocation", "willing to move"):
        relocate = prefs.get("relocate")
        if relocate is not None:
            return result("Yes" if relocate else "No", "preferences", 0.9)

    if _has(normalized, "employment type", "full-time", "full time", "part-time", "contract"):
        etype = prefs.get("employment_type")
        if etype:
            return result(str(etype), "preferences", 0.85)

    if _has(normalized, "notice period", "start date", "availability", "when can you start"):
        notice = prefs.get("notice_period")
        if notice:
            return result(str(notice), "preferences", 0.8)

    if _has(normalized, "based", "located", "where do you live", "current location", "country"):
        country = prefs.get("country")
        if country:
            return result(str(country), "preferences", 0.85)

    return None


def _authorization_for(normalized: str, prefs: dict[str, Any]) -> bool | None:
    if "eu" in normalized or "europe" in normalized:
        return prefs.get("authorized_EU")
    if "uk" in normalized or "united kingdom" in normalized:
        return prefs.get("authorized_UK")
    if "us" in normalized or "united states" in normalized or "u.s" in normalized:
        return prefs.get("authorized_US")
    return prefs.get("authorized_US")


# --------------------------------------------------------------------------- #
# Storage helpers
# --------------------------------------------------------------------------- #
async def _upsert_question(raw_text: str, normalized: str, field_type: str) -> Any:
    """Reuse an existing question with the same normalized text, else insert."""

    existing = await fetchrow(
        "SELECT id FROM questions WHERE normalized = $1 LIMIT 1", normalized
    )
    if existing:
        return existing["id"]
    vector = await asyncio.to_thread(embed, normalized)
    row = await fetchrow(
        """
        INSERT INTO questions (raw_text, normalized, embedding, field_type)
        VALUES ($1, $2, $3::vector, $4)
        RETURNING id
        """,
        raw_text, normalized, _vector_literal(vector), field_type,
    )
    return row["id"]


async def _load_preferences() -> dict[str, Any]:
    row = await fetchrow("SELECT prefs FROM user_preferences WHERE id = 1")
    return _as_dict(row["prefs"]) if row else {}


def _safe_master_profile() -> dict[str, Any]:
    try:
        return _load_master_profile()
    except (OSError, ValueError) as exc:
        logger.warning("Could not load master profile for answering: %s", exc)
        return {}


def _profile_facts(profile: dict[str, Any]) -> dict[str, Any]:
    """Trim the profile to the fields useful for answering (skip design/notes)."""

    return {
        key: profile.get(key)
        for key in ("identity", "summary", "skills", "experience", "education", "certifications")
        if key in profile
    }


# --------------------------------------------------------------------------- #
# Small utilities
# --------------------------------------------------------------------------- #
def _normalize(text: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace (plan §2)."""

    lowered = text.lower().strip()
    stripped = re.sub(r"[^\w\s]", " ", lowered)
    return re.sub(r"\s+", " ", stripped).strip()


def _is_legal_or_sensitive(normalized: str) -> bool:
    return any(pat in normalized for pat in _LEGAL_PATTERNS)


def _has(text: str, *needles: str) -> bool:
    return any(n in text for n in needles)


def _format(value: str, field_type: str) -> str:
    """Coerce common field types to a canonical string form."""

    if field_type in ("bool", "boolean"):
        low = value.strip().lower()
        if low in ("true", "yes", "y", "1"):
            return "Yes"
        if low in ("false", "no", "n", "0"):
            return "No"
    return value


def _vector_literal(vector: list[float]) -> str:
    """Render a float list as a pgvector input literal ``[a,b,c]``."""

    return "[" + ",".join(str(float(v)) for v in vector) + "]"


def _as_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return {}
