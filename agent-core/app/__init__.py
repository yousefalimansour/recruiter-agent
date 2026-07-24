"""agent-core application package.

FastAPI service that owns all recruitment-agent logic (discovery, scoring,
tailoring, apply orchestration, learning, reporting). Orchestrated by n8n over
HTTP; talks to Postgres (asyncpg), Google Gemini, playwright-svc and Telegram.

See ../PRoject-Plans/Arch/01-SYSTEM-ARCHITECTURE.md and CONTRACT.md.
"""

__all__ = ["__version__"]

__version__ = "0.1.0"
