from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from rapidfuzz import fuzz

from .models import Company
from .scrapers.common import host_is_directory
from .source_tiers import best_tier, tier_for_source

FREE_EMAIL_DOMAINS = {
    "gmail.com",
    "yahoo.com",
    "yahoo.co.in",
    "outlook.com",
    "hotmail.com",
    "live.com",
    "rediffmail.com",
    "aol.com",
    "icloud.com",
    "protonmail.com",
}

_LEGAL_SUFFIX_RE = re.compile(
    r"\b(?:private|pvt|limited|ltd|llp|plc|inc|incorporated|corp|corporation|"
    r"company|co|opc)\b"
)
_FUZZY_THRESHOLD = 85


def normalize_name(name: str) -> str:
    """Stable storage key normalization. Keep unchanged for database compatibility."""
    value = re.sub(r"[^a-z0-9]+", " ", (name or "").casefold())
    value = re.sub(
        r"\b(private limited|pvt ltd|pvt|limited|ltd|llp|india|company|co)\b",
        " ",
        value,
    )
    return " ".join(value.split())


def legal_entity_key(name: str) -> str:
    """Additional suffix-stripped key used only for high-confidence matching."""
    return " ".join(_LEGAL_SUFFIX_RE.sub(" ", normalize_name(name)).split())


def _join_values(left: str, right: str) -> str:
    values = [part.strip() for part in (left or "").split(";") if part.strip()]
    seen = {value.casefold() for value in values}
    for part in (right or "").split(";"):
        value = part.strip()
        if value and value.casefold() not in seen:
            values.append(value)
            seen.add(value.casefold())
    return "; ".join(values)


def _website_host(company: Company) -> str:
    raw = (company.website or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"https://{raw}"
    try:
        host = (urlsplit(raw).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""
    if not host or host_is_directory(host):
        return ""
    return host


def _email_domains(company: Company) -> set[str]:
    domains: set[str] = set()
    for address in (company.emails or "").split(";"):
        address = address.strip().casefold()
        if "@" not in address:
            continue
        domain = address.rsplit("@", 1)[1].strip()
        if domain and domain not in FREE_EMAIL_DOMAINS:
            domains.add(domain)
    return domains


def _phone_set(company: Company) -> set[str]:
    values: set[str] = set()
    for field in (company.phones, company.whatsapp):
        for raw in (field or "").split(";"):
            digits = re.sub(r"\D", "", raw)
            if len(digits) >= 10:
                values.add(digits[-10:])
    return values


def corroborated_by_contact(left: Company, right: Company) -> bool:
    left_host = _website_host(left)
    right_host = _website_host(right)
    if left_host and right_host and left_host == right_host:
        return True
    if _email_domains(left) & _email_domains(right):
        return True
    return bool(_phone_set(left) & _phone_set(right))


def name_similarity(left: Company, right: Company) -> int:
    left_key = normalize_name(left.company_name)
    right_key = normalize_name(right.company_name)
    if not left_key or not right_key:
        return 0
    if left_key == right_key or (
        len(legal_entity_key(left.company_name)) >= 3
        and legal_entity_key(left.company_name) == legal_entity_key(right.company_name)
    ):
        return 100
    return int(round(fuzz.WRatio(left_key, right_key)))


def are_likely_same_company(left: Company, right: Company) -> bool:
    """Conservative entity resolution: only merge with strong corroboration."""
    left_key = normalize_name(left.company_name)
    right_key = normalize_name(right.company_name)
    if not left_key or not right_key:
        return False
    if left_key == right_key:
        return True
    left_legal = legal_entity_key(left.company_name)
    if len(left_legal) >= 3 and left_legal == legal_entity_key(right.company_name):
        return True
    return corroborated_by_contact(left, right) and name_similarity(left, right) >= _FUZZY_THRESHOLD


def _merge_technical_specs(left: str, right: str) -> str:
    try:
        left_data = json.loads(left) if left else {}
        right_data = json.loads(right) if right else {}
    except (TypeError, ValueError):
        return left or right
    if not isinstance(left_data, dict) or not isinstance(right_data, dict):
        return left or right
    merged: dict[str, list[str]] = {}
    for source in (left_data, right_data):
        for key, values in source.items():
            if not isinstance(values, list):
                continue
            bucket = merged.setdefault(str(key), [])
            seen = {str(item).casefold() for item in bucket}
            for item in values:
                text = str(item)
                if text.casefold() not in seen and len(bucket) < 4:
                    bucket.append(text)
                    seen.add(text.casefold())
    return json.dumps(merged, ensure_ascii=False, sort_keys=True) if merged else ""


def _merge_into(target: Company, incoming: Company) -> None:
    target.source = _join_values(target.source, incoming.source)
    target.emails = _join_values(target.emails, incoming.emails)
    target.phones = _join_values(target.phones, incoming.phones)
    target.whatsapp = _join_values(target.whatsapp, incoming.whatsapp)
    target.evidence = _join_values(target.evidence, incoming.evidence)
    for field in ("city", "product", "contact_person", "website", "profile_url"):
        if not getattr(target, field) and getattr(incoming, field):
            setattr(target, field, getattr(incoming, field))
    target.source_tier = best_tier(
        target.source_tier,
        incoming.source_tier,
        tier_for_source(target.source),
        tier_for_source(incoming.source),
    )
    target.technical_specs = _merge_technical_specs(
        target.technical_specs, incoming.technical_specs
    )


def dedupe_companies(companies: list[Company]) -> list[Company]:
    """Merge exact duplicates and conservative fuzzy duplicates within a run."""
    representatives: list[Company] = []
    key_to_index: dict[str, int] = {}
    for company in companies:
        key = normalize_name(company.company_name)
        if not key:
            continue
        company.source_tier = best_tier(
            company.source_tier, tier_for_source(company.source)
        )
        exact_index = key_to_index.get(key)
        if exact_index is not None:
            _merge_into(representatives[exact_index], company)
            continue
        candidates: list[tuple[int, int]] = []
        for index, representative in enumerate(representatives):
            if are_likely_same_company(representative, company):
                candidates.append((name_similarity(representative, company), index))
        if candidates:
            candidates.sort(key=lambda item: (-item[0], item[1]))
            if len(candidates) == 1 or candidates[0][0] - candidates[1][0] >= 3:
                chosen = candidates[0][1]
                _merge_into(representatives[chosen], company)
                key_to_index[key] = chosen
                continue
        key_to_index[key] = len(representatives)
        representatives.append(company)
    return representatives
