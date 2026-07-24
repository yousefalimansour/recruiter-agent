"""HTTP routers for agent-core.

Each module here exposes an ``APIRouter`` named ``router`` that ``app.main``
includes. The route surface is defined in CONTRACT.md §2:

- ``discovery`` — POST /discovery/run
- ``jobs``      — POST /jobs/{job_id}/score|tailor|coverletter|apply
- ``answers``   — POST /answers/resolve|learn
- ``reports``   — GET /report/daily

These router modules are owned by the core-logic builder.
"""

__all__: list[str] = []
