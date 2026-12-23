from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, unquote, urlsplit

from bs4 import BeautifulSoup

from ..scrapers.common import valid_email

EMAIL_RE = re.compile(r"[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)
INDIAN_PHONE_RE = re.compile(
    r"(?<!\d)(?:(?:\+?91|0091)[\s().-]*)?(?:0[\s().-]*)?[6-9](?:[\s().-]*\d){9}(?!\d)"
)
INDIAN_LANDLINE_RE = re.compile(
    r"(?<!\d)(?:(?:\+?91|0091)[\s().-]*|0)[1-9]\d{1,3}[\s./()-]+\d{6,8}(?!\d)"
)
WHATSAPP_HOSTS = {"wa.me", "api.whatsapp.com", "chat.whatsapp.com", "web.whatsapp.com"}


def normalize_indian_phone(raw: str, *, allow_landline: bool = False) -> str:
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("0091"):
        digits = digits[4:]
    elif digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    if len(digits) == 10:
        if digits[0] in "6789":
            return f"+91{digits}"
        if allow_landline and digits[0] in "12345":
            return f"+91{digits}"
    return ""


def _extract_jsonld_contacts(soup: BeautifulSoup) -> tuple[list[str], list[str]]:
    raw_texts: list[str] = []
    for script in soup.select('script[type="application/ld+json"]'):
        content = script.string or script.get_text()
        if not content:
            continue
        try:
            data = json.loads(content)
        except Exception:
            continue
        stack: list[object] = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                for key in ("telephone", "phone", "email", "faxNumber"):
                    val = item.get(key)
                    if isinstance(val, str):
                        raw_texts.append(val)
                    elif isinstance(val, list):
                        raw_texts.extend(str(v) for v in val)
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
    return raw_texts, []


def _phone_sort_key(phone: str) -> tuple[int, str]:
    # Prioritize Indian mobile numbers (+91[6-9]...) ahead of landlines.
    is_mobile = len(phone) == 13 and phone.startswith("+91") and phone[3] in "6789"
    return (0 if is_mobile else 1, phone)


def extract_contact_data(soup: BeautifulSoup, text: str) -> dict[str, list[str]]:
    emails: set[str] = set()
    phones: set[str] = set()
    whatsapp: set[str] = set()

    jsonld_values, _ = _extract_jsonld_contacts(soup)
    combined_text = " ".join([text, *jsonld_values]) if jsonld_values else text

    for address in EMAIL_RE.findall(combined_text):
        candidate = address.strip(".,;:()[]{}<>").lower()
        if valid_email(candidate):
            emails.add(candidate)
    for link in soup.select('a[href^="mailto:"]'):
        raw = unquote(link.get("href", "").split(":", 1)[-1].split("?", 1)[0])
        for address in re.split(r"[,;]", raw):
            candidate = address.strip().lower()
            if valid_email(candidate):
                emails.add(candidate)

    for raw in INDIAN_PHONE_RE.findall(combined_text):
        normalized = normalize_indian_phone(raw)
        if normalized:
            phones.add(normalized)

    for raw in INDIAN_LANDLINE_RE.findall(combined_text):
        normalized = normalize_indian_phone(raw, allow_landline=True)
        if normalized:
            phones.add(normalized)

    for link in soup.select("a[href]"):
        href = link.get("href", "")
        parts = urlsplit(href)
        host = (parts.hostname or "").lower()
        if href.lower().startswith("tel:"):
            number = normalize_indian_phone(unquote(href.split(":", 1)[1]), allow_landline=True)
            if number:
                phones.add(number)
        if host in WHATSAPP_HOSTS:
            values = parse_qs(parts.query)
            raw_numbers = values.get("phone", [])
            if host == "wa.me" and parts.path.strip("/"):
                raw_numbers.append(parts.path.strip("/").split("/")[0])
            for raw in raw_numbers:
                number = normalize_indian_phone(raw)
                if number:
                    whatsapp.add(number)
                    phones.add(number)

    return {
        "emails": sorted(emails),
        "phones": sorted(phones, key=_phone_sort_key),
        "whatsapp": sorted(whatsapp),
    }

