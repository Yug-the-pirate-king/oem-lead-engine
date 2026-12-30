from __future__ import annotations

import logging
import os
import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..decision_log import log_decision
from ..enrichment.contacts import _phone_sort_key, normalize_indian_phone
from ..models import Company
from .common import clean_text, evaluate_product_list, host_is_directory, source_record

logger = logging.getLogger(__name__)

APIFY_ACTOR_ID = "thirdwatch~indiamart-supplier-scraper"
APIFY_RUN_SYNC_URL = f"https://api.apify.com/v2/acts/{APIFY_ACTOR_ID}/run-sync-get-dataset-items"

DEFAULT_APIFY_IMM_QUERIES: tuple[str, ...] = (
    "injection moulding machine manufacturer",
    "injection molding machine manufacturer",
    "horizontal injection moulding machine manufacturer",
    "vertical injection moulding machine manufacturer",
    "servo injection moulding machine manufacturer",
    "toggle injection moulding machine manufacturer",
    "injection blow moulding machine manufacturer",
    "hydraulic injection moulding machine manufacturer",
)

PAN_INDIA_APIFY_CITIES: tuple[str, ...] = (
    "ahmedabad", "mumbai", "delhi", "rajkot", "pune", "vadodara", "surat",
    "vasai", "thane", "vapi", "ankleshwar", "faridabad", "noida", "greater-noida",
    "ghaziabad", "gurugram", "chennai", "coimbatore", "hosur", "bengaluru",
    "hyderabad", "kolkata", "howrah", "ludhiana", "nashik", "indore", "jaipur",
    "kanpur", "aurangabad", "nagpur", "baddi", "haridwar", "madurai",
    "visakhapatnam", "chandigarh",
)


def build_pan_india_apify_queries(
    cities: tuple[str, ...] | list[str] | None = None,
) -> list[str]:
    """Build Pan-India IMM manufacturer search queries across major industrial hubs."""
    queries = list(DEFAULT_APIFY_IMM_QUERIES)
    target_cities = cities if cities is not None else PAN_INDIA_APIFY_CITIES
    for slug in target_cities:
        clean_slug = slug.strip().lower()
        if not clean_slug or clean_slug in {"impcat", "india", "pan-india", "all"}:
            continue
        city = clean_slug.replace("-", " ")
        for q in (
            f"injection moulding machine manufacturer {city}",
            f"injection molding machine manufacturer {city}",
        ):
            if q not in queries:
                queries.append(q)
    return queries

_FAILOVER_STATUS_CODES = {401, 402, 403, 429}


def parse_apify_tokens(raw_tokens: str | None = None) -> list[str]:
    """Parse comma/newline/semicolon-separated Apify API tokens and numbered APIFY_API_KEY* vars."""
    if raw_tokens is not None:
        sources = [raw_tokens]
    else:
        sources = [
            os.getenv("APIFY_TOKENS") or "",
            os.getenv("APIFY_TOKEN") or "",
            *(os.getenv(f"APIFY_API_KEY{i}") or "" for i in range(1, 10)),
        ]
    tokens: list[str] = []
    for raw in sources:
        for part in re.split(r"[,;\r\n]+", raw):
            tok = part.strip()
            if not tok or tok.startswith("paste_") or tok in {"apify_api_key1", "apify_api_key2"}:
                continue
            if tok not in tokens:
                tokens.append(tok)
    return tokens


def _first_str(item: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return clean_text(val)
        if isinstance(val, (int, float)):
            return str(val)
    return ""


def _extract_apify_phones(item: dict[str, Any]) -> list[str]:
    raw_values: list[str] = []
    for key in ("phone", "phones", "mobile", "contactNumber", "contact_number", "telephone"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            raw_values.extend(re.split(r"[,;/|\n]+", val))
        elif isinstance(val, list):
            for entry in val:
                if isinstance(entry, (str, int, float)):
                    raw_values.append(str(entry))

    normalized: list[str] = []
    for candidate in raw_values:
        num = normalize_indian_phone(candidate, allow_landline=True)
        if num and num not in normalized:
            normalized.append(num)
    return sorted(normalized, key=_phone_sort_key)


def parse_apify_items(items: list[dict[str, Any]]) -> list[Company]:
    """Filter and normalize raw Apify IndiaMART dataset items into Company records."""
    results: list[Company] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        company_name = _first_str(
            item,
            ("companyName", "company_name", "sellerName", "seller_name", "supplierName", "supplier"),
        )
        if not company_name:
            continue
        product = _first_str(
            item,
            ("title", "productName", "product_name", "product", "name"),
        )
        category = _first_str(item, ("category", "matchedCategory", "matched_category"))
        city = _first_str(item, ("city", "location", "addressLocality"))
        product_url = _first_str(item, ("url", "productUrl", "product_url", "link"))
        seller_url = _first_str(item, ("sellerUrl", "seller_url", "companyUrl", "website"))

        combined_product = "; ".join(filter(None, [product, category]))
        kept, reason = evaluate_product_list(
            combined_product,
            company_context=f"{company_name} {category}",
        )
        log_decision(
            stage="apify_indiamart_parse",
            company_name=company_name,
            source="indiamart_apify",
            decision="keep" if kept else "drop",
            reason=reason,
            evidence_url=product_url or seller_url,
        )
        if not kept:
            continue

        phones = _extract_apify_phones(item)
        website = ""
        profile_url = product_url
        if seller_url:
            host = urlsplit(seller_url).hostname or ""
            if host and not host_is_directory(host):
                website = seller_url
            elif not profile_url:
                profile_url = seller_url

        record = source_record(
            company_name=company_name,
            source="indiamart_apify",
            city=city,
            product=product or category,
            source_url=product_url or APIFY_RUN_SYNC_URL,
            profile_url=profile_url,
            evidence=f"Apify IndiaMART ({category or 'search'}): {product or company_name}",
        )
        if phones:
            record.phones = "; ".join(phones)
        if website:
            record.website = website
        results.append(record)
    return results


async def discover_apify_indiamart(
    client: httpx.AsyncClient,
    *,
    tokens: list[str] | None = None,
    queries: tuple[str, ...] | list[str] | None = None,
    category: str = "industrial-machinery",
    max_items_per_query: int = 30,
    batch_size: int = 4,
) -> list[Company]:
    """Run Apify IndiaMART actor with Pan-India queries and multi-key failover."""
    token_list = tokens if tokens is not None else parse_apify_tokens()
    if not token_list:
        return []

    query_list = list(queries) if queries is not None else build_pan_india_apify_queries()
    batches = [query_list[i : i + batch_size] for i in range(0, len(query_list), batch_size)]

    all_items: list[dict[str, Any]] = []
    token_idx = 0

    for batch in batches:
        payload: dict[str, Any] = {
            "queries": batch,
            "maxItems": max_items_per_query * len(batch),
        }
        if category:
            payload["category"] = category

        while token_idx < len(token_list):
            token = token_list[token_idx]
            try:
                resp = await client.post(
                    APIFY_RUN_SYNC_URL,
                    params={"token": token},
                    json=payload,
                    timeout=300.0,
                )
            except httpx.HTTPError as exc:
                logger.warning(
                    "Apify request failed for batch %r: %s: %s",
                    batch[:2],
                    type(exc).__name__,
                    exc,
                )
                break

            if resp.status_code in _FAILOVER_STATUS_CODES:
                logger.warning(
                    "Apify token #%d returned HTTP %s; failing over to next key.",
                    token_idx + 1,
                    resp.status_code,
                )
                token_idx += 1
                continue

            if resp.status_code >= 400:
                logger.warning(
                    "Apify returned HTTP %s for batch %r: %s",
                    resp.status_code,
                    batch[:2],
                    resp.text[:200],
                )
                break

            data = resp.json()
            if isinstance(data, list):
                all_items.extend(data)
            break

        if token_idx >= len(token_list):
            logger.warning("All configured Apify tokens exhausted or rejected.")
            break

    return parse_apify_items(all_items)
