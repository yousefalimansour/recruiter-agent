"""Answers router — ``POST /answers/resolve|learn`` (CONTRACT §2)."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from app import learning
from app.schemas import AnswerQuery, AnswerResult

router = APIRouter(tags=["answers"])


class LearnRequest(BaseModel):
    """Body for ``POST /answers/learn`` (human-provided answer to store)."""

    question: str
    field_type: str = "text"
    answer: str
    company_id: str | None = None


@router.post("/answers/resolve", response_model=AnswerResult)
async def resolve_answer(query: AnswerQuery) -> AnswerResult:
    """Resolve a screening question to a stored/derived answer, or escalate."""

    return await learning.resolve(query)


@router.post("/answers/learn")
async def learn_answer(body: LearnRequest) -> dict:
    """Persist a human answer so the same question auto-answers next time."""

    return await learning.learn(
        body.question, body.field_type, body.answer, company_id=body.company_id
    )
