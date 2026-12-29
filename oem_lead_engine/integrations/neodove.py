from __future__ import annotations

from typing import Any

import httpx

from ..enrichment.contacts import is_direct_indian_mobile, is_virtual_pns
from ..scrapers.common import is_machine_oem_candidate, valid_email
from ..scrapers.gmaps import _NON_IMM_MACHINE_RE

_GIANT_MNC_TOKENS = (
    "milacron", "shibaura", "toshiba", "windsor", "ferromatik",
    "haitian", "engel", "arburg", "sumitomo", "kraussmaffei",
    "husky", "nissei", "negri bossi", "electronica",
)


def build_neodove_payloads(
    leads: list[dict[str, str]],
    *,
    max_phones_per_company: int = 2,
) -> list[dict[str, str]]:
    """Build deduplicated NeoDove Custom Integration JSON payloads (name, mobile, email + metadata)."""
    seen_phones: set[str] = set()
    seen_emails: set[str] = set()
    ranked: list[tuple[int, int, dict[str, str]]] = []

    for rec in leads:
        if rec.get("qualification_status") == "rejected" or rec.get("workflow_status") == "done":
            continue
        name = (rec.get("company_name") or "").strip()
        if not name:
            continue
        imm_text = f"{name} {rec.get('product', '')} {rec.get('evidence', '')}"
        if _NON_IMM_MACHINE_RE.search(imm_text) and "injection" not in imm_text.lower():
            continue
        if not is_machine_oem_candidate(imm_text):
            continue

        raw_emails = [
            e.strip().lower()
            for e in (rec.get("emails") or "").split(";")
            if e.strip() and valid_email(e.strip().lower())
        ]
        if raw_emails and any(e in seen_emails for e in raw_emails):
            continue

        raw_nums = [
            p.strip()
            for p in f"{rec.get('whatsapp', '')};{rec.get('phones', '')}".split(";")
            if p.strip()
        ]
        unique_nums: list[str] = []
        for n in raw_nums:
            if n not in unique_nums and n not in seen_phones:
                unique_nums.append(n)

        direct_mobiles = [n for n in unique_nums if is_direct_indian_mobile(n)]
        other_valid = [
            n for n in unique_nums
            if not is_direct_indian_mobile(n)
            and not (len(n) == 13 and n.startswith("+916") and n[4] in "6789")
        ]
        chosen = direct_mobiles[:max_phones_per_company]
        if not chosen and other_valid:
            chosen = other_valid[:1]
        if not chosen:
            continue

        seen_emails.update(raw_emails)
        email_str = raw_emails[0] if raw_emails else ""
        is_mnc = 1 if any(tok in name.casefold() for tok in _GIANT_MNC_TOKENS) else 0

        for num in chosen:
            seen_phones.add(num)
            is_direct = 0 if is_direct_indian_mobile(num) else (1 if is_virtual_pns(num) else 2)
            ten_digit = num[-10:] if len(num) >= 10 and num[-10:].isdigit() else num
            mobile_val: int | str = int(ten_digit) if ten_digit.isdigit() else num
            ranked.append(
                (
                    is_direct,
                    is_mnc,
                    {
                        "Name": name,
                        "Mobile": mobile_val,
                        "Email": email_str,
                        "detail": (rec.get("city") or "").strip(),
                        "detail2": (rec.get("product") or "").strip(),
                        "contact_person": (rec.get("contact_person") or "").strip(),
                        "website": (rec.get("website") or "").strip(),
                        "source": (rec.get("source") or "").strip(),
                    },
                )
            )

    ranked.sort(key=lambda item: (item[0], item[1], str(item[2]["Name"]).casefold()))
    return [item[2] for item in ranked]


def push_to_neodove(
    endpoint_url: str,
    payloads: list[dict[str, str]],
    *,
    limit: int = 0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """POST leads as raw JSON to a NeoDove Custom Integration endpoint URL."""
    url = endpoint_url.strip()
    if not url:
        raise ValueError("NEODOVE_ENDPOINT_URL is empty.")

    batch = payloads[:limit] if limit > 0 else payloads
    pushed = 0
    failed = 0
    errors: list[str] = []

    owns_client = client is None
    http = client or httpx.Client(timeout=15.0)
    try:
        for item in batch:
            try:
                resp = http.post(url, json=item)
                if 200 <= resp.status_code < 300:
                    pushed += 1
                else:
                    failed += 1
                    if len(errors) < 5:
                        errors.append(f"{item.get('Name', '')}: HTTP {resp.status_code}")
            except httpx.HTTPError as err:
                failed += 1
                if len(errors) < 5:
                    errors.append(f"{item.get('Name', '')}: {type(err).__name__}")
    finally:
        if owns_client:
            http.close()

    return {"pushed": pushed, "failed": failed, "total_queued": len(payloads), "errors": errors}
