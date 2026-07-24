"""Pytest bootstrap for agent-core logic tests.

Two responsibilities, both executed at import time (before any test module is
collected):

1. Put the ``agent-core`` directory on ``sys.path`` so ``import app.*`` resolves
   regardless of the working directory pytest is launched from.
2. Register lightweight stand-ins for the *native / heavy* runtime dependencies
   that the foundation modules import but which are not needed to exercise the
   pure logic under test — ``asyncpg`` (only used when a real pool is opened) and
   the ``google-genai`` SDK (only used when a real Gemini call is made). Every
   test mocks the DB/LLM boundary, so these stubs are never actually invoked;
   they exist purely so ``app.db`` / ``app.gemini`` import without those wheels
   installed. When the real packages ARE installed they take precedence.

This keeps the suite runnable "without keys or a DB" (CONTRACT §7) — importing
and exercising the logic requires neither.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

# --- 1. Make ``app`` importable ------------------------------------------------
_AGENT_CORE_DIR = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE_DIR) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE_DIR))


# --- 2. Stub heavy deps only if they are genuinely missing --------------------
def _ensure_module(name: str) -> types.ModuleType:
    module = sys.modules.get(name)
    if module is None:
        module = types.ModuleType(name)
        sys.modules[name] = module
    return module


def _installed(name: str) -> bool:
    """Return True if an importable module ``name`` exists (without importing it)."""

    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def _stub_asyncpg() -> None:
    if _installed("asyncpg"):  # pragma: no cover - prefer the real driver
        return
    stub = _ensure_module("asyncpg")
    # Referenced only inside function bodies / string annotations, never at
    # import time — placeholders are enough for ``app.db`` to import.
    stub.Pool = object  # type: ignore[attr-defined]
    stub.Record = dict  # type: ignore[attr-defined]

    async def _create_pool(*_args, **_kwargs):  # pragma: no cover - never called
        raise RuntimeError("asyncpg is stubbed in tests; the DB boundary must be mocked.")

    stub.create_pool = _create_pool  # type: ignore[attr-defined]


def _stub_google_genai() -> None:
    if _installed("google.genai"):  # pragma: no cover - prefer the real SDK
        return
    google_pkg = _ensure_module("google")
    genai_mod = _ensure_module("google.genai")
    genai_types = _ensure_module("google.genai.types")

    class _Client:  # pragma: no cover - never instantiated in tests
        def __init__(self, *_args, **_kwargs) -> None:
            raise RuntimeError("google-genai is stubbed in tests; mock the LLM boundary.")

    genai_mod.Client = _Client  # type: ignore[attr-defined]
    genai_mod.types = genai_types  # type: ignore[attr-defined]
    google_pkg.genai = genai_mod  # type: ignore[attr-defined]


_stub_asyncpg()
_stub_google_genai()
