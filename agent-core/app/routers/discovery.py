"""Discovery router — ``POST /discovery/run`` (CONTRACT §2)."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app import discovery

router = APIRouter(tags=["discovery"])


class DiscoveryRequest(BaseModel):
    """Body for ``POST /discovery/run``."""

    sources: list[str] = Field(default_factory=lambda: list(discovery.DEFAULT_SOURCES))
    limit: int = 200


@router.post("/discovery/run")
async def run_discovery(body: DiscoveryRequest | None = None) -> dict:
    """Pull configured sources, dedupe + upsert, and return new ids + counts."""

    body = body or DiscoveryRequest()
    return await discovery.run(sources=body.sources, limit=body.limit)
