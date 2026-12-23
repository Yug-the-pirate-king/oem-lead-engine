from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlsplit


def normalize_text(value: str) -> str:
    return " ".join((value or "").split())


def host_from_url(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"https://{raw}"
    try:
        host = (urlsplit(raw).hostname or "").lower()
    except ValueError:
        return ""
    return host.removeprefix("www.")


def excerpt_around(
    text: str,
    start: int,
    end: int,
    *,
    radius: int = 150,
    max_length: int = 360,
) -> str:
    """Return an exact contiguous excerpt of normalized text around a match."""
    text = normalize_text(text)
    start = max(0, min(start, len(text)))
    end = max(start, min(end, len(text)))

    left = max(0, start - radius)
    right = min(len(text), end + radius)

    # Prefer clean sentence/clause boundaries without dropping the match.
    for separator in (". ", "; ", ": "):
        found = text.rfind(separator, left, start)
        if found != -1:
            left = found + len(separator)
            break
    while left < start and left > 0 and text[left - 1] != " ":
        left += 1

    for separator in (". ", "; "):
        found = text.find(separator, end, right)
        if found != -1:
            right = found + 1
            break
    else:
        if right < len(text):
            while right > end and text[right - 1] != " ":
                right -= 1

    quote = text[left:right].strip()
    if len(quote) > max_length:
        span_length = end - start
        if span_length >= max_length:
            quote = text[start : start + max_length].strip()
        else:
            padding = max_length - span_length
            window_left = max(0, start - padding // 2)
            window_right = min(len(text), window_left + max_length)
            window_left = max(0, window_right - max_length)
            quote = text[window_left:window_right].strip()

    if not quote or quote not in text:
        quote = text[start:end].strip()
    return quote


@dataclass
class EvidenceClaim:
    """A single structured claim tied to an exact quote on a source URL."""

    claim_type: str
    value: str
    source_url: str
    exact_quote: str
    status: str = "extracted"
    agent: str = ""
    verification_note: str = ""
    segment: str = ""
    span_start: int = 0
    span_end: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "EvidenceClaim":
        def _int(value: Any) -> int:
            try:
                return int(value)
            except (TypeError, ValueError):
                return 0

        return cls(
            claim_type=str(raw.get("claim_type") or ""),
            value=str(raw.get("value") or ""),
            source_url=str(raw.get("source_url") or ""),
            exact_quote=str(raw.get("exact_quote") or ""),
            status=str(raw.get("status") or "extracted"),
            agent=str(raw.get("agent") or ""),
            verification_note=str(raw.get("verification_note") or ""),
            segment=str(raw.get("segment") or ""),
            span_start=_int(raw.get("span_start", 0)),
            span_end=_int(raw.get("span_end", 0)),
        )


def claims_to_json(claims: list[EvidenceClaim]) -> str:
    return json.dumps([item.to_dict() for item in claims], ensure_ascii=False)


def claims_from_json(raw: str) -> list[EvidenceClaim]:
    if not raw or not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    claims: list[EvidenceClaim] = []
    for item in parsed:
        if isinstance(item, dict):
            claims.append(EvidenceClaim.from_dict(item))
    return claims


def evidence_fingerprint(
    claims: list[EvidenceClaim],
    *,
    qualification_status: str,
) -> str:
    """Stable fingerprint of verified evidence used to bind human approval."""
    verified = sorted(
        (
            claim.claim_type,
            claim.segment,
            claim.value,
            claim.source_url,
            claim.exact_quote,
        )
        for claim in claims
        if claim.status == "verified"
    )
    if not verified:
        return ""
    payload = json.dumps(
        {"qualification_status": qualification_status, "claims": verified},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]
