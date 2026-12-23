from __future__ import annotations

import re
from urllib.parse import parse_qs, quote_plus, urljoin, urlsplit

from bs4 import BeautifulSoup

from ..fetcher import PoliteFetcher
from ..models import Company
from ..scrapers.common import host_is_directory

SEARCH_URL = "https://html.duckduckgo.com/html/?q="
GENERIC_NAME_TOKENS = {
    "and", "india", "indian", "machine", "machines", "machinery", "plastic",
    "plastics", "injection", "moulding", "molding", "engineering", "industries",
    "industry", "international", "private", "limited", "pvt", "ltd", "company",
    "corporation", "corporate", "enterprise", "enterprises", "technologies",
    "technology", "works", "manufacturers", "manufacturer",
}


def _unwrap_result(href: str) -> str:
    absolute = urljoin("https://duckduckgo.com", href)
    query = parse_qs(urlsplit(absolute).query)
    return query.get("uddg", [absolute])[0]


def _is_company_domain(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return False
    host = parts.hostname.lower().removeprefix("www.")
    return not host_is_directory(host)


TECHNICAL_DISCOVERY_TERMS = '"injection moulding machine" OR "toggle type" OR "servo hydraulic"'


def build_website_query(company: Company) -> str:
    """Build a discovery query that includes technical machine terminology."""
    parts = [f'"{company.company_name}"']
    if company.city:
        parts.append(f'"{company.city}"')
    parts.append(TECHNICAL_DISCOVERY_TERMS)
    parts.append("manufacturer India official")
    return " ".join(parts)


async def find_official_website(
    fetcher: PoliteFetcher,
    company: Company,
) -> str:
    query = build_website_query(company)
    response = await fetcher.get(SEARCH_URL + quote_plus(query))
    if response is None:
        return ""
    soup = BeautifulSoup(response.text, "html.parser")
    for anchor in soup.select("a.result__a, a[data-testid='result-title-a']"):
        candidate = _unwrap_result(anchor.get("href", ""))
        if not _is_company_domain(candidate):
            continue
        host_and_title = f"{urlsplit(candidate).hostname or ''} {anchor.get_text(' ', strip=True)}".casefold()
        raw_tokens = re.findall(r"[a-z0-9]+", company.company_name.casefold())
        tokens = {
            token
            for token in raw_tokens
            if token not in GENERIC_NAME_TOKENS and len(token) >= 3
        }
        if not tokens:
            tokens = {
                token
                for token in raw_tokens
                if token not in {"pvt", "ltd", "llp", "inc", "co", "and"} and len(token) >= 2
            }
        if tokens and any(token in host_and_title for token in tokens):
            return candidate
    return ""
