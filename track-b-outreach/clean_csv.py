"""Clean, validate and import the recruiter CSV into ``outreach_contacts``.

The source sheet (``sheet_20260720_171706_generated_by_Kimi_AI.csv``) is a
two-column layout ``#,Email,#,Email`` (~109 rows; left column rows 1-55, right
column rows 56-109). It contains at least one malformed address
(``Humanresource@@sro.org.sa`` — double ``@``) and several free-provider inboxes
(``@yahoo.com``, ``@hotmail.com``, ``@gmail.com``, ``@rediffmail.com``,
``@myway.com``) which deliver/respond poorly.

Pipeline (see ../PRoject-Plans/Arch/20-COLD-EMAIL-OUTREACH.md §2):
    parse both columns -> dedupe -> syntax validate (email-validator, with a
    double-``@`` repair) -> best-effort MX/domain check (dnspython) -> derive
    company_name + domain + country_guess from the domain -> upsert into
    ``outreach_contacts`` (ON CONFLICT (email) DO NOTHING) with
    ``status='queued'`` for valid rows and ``status='invalid'`` otherwise.

Usage:
    python clean_csv.py --csv <path>      # default: OUTREACH_CSV_PATH env

Table/columns per CONTRACT.md §4.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import re
from dataclasses import dataclass
from pathlib import Path

import dns.resolver
from email_validator import EmailNotValidError, validate_email

from config import Settings, connect, get_settings

# --- Free email providers: valid to send to, but lower trust / response odds.
# Kept as an explicit set so the summary can tier the list (plan §7).
FREE_PROVIDERS: frozenset[str] = frozenset(
    {
        "gmail.com",
        "yahoo.com",
        "ymail.com",
        "hotmail.com",
        "outlook.com",
        "live.com",
        "msn.com",
        "aol.com",
        "rediffmail.com",
        "myway.com",
        "gmx.com",
        "mail.com",
        "protonmail.com",
        "icloud.com",
    }
)

# --- Multi-label public suffixes seen in this (Gulf-heavy) list, longest first.
# Used to find the registrable label for company_name derivation.
_MULTI_SUFFIXES: tuple[str, ...] = (
    "com.sa",
    "net.sa",
    "org.sa",
    "gov.sa",
    "edu.sa",
    "sa.com",
    "com.ae",
    "net.ae",
    "org.ae",
    "gov.ae",
    "com.om",
    "net.om",
    "co.uk",
    "com.eg",
)

# --- ccTLD -> country. Only guess what the TLD honestly encodes (no inference
# from company names, per the no-fabrication rule).
_CCTLD_COUNTRY: dict[str, str] = {
    "sa": "Saudi Arabia",
    "ae": "United Arab Emirates",
    "om": "Oman",
    "eg": "Egypt",
    "qa": "Qatar",
    "kw": "Kuwait",
    "bh": "Bahrain",
    "es": "Spain",
    "uk": "United Kingdom",
    "in": "India",
}


@dataclass
class Contact:
    """A parsed + validated contact row ready to upsert into the DB."""

    email: str
    email_valid: bool
    company_name: str | None
    domain: str | None
    country_guess: str | None
    source_row: int
    status: str  # 'queued' (valid) or 'invalid'
    is_free_provider: bool


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
def parse_rows(csv_path: Path) -> list[tuple[int, str]]:
    """Read both ``(#, Email)`` column pairs from the sheet.

    Returns a list of ``(source_row, raw_email)`` tuples in file order,
    skipping the header, blank cells and any trailing free-text lines.
    """
    pairs: list[tuple[int, str]] = []
    with csv_path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        for cells in reader:
            # Each data row is: [#, Email, #, Email, (trailing empty)].
            for num_cell, email_cell in ((0, 1), (2, 3)):
                if len(cells) <= email_cell:
                    continue
                num_raw = cells[num_cell].strip()
                email_raw = cells[email_cell].strip()
                if not num_raw.isdigit() or "@" not in email_raw:
                    continue
                pairs.append((int(num_raw), email_raw))
    return pairs


def repair_email(raw: str) -> str:
    """Best-effort repair of common typos (collapse repeated ``@``, trim spaces).

    Example: ``Humanresource@@sro.org.sa`` -> ``Humanresource@sro.org.sa``.
    Only structural repairs are made; the result is re-validated by the caller.
    """
    cleaned = raw.strip().strip(".,;")
    cleaned = re.sub(r"@{2,}", "@", cleaned)  # double (or more) @ -> single
    cleaned = cleaned.replace(" ", "")
    return cleaned


# --------------------------------------------------------------------------- #
# Domain-derived enrichment
# --------------------------------------------------------------------------- #
def _public_suffix(domain: str) -> str:
    """Return the matched public suffix for ``domain`` (multi-label or TLD)."""
    for suffix in _MULTI_SUFFIXES:
        if domain == suffix or domain.endswith("." + suffix):
            return suffix
    return domain.rsplit(".", 1)[-1]


def derive_company_name(domain: str, is_free: bool) -> str | None:
    """Derive a human company name from the registrable domain label.

    e.g. ``mynaghi.com.sa`` -> ``Mynaghi``, ``sa.abb.com`` -> ``Abb``.
    Returns ``None`` for free-provider domains (the inbox is a person, not a
    company) so personalization stays honest.
    """
    if is_free:
        return None
    suffix = _public_suffix(domain)
    head = domain[: -(len(suffix) + 1)] if domain.endswith(suffix) else domain
    label = head.rsplit(".", 1)[-1] if head else domain.split(".", 1)[0]
    label = label.replace("-", " ").replace("_", " ").strip()
    if not label:
        return None
    # Title-case but keep short all-caps tokens (e.g. STC, ABB) recognizable.
    return label.upper() if len(label) <= 4 else label.title()


def derive_country(domain: str) -> str | None:
    """Guess the country from the domain's ccTLD (honest, TLD-only)."""
    tld = domain.rsplit(".", 1)[-1].lower()
    return _CCTLD_COUNTRY.get(tld)


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
def _mx_exists(domain: str) -> bool | None:
    """Best-effort MX/A lookup for ``domain``.

    Returns ``True`` if the domain can receive mail, ``False`` if the lookup
    succeeded but found nothing (NXDOMAIN / no records), and ``None`` if the
    lookup itself failed (no network / timeout) so it stays non-blocking.
    """
    resolver = dns.resolver.Resolver()
    resolver.lifetime = 5.0
    resolver.timeout = 5.0
    try:
        answers = resolver.resolve(domain, "MX")
        return len(answers) > 0
    except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
        # No MX — fall back to an A record (some hosts accept mail on the A host).
        try:
            resolver.resolve(domain, "A")
            return True
        except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
            return False
        except dns.exception.DNSException:
            return None
    except dns.exception.DNSException:
        return None


def build_contact(source_row: int, raw_email: str, check_mx: bool) -> Contact:
    """Validate + enrich one raw address into a ``Contact``.

    Syntax is checked with email-validator (after a structural repair pass);
    domain deliverability is a *best-effort* MX check that can only downgrade a
    row to invalid when the lookup positively fails — never on a network error.
    """
    candidate = repair_email(raw_email)
    try:
        result = validate_email(candidate, check_deliverability=False)
        normalized = result.normalized.lower()
        domain = result.domain.lower()
        syntax_ok = True
    except EmailNotValidError:
        normalized = candidate.lower()
        domain = candidate.split("@", 1)[1].lower() if "@" in candidate else ""
        syntax_ok = False

    is_free = domain in FREE_PROVIDERS
    valid = syntax_ok

    if valid and check_mx and not is_free:
        mx = _mx_exists(domain)
        if mx is False:  # positively no mail host; None (unknown) is tolerated
            valid = False

    return Contact(
        email=normalized,
        email_valid=valid,
        company_name=derive_company_name(domain, is_free) if domain else None,
        domain=domain or None,
        country_guess=derive_country(domain) if domain else None,
        source_row=source_row,
        status="queued" if valid else "invalid",
        is_free_provider=is_free,
    )


# --------------------------------------------------------------------------- #
# Persistence
# --------------------------------------------------------------------------- #
UPSERT_SQL = """
INSERT INTO outreach_contacts
    (email, email_valid, company_name, domain, country_guess, source_row, status)
VALUES ($1, $2, $3, $4, $5, $6, $7)
ON CONFLICT (email) DO NOTHING
"""


async def upsert_contacts(contacts: list[Contact], settings: Settings) -> int:
    """Upsert contacts, idempotently (ON CONFLICT (email) DO NOTHING).

    Returns the number of rows actually inserted (i.e. not pre-existing).
    """
    conn = await connect(settings)
    inserted = 0
    try:
        for c in contacts:
            status = await conn.execute(
                UPSERT_SQL,
                c.email,
                c.email_valid,
                c.company_name,
                c.domain,
                c.country_guess,
                c.source_row,
                c.status,
            )
            # asyncpg returns 'INSERT 0 1' on insert, 'INSERT 0 0' on conflict.
            if status.endswith("1"):
                inserted += 1
    finally:
        await conn.close()
    return inserted


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def clean(csv_path: Path, check_mx: bool) -> list[Contact]:
    """Parse + dedupe + validate the CSV into a list of unique ``Contact``s."""
    seen: set[str] = set()
    contacts: list[Contact] = []
    for source_row, raw_email in parse_rows(csv_path):
        contact = build_contact(source_row, raw_email, check_mx=check_mx)
        if contact.email in seen:
            continue
        seen.add(contact.email)
        contacts.append(contact)
    return contacts


def summarize(contacts: list[Contact], inserted: int) -> str:
    """Build the human-readable summary printed at the end of a run."""
    total = len(contacts)
    valid = sum(1 for c in contacts if c.email_valid)
    invalid = total - valid
    free = sum(1 for c in contacts if c.is_free_provider)
    return (
        "\n=== Track B — CSV clean summary ===\n"
        f"  total unique addresses : {total}\n"
        f"  valid (queued)         : {valid}\n"
        f"  invalid                : {invalid}\n"
        f"  free-provider inboxes  : {free}\n"
        f"  newly inserted         : {inserted}\n"
        f"  already present (skip) : {total - inserted}\n"
    )


async def _run(csv_path: Path, check_mx: bool) -> None:
    settings = get_settings()
    contacts = clean(csv_path, check_mx=check_mx)
    inserted = await upsert_contacts(contacts, settings)
    print(summarize(contacts, inserted))


def main() -> None:
    """Entry point: ``python clean_csv.py --csv <path>``."""
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Clean + import the recruiter CSV.")
    parser.add_argument(
        "--csv",
        default=settings.outreach_csv_path,
        help="Path to the recruiter CSV (default: OUTREACH_CSV_PATH).",
    )
    parser.add_argument(
        "--no-mx",
        action="store_true",
        help="Skip the DNS/MX deliverability check (offline / faster).",
    )
    args = parser.parse_args()

    csv_path = Path(args.csv).expanduser()
    if not csv_path.is_file():
        raise SystemExit(f"CSV not found: {csv_path}")

    asyncio.run(_run(csv_path, check_mx=not args.no_mx))


if __name__ == "__main__":
    main()
