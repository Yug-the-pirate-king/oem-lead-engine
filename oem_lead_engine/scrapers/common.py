from __future__ import annotations

import re

from bs4 import BeautifulSoup

from ..models import Company
from ..source_tiers import tier_for_source

OEM_MACHINE_RE = re.compile(
    r"\binjection[\s-]*mould(?:ing|er)?\s*(?:m/c|machinery|machines?|press(?:es)?)\b"
    r"|\binjection[\s-]*mold(?:ing|er)?\s*(?:m/c|machinery|machines?|press(?:es)?)\b"
    r"|\bvertical\s+injection\s+m[ou]+ld(?:ing|er)\b",
    re.IGNORECASE,
)
REJECT_RE = re.compile(
    r"\b(?:3d[\s-]*print(?:ing|er)?|filament|additive manufacturing|"
    r"custom plastic moulding service|plastic moulding job work|"
    r"moulding job work|molding job work|job work moulding|job work molding|"
    r"used\s+injection|second[\s-]*hand\s+injection|refurbished\s+injection|"
    r"on\s+rent|rental\s+service|"
    r"paper\s+cutting|die\s+cutting|cnc\s+machine|cnc\s+lathe|vmc\s+machine|"
    r"vnc\s+machine|lathe\s+machine|milling\s+machine|drilling\s+machine|"
    r"rolling\s+mill|sugar\s+mill|bag\s+closing|garment|textile)\b",
    re.IGNORECASE,
)
DIRECTORY_HOSTS = {
    "indiamart.com",
    "tradeindia.com",
    "exportersindia.com",
    "justdial.com",
    "facebook.com",
    "linkedin.com",
    "instagram.com",
    "youtube.com",
    "zaubacorp.com",
    "tofler.in",
    "thecompanycheck.com",
}


def clean_text(value: str) -> str:
    return " ".join(value.split())


def is_machine_oem_candidate(product: str) -> bool:
    if not OEM_MACHINE_RE.search(product or ""):
        return False
    return REJECT_RE.search(product or "") is None


_EMAIL_TEXT_RE = re.compile(r"[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)
_BLOCKED_EMAIL_SUBSTRINGS = (
    "sentry",
    "wixpress",
    "example.com",
    "example.org",
    "example.net",
    "yourdomain",
    "domain.com",
    "indiamart.com",
    "noreply@",
    "no-reply@",
)
_BLOCKED_EMAIL_EXACT = {
    "info@gmail.com",
    "test@gmail.com",
    "admin@gmail.com",
    "example@gmail.com",
    "sales@gmail.com",
    "contact@gmail.com",
}
_BLOCKED_EMAIL_TLDS = (".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif", ".avif", ".js", ".css", ".html", ".pdf")


def extract_emails(soup: BeautifulSoup) -> list[str]:
    from urllib.parse import unquote

    values: set[str] = set()
    for link in soup.select('a[href^="mailto:"]'):
        address = unquote(link.get("href", "").split(":", 1)[-1].split("?", 1)[0])
        for email in re.split(r"[,;]", address):
            email = email.strip().lower()
            if valid_email(email):
                values.add(email)
    text = soup.get_text(" ", strip=True)
    for match in _EMAIL_TEXT_RE.findall(text):
        candidate = match.strip(".,;:()[]{}<>").lower()
        if valid_email(candidate):
            values.add(candidate)
    return sorted(values)


def valid_email(email: str) -> bool:
    if email in _BLOCKED_EMAIL_EXACT:
        return False
    if not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9.-]+\.[a-z]{2,}", email):
        return False
    local, _, domain = email.partition("@")
    if not local or ".." in domain or domain.startswith((".", "-")) or domain.endswith((".", "-")):
        return False
    if any(email.endswith(ext) for ext in _BLOCKED_EMAIL_TLDS):
        return False
    return not any(blocked in email for blocked in _BLOCKED_EMAIL_SUBSTRINGS)


def host_is_directory(host: str) -> bool:
    host = host.lower().split(":", 1)[0].removeprefix("www.")
    return any(host == domain or host.endswith(f".{domain}") for domain in DIRECTORY_HOSTS)


def merge_unique(existing: str, new_values: list[str]) -> str:
    values = [item.strip() for item in existing.split(";") if item.strip()]
    seen = {item.casefold() for item in values}
    for item in new_values:
        normalized = item.strip()
        if normalized and normalized.casefold() not in seen:
            values.append(normalized)
            seen.add(normalized.casefold())
    return "; ".join(values)


def source_record(
    *,
    company_name: str,
    source: str,
    city: str = "",
    product: str = "",
    contact_person: str = "",
    emails: list[str] | None = None,
    source_url: str = "",
    profile_url: str = "",
    evidence: str = "",
) -> Company:
    return Company(
        company_name=clean_text(company_name),
        source=source,
        city=clean_text(city),
        product=clean_text(product),
        contact_person=clean_text(contact_person),
        emails="; ".join(sorted(set(emails or []))),
        source_url=source_url,
        profile_url=profile_url,
        evidence=evidence,
        verification_status="directory_match_review_required",
        source_tier=tier_for_source(source),
    )
