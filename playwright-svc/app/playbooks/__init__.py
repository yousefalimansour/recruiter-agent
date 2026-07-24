"""Per-ATS playbook registry (Phase 3 §4, decision D3).

Deterministic-first: pick a hand-written playbook by ``ats_type``; fall back to
the AI driver for unknown ATS. Each playbook module exposes:

    async def apply(page: Page, req: ApplyRequest) -> ApplyResult

and is expected to (1) fill known fields from ``req.profile``, (2) upload the
résumé, (3) place any pre-resolved screening ``answers``, then (4) call
:func:`app.playbooks._base.finalize` which runs the pre-submit gate
(required-field + blocker recheck), honours ``dry_run`` (CONTRACT §6 rule 4),
submits, and screenshots every terminal state (CONTRACT §7).

Shared apply-flow helpers live in :mod:`app.playbooks._base` (imported by the
playbooks) — kept out of this module to avoid a circular import against the
registry.
"""

from __future__ import annotations

from typing import Any, Protocol

from playwright.async_api import Page

from ..schemas import ApplyRequest, ApplyResult
from . import ai_fallback, ashby, greenhouse, lever

__all__ = ["get_playbook", "Playbook"]


class Playbook(Protocol):
    """Structural type every playbook module satisfies."""

    async def apply(self, page: Page, req: ApplyRequest) -> ApplyResult:  # pragma: no cover
        ...


# ats_type (lowercased) → playbook module.
_REGISTRY: dict[str, Any] = {
    "greenhouse": greenhouse,
    "lever": lever,
    "ashby": ashby,
}


def get_playbook(ats_type: str) -> Any:
    """Return the playbook module for ``ats_type``, or the AI fallback.

    Matching is case-insensitive and tolerant of extra qualifiers
    (e.g. ``"greenhouse_embed"`` → greenhouse). Unknown ATS route to
    :mod:`app.playbooks.ai_fallback` (Phase 3 §4 long-tail).
    """
    key = (ats_type or "").strip().lower()
    if key in _REGISTRY:
        return _REGISTRY[key]
    for name, module in _REGISTRY.items():
        if key.startswith(name):
            return module
    return ai_fallback
