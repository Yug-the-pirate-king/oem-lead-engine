from __future__ import annotations

import csv
import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from ..decision_log import log_decision
from ..enrichment.contacts import _phone_sort_key, normalize_indian_phone
from ..models import Company
from ..source_tiers import GEO_CLUSTER
from .common import (
    DEALER_TRADER_RE,
    REJECT_RE,
    _OWN_MFG_RE,
    clean_text,
    evaluate_product_list,
    host_is_directory,
    is_machine_oem_candidate,
    valid_email,
)

_JOB_TOPIC_RE = re.compile(r"injection|mould|mold|plastic\s+machin", re.IGNORECASE)
_NON_OEM_CATEGORY_RE = re.compile(
    r"\b(?:plastic injection molding workshop|mold maker|mould maker|"
    r"molding supplier|moulding supplier|plastic fabrication company)\b",
    re.IGNORECASE,
)
_OEM_CATEGORY_RE = re.compile(
    r"\b(?:manufacturer|industrial equipment supplier|machinery|machine shop|"
    r"hydraulic equipment supplier|plastic products supplier|exporter)\b",
    re.IGNORECASE,
)
_NON_IMM_MACHINE_RE = re.compile(
    r"\b(?:paper\s+cutting|die\s+cutting|lathe\s+machine|cnc\s+machine|cnc\s+lathe|"
    r"vmc|vnc|milling\s+machine|drilling\s+machine|rolling\s+mill|sugar\s+mill|"
    r"bag\s+closing|garment|textile|woodworking|printing\s+machine|laser\s+cutting|"
    r"wire\s+cut|slotting\s+machine|grinding\s+machine|shaping\s+machine|"
    r"shearing\s+machine|press\s+brake|corrugated|packaging\s+machine|pouch\s+making)\b",
    re.IGNORECASE,
)
_TITLE_SPLIT_RE = re.compile(r"\s+[|\u2013\u2014-]\s+")


def _clean_gmaps_company_name(raw_title: str) -> str:
    title = clean_text(raw_title)
    if not title:
        return ""
    if " | " in title:
        return clean_text(title.split(" | ", 1)[0])
    parts = _TITLE_SPLIT_RE.split(title, maxsplit=1)
    if len(parts) == 2 and any(
        kw in parts[1].lower()
        for kw in ("manufacturer", "mould", "mold", "machine", "supplier", "exporter", "india")
    ):
        return clean_text(parts[0])
    return title


def _extract_city(complete_address_raw: str, address: str) -> str:
    if complete_address_raw:
        try:
            parsed = json.loads(complete_address_raw)
            if isinstance(parsed, dict):
                city = clean_text(str(parsed.get("city") or ""))
                if city:
                    return city
        except Exception:
            pass
    if address:
        parts = [clean_text(part) for part in address.split(",") if clean_text(part)]
        if len(parts) >= 2:
            # Typically "... , City, State PIN"
            candidate = parts[-2]
            if not re.search(r"\d{5,6}", candidate) and len(candidate) <= 40:
                return candidate
    return ""


def _extract_owner_name(owner_raw: str) -> str:
    if not owner_raw:
        return ""
    try:
        parsed = json.loads(owner_raw)
        if isinstance(parsed, dict):
            return clean_text(str(parsed.get("name") or ""))
    except Exception:
        pass
    return ""


def _extract_emails(raw_emails: str) -> list[str]:
    if not raw_emails:
        return []
    found: set[str] = set()
    for token in re.split(r"[,;\s]+", raw_emails):
        candidate = token.strip(".,;:()[]{}<>\"'").lower()
        if valid_email(candidate):
            found.add(candidate)
    return sorted(found)


def _select_csv_files(gmaps_path: Path) -> list[Path]:
    if gmaps_path.is_file():
        return [gmaps_path] if gmaps_path.suffix.lower() == ".csv" else []
    if not gmaps_path.is_dir():
        return []

    jobs_db = gmaps_path / "jobs.db"
    if jobs_db.is_file():
        try:
            conn = sqlite3.connect(jobs_db)
            rows = conn.execute("SELECT id, name, payload FROM jobs").fetchall()
            conn.close()
            matched: list[Path] = []
            for job_id, name, payload in rows:
                text = f"{name or ''} {payload or ''}"
                if _JOB_TOPIC_RE.search(text):
                    csv_file = gmaps_path / f"{job_id}.csv"
                    if csv_file.is_file():
                        matched.append(csv_file)
            if matched:
                return sorted(matched)
        except sqlite3.Error:
            pass

    return sorted(gmaps_path.glob("*.csv"))


def parse_gmaps_csv(
    csv_path: Path,
    *,
    known_keys: set[str] | None = None,
) -> list[Company]:
    from ..storage import normalize_name

    results: list[Company] = []
    with csv_path.open("r", encoding="utf-8", errors="ignore", newline="") as stream:
        reader = csv.DictReader(stream)
        for row in reader:
            raw_title = clean_text(row.get("title") or "")
            if not raw_title:
                continue
            company_name = _clean_gmaps_company_name(raw_title)
            if not company_name:
                continue
            key = normalize_name(company_name)
            is_known = bool(known_keys and key in known_keys)

            category = clean_text(row.get("category") or "")
            descriptions = clean_text(row.get("descriptions") or "")
            about = clean_text(row.get("about") or "")
            combined = " ".join(filter(None, [raw_title, category, descriptions, about]))

            if _NON_IMM_MACHINE_RE.search(combined) and "injection" not in combined.lower():
                log_decision(
                    stage="gmaps_parse",
                    company_name=company_name,
                    source="gmaps",
                    decision="drop",
                    reason="Non-injection-moulding machinery in Google Maps listing",
                    evidence_url=clean_text(row.get("link") or "") or str(csv_path),
                )
                continue
            raw_site = clean_text(row.get("website") or "")
            site_host = urlsplit(raw_site).hostname or ""
            website = raw_site if (raw_site and site_host and not host_is_directory(site_host)) else ""
            if not is_known:
                if _NON_OEM_CATEGORY_RE.search(category):
                    log_decision(
                        stage="gmaps_parse",
                        company_name=company_name,
                        source="gmaps",
                        decision="drop",
                        reason=f"Non-OEM Google Maps category: {category}",
                        evidence_url=clean_text(row.get("link") or "") or str(csv_path),
                    )
                    continue
                if DEALER_TRADER_RE.search(combined) and not _OWN_MFG_RE.search(combined):
                    log_decision(
                        stage="gmaps_parse",
                        company_name=company_name,
                        source="gmaps",
                        decision="drop",
                        reason="dealer/trader/distributor/importer without own manufacturing",
                        evidence_url=clean_text(row.get("link") or "") or str(csv_path),
                    )
                    continue
                kept, reason = evaluate_product_list(
                    f"{raw_title}; {category}; {descriptions}",
                    company_context=about,
                )
                if not kept:
                    has_reject_signal = bool(REJECT_RE.search(combined))
                    has_oem_category = bool(_OEM_CATEGORY_RE.search(category))
                    if not has_reject_signal and has_oem_category and (raw_site or _OWN_MFG_RE.search(combined)):
                        kept = True
                        reason = f"gmaps_oem_category_for_website_verify ({category})"
                if not kept:
                    log_decision(
                        stage="gmaps_parse",
                        company_name=company_name,
                        source="gmaps",
                        decision="drop",
                        reason=reason,
                        evidence_url=clean_text(row.get("link") or "") or str(csv_path),
                    )
                    continue
                if _NON_IMM_MACHINE_RE.search(category) and not is_machine_oem_candidate(
                    f"{raw_title} {descriptions}"
                ):
                    log_decision(
                        stage="gmaps_parse",
                        company_name=company_name,
                        source="gmaps",
                        decision="drop",
                        reason="Google Maps category is non-IMM machinery without IMM title/description",
                        evidence_url=clean_text(row.get("link") or "") or str(csv_path),
                    )
                    continue
            log_decision(
                stage="gmaps_parse",
                company_name=company_name,
                source="gmaps",
                decision="keep",
                reason="known_directory_match" if is_known else "gmaps_imm_manufacturer_match",
                evidence_url=clean_text(row.get("link") or "") or str(csv_path),
            )

            raw_phone = clean_text(row.get("phone") or "")
            phones: list[str] = []
            if raw_phone:
                normalized = normalize_indian_phone(raw_phone, allow_landline=True)
                if normalized:
                    phones.append(normalized)
            phones = sorted(set(phones), key=_phone_sort_key)

            emails = _extract_emails(row.get("emails") or "")
            city = _extract_city(row.get("complete_address") or "", row.get("address") or "")
            contact_person = _extract_owner_name(row.get("owner") or "")
            maps_link = clean_text(row.get("link") or "")

            results.append(
                Company(
                    company_name=company_name,
                    source="gmaps",
                    city=city,
                    product=raw_title if is_machine_oem_candidate(raw_title) else category,
                    contact_person=contact_person,
                    emails="; ".join(emails),
                    phones="; ".join(phones),
                    website=website,
                    source_url=str(csv_path),
                    profile_url=maps_link,
                    evidence=f"Google Maps ({category or 'listing'}): {raw_title}",
                    verification_status="directory_match_review_required",
                    source_tier=GEO_CLUSTER,
                )
            )
    return results


def discover_gmaps(
    gmaps_path: str | Path,
    *,
    known_keys: set[str] | None = None,
) -> list[Company]:
    path = Path(gmaps_path)
    companies: list[Company] = []
    for csv_file in _select_csv_files(path):
        companies.extend(parse_gmaps_csv(csv_file, known_keys=known_keys))
    return companies
