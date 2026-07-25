"""Job discovery: pull public ATS/board APIs, normalize, dedupe and upsert.

Implements Phase 1 discovery (see ../../../PRoject-Plans/Arch/10-PHASE-1-discovery-scoring.md).
APIs first, scraping never (decision D1): we pull public JSON from Greenhouse
boards-api, Ashby posting-api and Lever postings (per-company, driven by the
``companies`` table) plus the RemoteOK aggregator feed. Each source is mapped to
a common shape by :func:`normalize`, keyed by a deterministic
``dedup_key = sha256(source:external_id:canonical_url)`` and upserted into
``jobs`` with ``ON CONFLICT (dedup_key) DO NOTHING`` so re-runs never duplicate
(CONTRACT §4/§6.2). Cheap preference filtering (roles/seniority/remote) runs
*before* any LLM spend; ``priority_rank`` orders the apply queue by the location
ladder + recency + score.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import datetime, timezone
from typing import Any, Iterable
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.db import fetch, fetchrow

logger = logging.getLogger(__name__)

# Sources that are backed by the ``companies`` table (per-company board pulls).
_ATS_SOURCES = {"greenhouse", "lever", "ashby"}
# All sources this module knows how to pull.
DEFAULT_SOURCES = ["greenhouse", "lever", "ashby", "remoteok", "remotive", "arbeitnow"]

_HTTP_TIMEOUT = 20.0
_HTTP_HEADERS = {"User-Agent": "recruiter-agent/1.0 (+https://github.com)"}

# Seniority tokens we drop (over-qualified for the target profile) vs. keep.
_DROP_SENIORITY = (
    "senior", "sr.", "sr ", "staff", "principal", "lead", "manager",
    "director", "vp", "vice president", "head of", "architect",
)
_JUNIOR_SENIORITY = ("intern", "junior", "jr.", "entry", "new grad", "new-grad", "graduate")

# Default role keywords layered on top of ``preferred_roles`` from preferences.
_DEFAULT_ROLE_KEYWORDS = (
    "backend", "back-end", "back end", "python", "django", "fastapi",
    "software engineer", "developer", "full stack", "fullstack", "full-stack",
    "golang", "api engineer", "platform engineer",
    # AI/ML and data — backed by real project work (RAG platform, model-serving
    # inference services), so these are honest matches, not aspiration.
    "ai engineer", "ml engineer", "machine learning", "data engineer",
    "software development", "web developer", "node.js", ".net",
)

# Titles that are never a fit even when they collide with a role keyword.
# Aggregators mix in sales, clinical, marketing and support listings; without
# this, "Account Associate — EMEA" and "Patient Care Specialist" reach the
# scorer and burn LLM quota.
_EXCLUDE_TITLE_TOKENS = (
    "sales", "account executive", "account associate", "account manager",
    "business development", "marketing", "seo", "copywriter", "content writer",
    "customer success", "client success", "customer support", "success coach",
    "recruiter", "talent acquisition", "human resources",
    "patient", "nurse", "clinical", "care specialist", "pharmac",
    "designer", "ux researcher", "teacher", "tutor", "driver", "accountant",
    "bookkeep", "finance manager", "legal counsel", "paralegal",
    "community manager", "social media", "partnerships", "procurement",
)

# Location-ladder weights, ordered by ATTAINABILITY for this candidate rather
# than prestige. He is Egypt-based, ~1 year professional, and holds no US/EU/UK
# work authorization, so postings that would require sponsorship at entry level
# are ranked LAST: US H-1B is a lottery that effectively never covers entry
# level, and Canadian Express Entry expects prior experience. Remote-anywhere
# needs no visa at all and therefore outranks everything.
#   Remote > Gulf (routinely sponsors Egyptians) > Egypt > EU > UK > Canada > US
_LADDER_WEIGHTS = {
    "united arab emirates": 80, "uae": 80, "dubai": 80, "abu dhabi": 80,
    "saudi arabia": 78, "ksa": 78, "riyadh": 78, "jeddah": 78,
    "qatar": 74, "kuwait": 72, "bahrain": 72, "oman": 70, "gcc": 74,
    "egypt": 68,
    "germany": 55, "netherlands": 55, "poland": 52, "portugal": 50,
    "spain": 50, "ireland": 50, "sweden": 48, "france": 48, "europe": 52,
    "united kingdom": 40, "uk": 40,
    "canada": 32,
    "united states": 25, "usa": 25, "us": 25,
}
_REMOTE_WEIGHT = 90  # remote-anywhere needs no visa — the single best outcome

# Rough location-string → country keyword map used for the ladder + visa fit.
_COUNTRY_HINTS = {
    "united states": "United States", "usa": "United States", " us ": "United States",
    "u.s.": "United States", "remote - us": "United States", "new york": "United States",
    "san francisco": "United States", "california": "United States", "texas": "United States",
    "united kingdom": "United Kingdom", "london": "United Kingdom", " uk": "United Kingdom",
    "germany": "Germany", "berlin": "Germany", "netherlands": "Netherlands",
    "amsterdam": "Netherlands", "ireland": "Ireland", "dublin": "Ireland",
    "france": "France", "paris": "France", "spain": "Spain", "portugal": "Portugal",
    "poland": "Poland", "sweden": "Sweden", "europe": "Europe", "emea": "Europe",
    "canada": "Canada", "toronto": "Canada", "vancouver": "Canada",
    "united arab emirates": "United Arab Emirates", "dubai": "United Arab Emirates",
    "abu dhabi": "United Arab Emirates", "uae": "United Arab Emirates",
    "saudi arabia": "Saudi Arabia", "riyadh": "Saudi Arabia", "ksa": "Saudi Arabia",
    "qatar": "Qatar", "kuwait": "Kuwait", "bahrain": "Bahrain", "oman": "Oman",
    "egypt": "Egypt", "cairo": "Egypt",
}


# --------------------------------------------------------------------------- #
# Deterministic keys & helpers
# --------------------------------------------------------------------------- #
def _canonical_url(url: str | None) -> str:
    """Normalize a URL for stable dedup: lowercase host, drop query/fragment."""

    if not url:
        return ""
    parts = urlsplit(url.strip())
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/")
    return urlunsplit((scheme, netloc, path, "", ""))


def compute_dedup_key(source: str, external_id: Any, url: str | None) -> str:
    """Return ``sha256(source:external_id:canonical_url)`` (CONTRACT §4).

    Deterministic across runs and sources so the ``jobs.dedup_key`` UNIQUE
    constraint collapses re-fetches of the same posting.
    """

    raw = f"{source}:{external_id if external_id is not None else ''}:{_canonical_url(url)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _parse_dt(value: Any) -> datetime | None:
    """Best-effort parse of a source timestamp into a tz-aware UTC datetime."""

    if value is None or value == "":
        return None
    # Epoch milliseconds (Lever) or seconds.
    if isinstance(value, (int, float)):
        seconds = value / 1000.0 if value > 1e11 else float(value)
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        text = value.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


def _infer_country(location: str | None) -> str | None:
    """Map a free-text location to a coarse country/region name, else ``None``."""

    if not location:
        return None
    low = f" {location.lower()} "
    for hint, country in _COUNTRY_HINTS.items():
        if hint in low:
            return country
    return None


def _infer_seniority(title: str | None) -> str:
    """Infer a coarse seniority label from a job title."""

    low = (title or "").lower()
    if any(tok in low for tok in _JUNIOR_SENIORITY):
        return "junior"
    if any(tok in low for tok in _DROP_SENIORITY):
        return "senior"
    if "mid" in low or "intermediate" in low:
        return "mid"
    return "unknown"


# Remote roles pinned to these countries still require local work authorization
# ("Remote - US"), so they get the country's weight rather than the remote bonus.
_AUTH_RESTRICTED = ("united states", "canada", "united kingdom")


def compute_priority_rank(
    country: str | None,
    remote: bool | None,
    posted_at: datetime | None,
    score: int | None,
    seniority: str | None = None,
) -> int:
    """Rank a job for the apply queue: location ladder + recency + score.

    Used both at discovery (score unknown → 0) and re-applied by scoring once a
    ``match_score`` exists (plan §5: priority reflects the ladder + freshness +
    fit). Higher is better; ``jobs`` is ordered ``priority_rank DESC``.
    """

    country_key = (country or "").lower()
    # "Remote" only earns the no-visa bonus when it is not region-locked to a
    # country the candidate cannot work in.
    region_locked = any(tok in country_key for tok in _AUTH_RESTRICTED)
    ladder = _REMOTE_WEIGHT if (remote and not region_locked) else 25
    if country:
        ladder = max(ladder, _LADDER_WEIGHTS.get(country_key, 25))

    # Entry-level titles are the ones he can actually win.
    if seniority == "junior":
        ladder += 15

    recency = 0
    if posted_at is not None:
        now = datetime.now(timezone.utc)
        age_days = (now - posted_at).total_seconds() / 86400.0
        if age_days <= 1:
            recency = 25
        elif age_days <= 3:
            recency = 15
        elif age_days <= 7:
            recency = 8
        elif age_days <= 30:
            recency = 3

    return int(ladder + recency + (score or 0))


# --------------------------------------------------------------------------- #
# Source fetchers (raw JSON → list of raw job dicts)
# --------------------------------------------------------------------------- #
async def _get_json(client: httpx.AsyncClient, url: str) -> Any:
    """GET ``url`` and return parsed JSON, or ``None`` on any HTTP error."""

    try:
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.json()
    except (httpx.HTTPError, ValueError) as exc:  # ValueError = bad JSON
        logger.warning("Discovery fetch failed for %s: %s", url, exc)
        return None


async def _fetch_greenhouse(client: httpx.AsyncClient, slug: str) -> list[dict[str, Any]]:
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
    data = await _get_json(client, url)
    return list(data.get("jobs", [])) if isinstance(data, dict) else []


async def _fetch_ashby(client: httpx.AsyncClient, slug: str) -> list[dict[str, Any]]:
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"
    data = await _get_json(client, url)
    return list(data.get("jobs", [])) if isinstance(data, dict) else []


async def _fetch_lever(client: httpx.AsyncClient, slug: str) -> list[dict[str, Any]]:
    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    data = await _get_json(client, url)
    return list(data) if isinstance(data, list) else []


async def _fetch_remotive(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Remotive aggregator — remote-first, worldwide, no visa needed."""
    jobs: list[dict[str, Any]] = []
    seen: set[str] = set()
    # Query per-category so one search term can't cap the result set.
    for category in ("software-dev", "devops"):
        data = await _get_json(
            client, f"https://remotive.com/api/remote-jobs?category={category}&limit=200"
        )
        for item in (data or {}).get("jobs", []) if isinstance(data, dict) else []:
            key = str(item.get("id"))
            if key not in seen:
                seen.add(key)
                jobs.append(item)
    return jobs


async def _fetch_arbeitnow(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Arbeitnow — EU/Germany board that flags visa-sponsoring roles."""
    jobs: list[dict[str, Any]] = []
    for page in (1, 2, 3):
        data = await _get_json(client, f"https://www.arbeitnow.com/api/job-board-api?page={page}")
        batch = (data or {}).get("data", []) if isinstance(data, dict) else []
        if not batch:
            break
        jobs.extend(batch)
    return jobs


async def _fetch_remoteok(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    data = await _get_json(client, "https://remoteok.com/api")
    if not isinstance(data, list):
        return []
    # First element is a legend/metadata object; keep only real postings.
    return [row for row in data if isinstance(row, dict) and row.get("id") and "position" in row]


# --------------------------------------------------------------------------- #
# Normalization: each source → the common ``jobs`` shape
# --------------------------------------------------------------------------- #
def normalize(source: str, raw: dict[str, Any], company: dict[str, Any] | None = None) -> dict[str, Any]:
    """Map one raw source record to the flat common ``jobs`` shape.

    ``company`` (a ``companies`` row) is supplied for per-company ATS sources and
    is ``None`` for aggregator feeds. The returned dict is directly upsertable
    into ``jobs`` (minus the computed ``dedup_key``/``priority_rank``).
    """

    if source == "greenhouse":
        location = (raw.get("location") or {}).get("name")
        job = {
            "external_id": str(raw.get("id")),
            "url": raw.get("absolute_url"),
            "title": raw.get("title") or "",
            "location": location,
            "description": raw.get("content"),
            "posted_at": _parse_dt(raw.get("updated_at") or raw.get("first_published")),
            "tech_stack": None,
            "salary_min": None, "salary_max": None, "salary_currency": None,
        }
    elif source == "ashby":
        job = {
            "external_id": str(raw.get("id")),
            "url": raw.get("jobUrl") or raw.get("applyUrl"),
            "title": raw.get("title") or "",
            "location": raw.get("location"),
            "description": raw.get("descriptionPlain") or raw.get("descriptionHtml"),
            "posted_at": _parse_dt(raw.get("publishedAt") or raw.get("updatedAt")),
            "tech_stack": None,
            "salary_min": None, "salary_max": None,
            "salary_currency": (raw.get("compensation") or {}).get("currency")
            if isinstance(raw.get("compensation"), dict) else None,
        }
        if raw.get("isRemote") is not None:
            job["_remote_hint"] = bool(raw.get("isRemote"))
    elif source == "lever":
        categories = raw.get("categories") or {}
        workplace = (raw.get("workplaceType") or "").lower()
        job = {
            "external_id": str(raw.get("id")),
            "url": raw.get("hostedUrl") or raw.get("applyUrl"),
            "title": raw.get("text") or "",
            "location": categories.get("location"),
            "description": raw.get("descriptionPlain") or raw.get("description"),
            "posted_at": _parse_dt(raw.get("createdAt")),
            "tech_stack": None,
            "salary_min": None, "salary_max": None, "salary_currency": None,
            "_remote_hint": workplace == "remote" if workplace else None,
        }
    elif source == "remoteok":
        job = {
            "external_id": str(raw.get("id")),
            "url": raw.get("url"),
            "title": raw.get("position") or raw.get("title") or "",
            "location": raw.get("location") or "Remote",
            "description": raw.get("description"),
            "posted_at": _parse_dt(raw.get("date")),
            "tech_stack": list(raw.get("tags") or []) or None,
            "salary_min": raw.get("salary_min"),
            "salary_max": raw.get("salary_max"),
            "salary_currency": "USD" if raw.get("salary_min") else None,
            "_remote_hint": True,
            "_company_name": raw.get("company"),
        }
    elif source == "remotive":
        job = {
            "external_id": str(raw.get("id")),
            "url": raw.get("url"),
            "title": raw.get("title") or "",
            "location": raw.get("candidate_required_location") or "Remote",
            "description": raw.get("description"),
            "posted_at": _parse_dt(raw.get("publication_date")),
            "tech_stack": list(raw.get("tags") or []) or None,
            "salary_min": None,
            "salary_max": None,
            "salary_currency": None,
            "_remote_hint": True,
            "_company_name": raw.get("company_name"),
        }
    elif source == "arbeitnow":
        tags = list(raw.get("tags") or [])
        job = {
            "external_id": str(raw.get("slug") or raw.get("id")),
            "url": raw.get("url"),
            "title": raw.get("title") or "",
            "location": raw.get("location") or "Europe",
            "description": raw.get("description"),
            "posted_at": _parse_dt(raw.get("created_at")),
            "tech_stack": tags or None,
            "salary_min": None,
            "salary_max": None,
            "salary_currency": None,
            "_remote_hint": bool(raw.get("remote")),
            "_company_name": raw.get("company_name"),
        }
        # Arbeitnow flags sponsorship explicitly — invaluable for a candidate
        # who needs a visa, so surface it in the description the scorer reads.
        if raw.get("visa_sponsorship") is True:
            job["description"] = f"[VISA SPONSORSHIP OFFERED]\n{job.get('description') or ''}"
    else:  # pragma: no cover - guarded by the source registry
        raise ValueError(f"Unknown discovery source: {source!r}")

    remote_hint = job.pop("_remote_hint", None)
    remote = bool(remote_hint) if remote_hint is not None else _looks_remote(job)
    country = _infer_country(job["location"])

    company_name = job.pop("_company_name", None) or (company or {}).get("name")
    company_domain = (company or {}).get("domain")

    job.update(
        {
            "source": source,
            "remote": remote,
            "country": country,
            "seniority": _infer_seniority(job["title"]),
            "company_name": company_name,
            "company_domain": company_domain,
            "company_id": (company or {}).get("id"),
        }
    )
    return job


def _looks_remote(job: dict[str, Any]) -> bool:
    """Heuristic remote detection from the title/location text."""

    blob = f"{job.get('title', '')} {job.get('location', '')}".lower()
    return "remote" in blob or "anywhere" in blob


# --------------------------------------------------------------------------- #
# Preference filtering (cheap gate, before any LLM spend)
# --------------------------------------------------------------------------- #
def _role_keywords(prefs: dict[str, Any]) -> tuple[str, ...]:
    roles = [r.lower() for r in prefs.get("preferred_roles", []) if isinstance(r, str)]
    return tuple(dict.fromkeys([*roles, *_DEFAULT_ROLE_KEYWORDS]))


def _passes_filters(job: dict[str, Any], prefs: dict[str, Any]) -> bool:
    """Apply role / seniority / remote-location preference gates (plan §3)."""

    title = (job.get("title") or "").lower().strip()
    if not title:
        return False

    # Hard exclusions first. Aggregator feeds carry sales/marketing/clinical
    # postings whose *descriptions* mention "engineer" or "developer"; gating on
    # the description let those through and wasted LLM spend on them.
    if any(tok in title for tok in _EXCLUDE_TITLE_TOKENS):
        return False

    # Role match must be in the TITLE — a job is what its title says it is.
    if not any(kw in title for kw in _role_keywords(prefs)):
        return False

    # Seniority: drop clearly over-qualified postings.
    if job.get("seniority") == "senior":
        return False

    # Remote / location ladder: keep remote, or on-site in a priority location,
    # or unknown location (don't over-drop). Drop clearly off-ladder on-site.
    if not job.get("remote"):
        country = (job.get("country") or "").lower()
        preferred = _preferred_location_tokens(prefs)
        if country and not any(tok in country for tok in preferred):
            return False
    return True


def _preferred_location_tokens(prefs: dict[str, Any]) -> tuple[str, ...]:
    tokens: list[str] = []
    for loc in prefs.get("preferred_locations", []):
        if isinstance(loc, str):
            tokens.append(loc.lower())
    # Broaden "Europe" to common EU country names for on-site matching.
    if any("europe" in t for t in tokens):
        tokens.extend(["germany", "netherlands", "ireland", "france", "spain", "poland", "sweden"])
    if any("usa" in t or "united states" in t for t in tokens):
        tokens.append("united states")
    return tuple(tokens) or ("united states", "europe", "canada")


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #
async def _load_preferences() -> dict[str, Any]:
    row = await fetchrow("SELECT prefs FROM user_preferences WHERE id = 1")
    return _as_dict(row["prefs"]) if row else {}


async def _load_companies(ats_types: Iterable[str]) -> list[dict[str, Any]]:
    ats_list = [a for a in ats_types if a in _ATS_SOURCES]
    if not ats_list:
        return []
    rows = await fetch(
        "SELECT id, name, domain, ats_type, ats_slug FROM companies "
        "WHERE ats_slug IS NOT NULL AND ats_type = ANY($1::text[])",
        ats_list,
    )
    return [dict(r) for r in rows]


async def _collect_raw(
    client: httpx.AsyncClient,
    sources: list[str],
    companies: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Fetch every source concurrently and normalize into common-shape jobs."""

    tasks: list[asyncio.Future] = []
    task_meta: list[tuple[str, dict[str, Any] | None]] = []

    by_ats: dict[str, list[dict[str, Any]]] = {}
    for company in companies:
        by_ats.setdefault(company["ats_type"], []).append(company)

    for source in sources:
        if source == "greenhouse":
            for c in by_ats.get("greenhouse", []):
                tasks.append(_fetch_greenhouse(client, c["ats_slug"]))
                task_meta.append((source, c))
        elif source == "ashby":
            for c in by_ats.get("ashby", []):
                tasks.append(_fetch_ashby(client, c["ats_slug"]))
                task_meta.append((source, c))
        elif source == "lever":
            for c in by_ats.get("lever", []):
                tasks.append(_fetch_lever(client, c["ats_slug"]))
                task_meta.append((source, c))
        elif source == "remoteok":
            tasks.append(_fetch_remoteok(client))
            task_meta.append((source, None))
        elif source == "remotive":
            tasks.append(_fetch_remotive(client))
            task_meta.append((source, None))
        elif source == "arbeitnow":
            tasks.append(_fetch_arbeitnow(client))
            task_meta.append((source, None))
        else:
            logger.warning("Ignoring unknown discovery source: %s", source)

    results = await asyncio.gather(*tasks, return_exceptions=True)

    normalized: list[dict[str, Any]] = []
    for (source, company), result in zip(task_meta, results):
        if isinstance(result, Exception):
            logger.warning("Source %s raised: %s", source, result)
            continue
        for raw in result:
            try:
                normalized.append(normalize(source, raw, company))
            except Exception as exc:  # noqa: BLE001 - one bad record must not abort the run
                logger.debug("Skipping malformed %s record: %s", source, exc)
    return normalized


async def run(sources: list[str] | None = None, limit: int = 200) -> dict[str, Any]:
    """Discover, filter, dedupe and upsert jobs; return new ids + counts.

    Args:
        sources: Subset of :data:`DEFAULT_SOURCES` to pull. ``None`` → all.
        limit: Max number of *candidate* (post-filter) jobs to upsert this run.

    Returns:
        ``{"new_jobs": [<uuid str>, ...], "counts": {"fetched", "new", "duplicates"}}``
        exactly as CONTRACT §2 specifies.
    """

    sources = sources or list(DEFAULT_SOURCES)
    prefs = await _load_preferences()
    companies = await _load_companies(sources)

    async with httpx.AsyncClient(
        timeout=_HTTP_TIMEOUT, headers=_HTTP_HEADERS, follow_redirects=True
    ) as client:
        raw_jobs = await _collect_raw(client, sources, companies)

    fetched = len(raw_jobs)
    passing = [j for j in raw_jobs if _passes_filters(j, prefs)]

    # Rank BEFORE truncating. Otherwise `limit` just keeps whichever source was
    # fetched first (the per-company ATS boards), and the remote/EMEA feeds that
    # actually suit this candidate never survive the cut.
    ranked = sorted(
        (
            (
                compute_priority_rank(
                    j.get("country"), j.get("remote"), j.get("posted_at"), None,
                    j.get("seniority"),
                ),
                j,
            )
            for j in passing
        ),
        key=lambda pair: pair[0],
        reverse=True,
    )
    candidates = ranked[:limit]

    new_ids: list[str] = []
    duplicates = 0
    for priority_rank, job in candidates:
        dedup_key = compute_dedup_key(job["source"], job["external_id"], job["url"])
        inserted_id = await _upsert_job(job, dedup_key, priority_rank)
        if inserted_id is None:
            duplicates += 1
        else:
            new_ids.append(str(inserted_id))

    counts = {"fetched": fetched, "new": len(new_ids), "duplicates": duplicates}
    logger.info("Discovery run: %s", counts)
    return {"new_jobs": new_ids, "counts": counts}


async def _upsert_job(job: dict[str, Any], dedup_key: str, priority_rank: int) -> Any:
    """Insert one job; return the new id, or ``None`` if it already existed."""

    row = await fetchrow(
        """
        INSERT INTO jobs (
            company_id, company_name, source, external_id, dedup_key, url, title,
            location, remote, country, seniority, salary_min, salary_max,
            salary_currency, description, tech_stack, posted_at, status,
            match_score, priority_rank
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14,
                $15, $16, $17, 'discovered', NULL, $18)
        ON CONFLICT (dedup_key) DO NOTHING
        RETURNING id
        """,
        job.get("company_id"),
        job.get("company_name"),
        job["source"],
        job.get("external_id"),
        dedup_key,
        job.get("url"),
        job.get("title") or "Untitled role",
        job.get("location"),
        job.get("remote"),
        job.get("country"),
        job.get("seniority"),
        _num(job.get("salary_min")),
        _num(job.get("salary_max")),
        job.get("salary_currency"),
        job.get("description"),
        job.get("tech_stack"),
        job.get("posted_at"),
        priority_rank,
    )
    return row["id"] if row else None


# --------------------------------------------------------------------------- #
# Small utilities
# --------------------------------------------------------------------------- #
def _as_dict(value: Any) -> dict[str, Any]:
    """Coerce an asyncpg JSONB value (usually ``str``) into a dict."""

    if value is None:
        return {}
    if isinstance(value, (dict, list)):
        return value  # type: ignore[return-value]
    import json

    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return {}


def _num(value: Any) -> float | None:
    """Coerce a possibly-string numeric into a float, else ``None``."""

    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
