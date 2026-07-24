"""The tailoring validation gate must reject an invented skill (CONTRACT §6.1).

Gemini, the DB and the render service are all mocked so this runs without keys,
a database or a live playwright-svc.
"""

from __future__ import annotations

import asyncio
import copy

import pytest

from app import tailoring

MASTER = {
    "identity": {
        "name": "Test Candidate",
        "title": "Backend Engineer",
        "email": "t@example.com",
        "phone": "+20 100 000 0000",
        "location": "Cairo, Egypt",
        "links": {"portfolio": "https://p", "github": "https://g", "linkedin": "https://l"},
    },
    "summary": "Backend engineer building async APIs.",
    "skills": {
        "languages": ["Python", "SQL"],
        "frameworks": ["FastAPI", "Django"],
        "tools": ["PostgreSQL", "Docker"],
    },
    "projects": [{"name": "P1", "bullets": ["Built X"], "tech": ["Python"], "url": "https://u"}],
    "experience": [
        {"role": "Backend Engineer", "company": "Acme", "dates": "2022 - Present", "bullets": ["Did X"]}
    ],
    "education": [{"degree": "BSc CS", "institution": "Uni", "dates": "2018 - 2022", "details": ""}],
    "certifications": [],
    "design": {"template": "backend-v1", "font": "Inter", "accent": "#1f2d3d"},
}


def test_gate_rejects_added_skill(monkeypatch: pytest.MonkeyPatch) -> None:
    # Gemini returns a profile that invents a skill ("Rust") not in the master.
    def fake_generate_json(system: str, prompt: str, schema: dict) -> dict:
        bad = copy.deepcopy(MASTER)
        bad["skills"]["languages"].append("Rust")  # fabricated skill
        return bad

    async def fake_load_job(job_id: str) -> dict:
        return {"id": job_id, "title": "Backend Engineer", "company_name": "Acme", "description": "Python"}

    async def fake_skill_hints(job_id: str):
        return ["Python", "FastAPI"], ["Rust"]

    async def fail_render(*_args, **_kwargs):  # must never be reached
        raise AssertionError("render must not run when the gate fails")

    monkeypatch.setattr(tailoring, "_load_master_profile", lambda: copy.deepcopy(MASTER))
    monkeypatch.setattr(tailoring, "_load_job", fake_load_job)
    monkeypatch.setattr(tailoring, "_load_skill_hints", fake_skill_hints)
    monkeypatch.setattr(tailoring, "generate_json", fake_generate_json)
    monkeypatch.setattr(tailoring, "_render_pdf", fail_render)

    with pytest.raises(tailoring.FabricationError):
        asyncio.run(tailoring.tailor_resume("11112222-3333-4444-5555-666677778888"))


def test_gate_accepts_reordered_truthful_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    # A valid tailoring: skills reordered, summary reworded — nothing invented.
    def fake_generate_json(system: str, prompt: str, schema: dict) -> dict:
        good = copy.deepcopy(MASTER)
        good["skills"]["languages"] = ["SQL", "Python"]  # reordered only
        good["summary"] = "Backend engineer specializing in Python and FastAPI."
        return good

    ok, reason = tailoring._validate_gate(MASTER, fake_generate_json("", "", {}))
    assert ok, reason
