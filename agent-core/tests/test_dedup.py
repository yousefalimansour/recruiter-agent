"""dedup_key determinism + canonicalization (CONTRACT §4)."""

from __future__ import annotations

from app import discovery


def test_dedup_key_is_deterministic() -> None:
    key1 = discovery.compute_dedup_key("greenhouse", "123", "https://boards.greenhouse.io/acme/jobs/123")
    key2 = discovery.compute_dedup_key("greenhouse", "123", "https://boards.greenhouse.io/acme/jobs/123")
    assert key1 == key2
    assert len(key1) == 64  # sha256 hex digest


def test_dedup_key_differs_on_any_field() -> None:
    base = discovery.compute_dedup_key("greenhouse", "123", "https://x.com/a")
    assert base != discovery.compute_dedup_key("lever", "123", "https://x.com/a")
    assert base != discovery.compute_dedup_key("greenhouse", "124", "https://x.com/a")
    assert base != discovery.compute_dedup_key("greenhouse", "123", "https://x.com/b")


def test_dedup_key_ignores_query_and_trailing_slash() -> None:
    """Query strings, fragments and trailing slashes must not change the key."""

    canonical = discovery.compute_dedup_key("lever", "abc", "https://jobs.lever.co/acme/abc")
    with_noise = discovery.compute_dedup_key("lever", "abc", "https://jobs.lever.co/acme/abc/?utm=x#top")
    assert canonical == with_noise


def test_normalize_then_dedup_is_stable() -> None:
    raw = {"id": 42, "title": "Backend Engineer", "absolute_url": "https://boards.greenhouse.io/acme/jobs/42",
           "location": {"name": "Remote - US"}, "content": "Python FastAPI", "updated_at": "2026-07-01T00:00:00Z"}
    company = {"id": "c1", "name": "Acme", "domain": "acme.com"}

    a = discovery.normalize("greenhouse", raw, company)
    b = discovery.normalize("greenhouse", raw, company)
    assert a["external_id"] == "42"
    key_a = discovery.compute_dedup_key(a["source"], a["external_id"], a["url"])
    key_b = discovery.compute_dedup_key(b["source"], b["external_id"], b["url"])
    assert key_a == key_b
    assert a["remote"] is True  # "Remote - US" location
