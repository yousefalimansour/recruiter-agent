"""playwright-svc — browser-apply + résumé-render microservice.

Implements CONTRACT §2 (playwright-svc endpoints) and the browser-automation
design in ``PRoject-Plans/Arch/12-PHASE-3-browser-apply.md`` and
``13-PHASE-4-recovery.md``.

This is a standalone FastAPI service, called by ``agent-core`` over HTTP
(``PLAYWRIGHT_SVC_URL``). It never imports from ``agent-core`` — the two
services only share the ``/data`` volume and the JSON API shapes in the
CONTRACT.
"""

__all__ = ["__version__"]

__version__ = "0.1.0"
