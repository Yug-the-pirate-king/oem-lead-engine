from __future__ import annotations

import csv
import io
import re
from urllib.parse import urljoin, urlsplit

from ..config import (
    MAX_CSV_BYTES,
    PLASTIVISION_EXHIBITORS_PAGE,
    PLASTIVISION_EXHIBITORS_URL,
)
from ..fetcher import PoliteFetcher
from ..models import Company
from ..source_tiers import TRADE_SHOW
from ..text_processing import repair_text
from .common import clean_text, source_record

TRADE_SHOW_SOURCE = "plastivision"

# Conservative name-only filter. The exhibitor CSV has no product category, so
# this is a discovery hint only and never an OEM/application qualification.
TRADE_SHOW_MACHINE_NAME_RE = re.compile(
    r"\b(?:injection|blow|extrusion|extruder|roto(?:mou|mo)lding|plastic|plastics|"
    r"packaging|packing|auxiliar(?:y|ies)|chiller|robot(?:ic|s)?|servo)\b"
    r".{0,55}\b(?:machine|machines|machinery|machineries|technik|equipment|"
    r"systems?|automations?|press(?:es)?)\b"
    r"|\b(?:machine|machines|machinery|machineries|extrusion\s+tech(?:nik)?|"
    r"plastic\s+machinery|plastics\s+machinery|packaging\s+machin(?:e|es|ery|eries)|"
    r"machine\s+tools?|extruder)\b",
    re.I,
)
_NON_OEM_NAME_RE = re.compile(
    r"\b(?:job\s*work|second[\s-]*hand|used\s+machines?|spares?|spare\s+parts?|"
    r"traders?|trading|distributors?|dealers?)\b",
    re.I,
)
_CSV_URL_RE = re.compile(r"const\s+csvUrl\s*=\s*['\"]([^'\"]+)['\"]")
_FALLBACK_CSV_RE = re.compile(r"['\"]([^'\"]+\.csv(?:\?[^'\"]*)?)['\"]", re.I)


def _split_exhibitor_names(raw_name: str) -> list[str]:
    # Split shared booths such as "ACME MACHINES PVT LTD / ACME TECH" without
    # breaking names like "M/S".
    parts = re.split(r"\s*/\s+|\s+/\s*", raw_name)
    return [clean_text(part) for part in parts if clean_text(part)]


def parse_plastivision_csv(
    text: str,
    *,
    source_url: str = PLASTIVISION_EXHIBITORS_URL,
    country: str = "INDIA",
) -> list[Company]:
    """Parse Plastivision's public exhibitor CSV into unverified candidates.

    The CSV contains only exhibitor names and a country/remark column. Names
    matching a conservative machine keyword are kept for later website
    discovery; OEM status, category, and contacts remain unverified.
    """
    cleaned = (text or "").lstrip("\ufeff")
    if not cleaned.strip():
        return []
    rows = list(csv.reader(io.StringIO(cleaned)))
    if len(rows) < 2:
        return []
    headers = [clean_text(header).casefold() for header in rows[0]]
    name_index = next(
        (
            index
            for index, header in enumerate(headers)
            if "name" in header and "exhibitor" in header
        ),
        0,
    )
    country_index = next(
        (
            index
            for index, header in enumerate(headers)
            if "country" in header or "remark" in header
        ),
        1,
    )
    default_country = (country or "").strip().casefold()
    results: list[Company] = []
    seen: set[str] = set()
    for row in rows[1:]:
        if len(row) <= max(name_index, country_index):
            continue
        raw_name = repair_text(row[name_index])
        row_country = repair_text(row[country_index])
        if default_country and row_country.casefold() != default_country:
            continue
        if not raw_name:
            continue
        for name in _split_exhibitor_names(raw_name):
            if not name or _NON_OEM_NAME_RE.search(name):
                continue
            if not TRADE_SHOW_MACHINE_NAME_RE.search(name):
                continue
            key = name.casefold()
            if key in seen:
                continue
            seen.add(key)
            record = source_record(
                company_name=name,
                source=TRADE_SHOW_SOURCE,
                source_url=source_url,
                evidence=(
                    f"Plastivision exhibitor list ({row_country or 'unknown country'}) "
                    "machine-name keyword match; category and OEM status unverified"
                ),
            )
            record.source_tier = TRADE_SHOW
            results.append(record)
    return results


def parse_csv_url_from_html(
    html: str,
    page_url: str = PLASTIVISION_EXHIBITORS_PAGE,
) -> str:
    """Find the exhibitor CSV URL referenced by the public exhibitor page."""
    if not html:
        return ""
    match = _CSV_URL_RE.search(html) or _FALLBACK_CSV_RE.search(html)
    if not match:
        return ""
    resolved = urljoin(page_url, match.group(1).strip())
    parts = urlsplit(resolved)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return ""
    return resolved


async def discover_plastivision(
    fetcher: PoliteFetcher,
    *,
    page_url: str = PLASTIVISION_EXHIBITORS_PAGE,
    fallback_csv_url: str = PLASTIVISION_EXHIBITORS_URL,
    country: str = "INDIA",
) -> list[Company]:
    csv_url = fallback_csv_url
    page_response = await fetcher.get(page_url)
    if page_response is not None:
        discovered_url = parse_csv_url_from_html(page_response.text, str(page_response.url))
        if discovered_url:
            csv_url = discovered_url
    response = await fetcher.get(csv_url, max_bytes=MAX_CSV_BYTES)
    if response is None:
        return []
    return parse_plastivision_csv(
        response.text,
        source_url=str(response.url),
        country=country,
    )
