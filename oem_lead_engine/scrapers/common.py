from __future__ import annotations

import re

from bs4 import BeautifulSoup

from ..models import Company
from ..source_tiers import tier_for_source

OEM_MACHINE_RE = re.compile(
    r"\b(?:horizontal|vertical|servo|toggle|hydraulic|electric|all[\s-]*electric|"
    r"plastic|pet|cap|preform|insert|two[\s-]*platen|multi[\s-]*color)?\s*"
    r"(?:injection[\s-]*mould(?:ing|er)?|injection[\s-]*mold(?:ing|er)?|"
    r"injection[\s-]*blow[\s-]*m[ou]+ld(?:ing|er)?)\s*"
    r"(?:m/c|machinery|machines?|press(?:es)?)?\b",
    re.IGNORECASE,
)
# Only matches when the item actually names an IMM machine/machinery/press or vertical/blow injection moulding.
_IMM_EXPLICIT_RE = re.compile(
    r"\binjection[\s-]*m[ou]+ld(?:ing|er)?\s*(?:m/c|machinery|machines?|press(?:es)?)\b"
    r"|\b(?:horizontal|vertical|servo|toggle)\s+injection\s+m[ou]+ld(?:ing|er)?\b"
    r"|\binjection[\s-]*blow[\s-]*m[ou]+ld(?:ing|er)?\s*(?:m/c|machinery|machines?|press(?:es)?)?\b",
    re.IGNORECASE,
)
DEALER_TRADER_RE = re.compile(
    r"\b(?:authorized\s+dealer|authorised\s+dealer|dealer|dealers|trader|traders|"
    r"distributor|distributors|stockist|reseller|channel\s+partner|trading\s+co(?:mpany)?|"
    r"importer(?:\s+and\s+supplier)?|wholesaler|wholesale|machinery\s+store|"
    r"sales\s+(?:&|and)\s+service|agency)\b",
    re.IGNORECASE,
)
REJECT_RE = re.compile(
    r"\b(?:3d[\s-]*print(?:ing|er)?|filament|additive\s+manufacturing|"
    r"custom\s+plastic\s+m[ou]+lding(?:\s+service)?|m[ou]+lded[\s-]*(?:part|parts|component|components|product|products)|"
    r"job\s*work|contract\s+manufacturing|"
    r"used\s+injection|second[\s-]*hand|refurbished|reconditioned|"
    r"on\s+rent|rental|renting|repair(?:ing)?|servicing|maintenance|overhauling|"
    r"spare\s*parts?|screw\s*(?:&|and)?\s*barrel|nitrided\s+screw|bimetallic\s+barrel|nozzle|"
    r"tie\s+bar|ejector\s+pin|hot\s+runner(?:\s+system)?|m[ou]+ld\s+base|"
    r"hopper\s+dryer|auto\s+loader|chiller|cooling\s+tower|m[ou]+ld\s+temp(?:erature)?\s+controller|"
    r"granulator|crusher|conveyor|auxiliary\s+equipment|auxiliaries|"
    r"m[ou]+ld\s+maker|m[ou]+lds?\s*(?:&|and|/)\s*dies?|die\s+maker|"
    r"extrusion\s+blow\s+m[ou]+lding|pet\s+stretch\s+blow|roto\s*m[ou]+lding|"
    r"thermoforming\s+machine|vacuum\s+forming\s+machine|"
    r"paper\s+cutting|die\s+cutting|cnc\s+machine|cnc\s+lathe|vmc\s+machine|"
    r"vnc\s+machine|lathe\s+machine|milling\s+machine|drilling\s+machine|"
    r"wire\s+edm|surface\s+grinder|press\s+brake|shearing\s+machine|punching\s+machine|"
    r"packaging\s+machinery|pouch\s+packing|printing\s+press|"
    r"rolling\s+mill|sugar\s+mill|bag\s+closing|garment|textile)\b",
    re.IGNORECASE,
)
_OWN_MFG_RE = re.compile(
    r"\b(?:manufactur(?:er|ing|es|ed)|oem|in[\s-]*house\s+manufacturing|own\s+manufacturing|factory|plant)\b",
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


def split_products(product: str) -> list[str]:
    return [part.strip() for part in re.split(r"[,;/|\n]+", product or "") if part.strip()]


def evaluate_product_list(product: str, *, company_context: str = "") -> tuple[bool, str]:
    """Judge each product separately so one unrelated item never rejects a real machine OEM."""
    items = split_products(product)
    if not items:
        return False, "empty product description"

    context_text = f"{company_context} {product}".strip()
    if DEALER_TRADER_RE.search(context_text) and not _OWN_MFG_RE.search(context_text):
        return False, "excluded: dealer/trader/distributor/importer without own manufacturing"

    matched_items: list[str] = []
    rejected_reasons: list[str] = []
    for item in items:
        if REJECT_RE.search(item) or DEALER_TRADER_RE.search(item):
            rejected_reasons.append(f"rejected item '{item}'")
            continue
        if _IMM_EXPLICIT_RE.search(item):
            matched_items.append(item)

    if matched_items:
        return True, f"matched IMM product(s): {', '.join(matched_items[:3])}"
    if rejected_reasons:
        return False, "; ".join(rejected_reasons[:2])
    return False, "no qualifying new injection-moulding machine product found"


def is_machine_oem_candidate(product: str, *, company_context: str = "") -> bool:
    kept, _ = evaluate_product_list(product, company_context=company_context)
    return kept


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
