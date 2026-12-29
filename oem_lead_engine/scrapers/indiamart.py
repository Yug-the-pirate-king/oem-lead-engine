from __future__ import annotations

import asyncio
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from ..config import INDIAMART_URL_TEMPLATE
from ..decision_log import log_decision
from ..enrichment.contacts import extract_contact_data
from ..fetcher import PoliteFetcher
from ..models import Company
from .common import clean_text, evaluate_product_list, host_is_directory, source_record


def _card_title(card: Tag) -> str:
    for selector in (
        "a.template7-product-name",
        "h2 a.prdtitle",
        ".ncui-product-title a",
        ".product-title a",
        ".product-title-plain",
        ".name-prd a",
        "h2 a",
        "h3 a",
        "a[title]",
    ):
        element = card.select_one(selector)
        if element:
            title = clean_text(element.get("title", "") or element.get_text(" ", strip=True))
            if title:
                return title
    return ""


def _seller_name(card: Tag) -> tuple[str, str]:
    for selector in (
        "a.template7-seller-name",
        ".template7-seller-info a",
        ".ncui-company-name",
        ".company-linkn",
        ".company-link",
        ".company-name",
        ".ncui-seller-info a",
    ):
        element = card.select_one(selector)
        if element:
            name = clean_text(element.get_text(" ", strip=True))
            href = element.get("href", "")
            return name, href
    return "", ""


def _city_from_card(card: Tag, text: str, default_city: str) -> str:
    locality = card.select_one('[itemprop="addressLocality"]')
    if locality:
        city_name = clean_text(locality.get_text(" ", strip=True))
        city_name = re.sub(r"^deals\s+in\s+", "", city_name, flags=re.IGNORECASE).strip()
        if city_name:
            return city_name
    match = re.search(r"\b(?:in|at)\s+([A-Z][A-Za-z .-]{2,35})", text)
    if match:
        city_name = clean_text(match.group(1).split(",")[0])
        return re.sub(r"^deals\s+in\s+", "", city_name, flags=re.IGNORECASE).strip()
    return default_city.replace("-", " ").title()


def parse_indiamart_page(html: str, url: str, city: str) -> list[Company]:
    soup = BeautifulSoup(html, "html.parser")
    cards: list[Tag] = []
    for selector in (
        "article.template7-product-card",
        ".ncui-card",
        ".centralCard[id^='prod_']",
        "li.card-pdc",
        ".card-pdc",
    ):
        cards.extend(soup.select(selector))
    unique_cards: list[Tag] = []
    seen: set[int] = set()
    for card in cards:
        if id(card) not in seen:
            unique_cards.append(card)
            seen.add(id(card))

    results: list[Company] = []
    for card in unique_cards:
        title = _card_title(card)
        seller, profile_href = _seller_name(card)
        if not seller:
            continue
        card_text = clean_text(card.get_text(" ", strip=True))
        kept, reason = evaluate_product_list(title, company_context=f"{seller} {card_text}")
        log_decision(
            stage="indiamart_parse",
            company_name=seller,
            source="indiamart_biz10",
            decision="keep" if kept else "drop",
            reason=reason,
            evidence_url=url,
        )
        if not kept:
            continue
        seller_url = urljoin(url, profile_href) if profile_href else ""
        seller_host = urlsplit(seller_url).hostname or ""
        is_direct_website = bool(seller_url and seller_host and not host_is_directory(seller_host))
        record = source_record(
            company_name=seller,
            source="indiamart_biz10",
            city=_city_from_card(card, card_text, city),
            product=title,
            source_url=url,
            profile_url="" if is_direct_website else seller_url,
            evidence="IndiaMART biz=10 manufacturer-filtered category listing; verify OEM status",
        )
        if is_direct_website:
            record.website = seller_url
        contacts = extract_contact_data(card, card_text)
        if contacts["phones"]:
            record.phones = "; ".join(sorted(contacts["phones"]))
        if contacts["whatsapp"]:
            record.whatsapp = "; ".join(sorted(contacts["whatsapp"]))
        if contacts["emails"]:
            record.emails = "; ".join(sorted(contacts["emails"]))
        results.append(record)
    return results


_PAN_INDIA_SLUGS = (
    "injection-molding-machines.html?biz=10",
    "plastic-injection-moulding-machine.html?biz=10",
    "vertical-injection-moulding-machine.html?biz=10",
    "hydraulic-injection-molding-machine.html?biz=10",
    "servo-motor-injection-moulding-machine.html?biz=10",
)


async def discover_indiamart(
    fetcher: PoliteFetcher,
    cities: tuple[str, ...] | list[str],
) -> list[Company]:
    companies: list[Company] = []
    request_count = 0
    for city in cities:
        slug = city.strip().lower()
        if slug in {"india", "pan-india", "all"}:
            slug = "impcat"
        templates = (
            [f"https://dir.indiamart.com/impcat/{path}" for path in _PAN_INDIA_SLUGS]
            if slug == "impcat"
            else [INDIAMART_URL_TEMPLATE.format(city=slug)]
        )
        for url in templates:
            if fetcher.is_rate_limited(url):
                return companies
            if request_count > 0:
                await asyncio.sleep(3.5)
            request_count += 1
            response = await fetcher.get(url)
            if response is None:
                if fetcher.is_rate_limited(url):
                    return companies
                continue
            default_city = "India" if slug == "impcat" else slug
            companies.extend(parse_indiamart_page(response.text, url, default_city))
    return companies
