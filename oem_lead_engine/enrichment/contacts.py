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
_REPEATED_DIGIT_RE = re.compile(r"^\+91(\d)\1{9}$")
# IndiaMART PNS virtual call-forwarding prefixes and non-mobile 68xx/69xx ranges.
_VIRTUAL_PNS_PREFIXES = ("+917949", "+917942", "+917943", "+918047", "+918048", "+918043", "+918045", "+918046")
_VALID_MOBILE_START_RE = re.compile(r"^\+91(?:[789]\d{9}|6[0-5]\d{8})$")


def is_virtual_pns(phone: str) -> bool:
    return any(phone.startswith(prefix) for prefix in _VIRTUAL_PNS_PREFIXES)


def is_direct_indian_mobile(phone: str) -> bool:
    if not _VALID_MOBILE_START_RE.match(phone):
        return False
    return not is_virtual_pns(phone)

_ROLE_TITLES = (
    r"Managing\s+Director|Joint\s+Managing\s+Director|Executive\s+Director|"
    r"Founder|Co-Founder|Proprietor|Owner|Chairman|Partner|CEO|MD|"
    r"Director|Plant\s+Head|Sales\s+Head|Sales\s+Manager|Contact\s+Person"
)
_PERSON_NAME = r"(?:(?:Mr|Mrs|Ms|Shri|Smt|Dr)\.?\s+)?([A-Z][a-zA-Z.]{1,18}(?:\s+[A-Z][a-zA-Z.]{1,18}){1,2})"
_ROLE_BEFORE_NAME_RE = re.compile(
    rf"\b({_ROLE_TITLES})\b\s*[:\-–—]?\s*{_PERSON_NAME}",
    re.MULTILINE,
)
_NAME_BEFORE_ROLE_RE = re.compile(
    rf"{_PERSON_NAME}\s*(?:,|[-–—(])\s*({_ROLE_TITLES})\b",
    re.MULTILINE,
)
_PERSON_STOPWORDS = {
    "injection", "moulding", "molding", "machine", "machines", "machinery",
    "private", "limited", "industries", "industry", "engineering", "plastics",
    "plastic", "about", "contact", "home", "products", "services", "company",
    "india", "enterprise", "enterprises", "solutions", "technologies", "read",
    "more", "click", "here", "enquiry", "inquiry", "email", "phone", "call",
}


def _valid_person_name(raw: str) -> str:
    cleaned = " ".join(raw.split()).strip(".,;:-()[]")
    words = [w.strip(".") for w in cleaned.split() if w.strip(".")]
    if not (2 <= len(words) <= 4):
        return ""
    if any(w.lower() in _PERSON_STOPWORDS for w in words):
        return ""
    if any(any(ch.isdigit() for ch in w) for w in words):
        return ""
    return cleaned


def normalize_indian_phone(raw: str, *, allow_landline: bool = False) -> str:
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("0091"):
        digits = digits[4:]
    elif digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    if len(digits) == 10:
        candidate = f"+91{digits}"
        if _REPEATED_DIGIT_RE.match(candidate):
            return ""
        if digits[0] in "6789":
            return candidate
        if allow_landline and digits[0] in "12345":
            return candidate
    return ""


def _extract_jsonld_contacts(soup: BeautifulSoup) -> tuple[list[str], list[str]]:
    raw_texts: list[str] = []
    persons: list[str] = []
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
                for pkey in ("founder", "director", "employee", "contactPoint"):
                    pval = item.get(pkey)
                    p_items = pval if isinstance(pval, list) else [pval]
                    for pi in p_items:
                        if isinstance(pi, dict) and isinstance(pi.get("name"), str):
                            valid = _valid_person_name(pi["name"])
                            if valid:
                                role = pi.get("jobTitle") or pkey.title()
                                persons.append(f"{valid} ({role})")
                        elif isinstance(pi, str):
                            valid = _valid_person_name(pi)
                            if valid:
                                persons.append(f"{valid} ({pkey.title()})")
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
    return raw_texts, persons


def _extract_target_persons(text: str) -> list[str]:
    found: dict[str, str] = {}
    for match in _ROLE_BEFORE_NAME_RE.finditer(text):
        role, name = match.group(1), _valid_person_name(match.group(2))
        if name and name.casefold() not in found:
            found[name.casefold()] = f"{name} ({' '.join(role.split())})"
    for match in _NAME_BEFORE_ROLE_RE.finditer(text):
        name, role = _valid_person_name(match.group(1)), match.group(2)
        if name and name.casefold() not in found:
            found[name.casefold()] = f"{name} ({' '.join(role.split())})"
    return list(found.values())


def _phone_sort_key(phone: str, verified: set[str] | None = None) -> tuple[int, int, int, str]:
    # Prioritize verified numbers, then direct mobiles (non-PNS), then virtual PNS, then landlines.
    is_verified = 0 if (verified and phone in verified) else 1
    is_direct_mob = 0 if is_direct_indian_mobile(phone) else 1
    is_mobile = 0 if (len(phone) == 13 and phone.startswith("+91") and phone[3] in "6789") else 1
    return (is_verified, is_direct_mob, is_mobile, phone)


def extract_contact_data(soup: BeautifulSoup, text: str) -> dict[str, list[str]]:
    emails: set[str] = set()
    phones: set[str] = set()
    verified_phones: set[str] = set()
    whatsapp: set[str] = set()

    jsonld_values, jsonld_persons = _extract_jsonld_contacts(soup)
    for raw in jsonld_values:
        num = normalize_indian_phone(raw, allow_landline=True)
        if num:
            phones.add(num)
            verified_phones.add(num)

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
                verified_phones.add(number)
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
                    verified_phones.add(number)

    persons = list(dict.fromkeys([*jsonld_persons, *_extract_target_persons(text)]))

    return {
        "emails": sorted(emails),
        "phones": sorted(phones, key=lambda p: _phone_sort_key(p, verified_phones)),
        "verified_phones": sorted(verified_phones, key=lambda p: _phone_sort_key(p, verified_phones)),
        "whatsapp": sorted(whatsapp),
        "contact_persons": persons,
    }

