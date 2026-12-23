from __future__ import annotations

import itertools
import re
from collections.abc import Iterable, Iterator
from typing import TypeVar

from ..catalogue import (
    CATALOGUE_APPLICATIONS,
    LUBRICATED_COMPONENT_RE,
    LUBRICATION_RE,
    MANUFACTURER_RE,
    REJECT_RE,
    RESELLER_RE,
    _company_tokens,
)
from ..injection_moulding import (
    INJECTION_COMPONENT_RE,
    has_injection_application,
)
from ..models import Company
from .claims import EvidenceClaim, excerpt_around, normalize_text

T = TypeVar("T")

# Independent adversarial patterns. Keep these narrow and explicit so normal
# OEM marketing language is not swept up as a rejection signal.
NEGATED_OEM_RE = re.compile(
    r"\b(?:we\s+are\s+not|we\s+aren['’]?t|not|never|no\s+longer)\s+"
    r"(?:a\s+|an\s+|the\s+)?(?:manufacturer|maker|producer)s?\b|"
    r"\b(?:we\s+)?(?:do\s+not|don['’]?t|does\s+not|doesn['’]?t|never)\s+manufactur(?:e|es?)\b",
    re.I,
)
TRADER_RE = re.compile(
    r"\b(?:we\s+are|is|are)\s+(?:a\s+|an\s+)?"
    r"(?:trading\s+company|trading\s+firm|trader|stockist)\b",
    re.I,
)
BARE_LUBRICATION_RE = re.compile(r"\b(?:lubrication|lubricating|lubricated|grease|greasing)\b", re.I)


def _limited(iterable: Iterable[T], limit: int) -> Iterator[T]:
    return itertools.islice(iterable, limit)


def _claim(
    claim_type: str,
    value: str,
    url: str,
    text: str,
    match: re.Match[str],
    *,
    agent: str,
    segment: str = "",
) -> EvidenceClaim:
    return EvidenceClaim(
        claim_type=claim_type,
        value=normalize_text(value),
        source_url=url,
        exact_quote=excerpt_around(text, match.start(), match.end()),
        status="extracted",
        agent=agent,
        segment=segment,
        span_start=match.start(),
        span_end=match.end(),
    )


def extract_claims(
    company: Company,
    website_pages: list[tuple[str, str]],
) -> list[EvidenceClaim]:
    """Extract structured, quote-backed claims from first-party pages."""
    pages = [
        (url, normalize_text(text))
        for url, text in website_pages
        if url and text and text.strip()
    ]
    claims: list[EvidenceClaim] = []
    tokens = sorted(_company_tokens(company.company_name))
    full_name = normalize_text(company.company_name)

    for url, text in pages:
        full_match = re.search(re.escape(full_name), text, re.I) if full_name else None
        token_matches: list[re.Match[str]] = []
        for token in tokens:
            found = re.search(rf"\b{re.escape(token)}\b", text, re.I)
            if found:
                token_matches.append(found)

        if full_match is not None:
            claims.append(
                _claim("identity", full_name, url, text, full_match, agent="identity_extractor")
            )
        elif token_matches:
            first = min(token_matches, key=lambda item: item.start())
            matched = ", ".join(sorted({item.group(0).lower() for item in token_matches}))
            claims.append(
                _claim(
                    "identity",
                    f"matched company tokens: {matched}",
                    url,
                    text,
                    first,
                    agent="identity_extractor",
                )
            )

        for match in _limited(MANUFACTURER_RE.finditer(text), 5):
            claims.append(
                _claim("oem", match.group(0), url, text, match, agent="oem_extractor")
            )

        for label, segment, pattern in CATALOGUE_APPLICATIONS:
            for match in _limited(pattern.finditer(text), 3):
                claims.append(
                    _claim(
                        "catalogue_application",
                        label,
                        url,
                        text,
                        match,
                        agent="catalogue_extractor",
                        segment=segment,
                    )
                )

        explicit_lube_spans: list[tuple[int, int]] = []
        for match in _limited(LUBRICATION_RE.finditer(text), 5):
            explicit_lube_spans.append((match.start(), match.end()))
            claims.append(
                _claim(
                    "lubrication_evidence",
                    match.group(0),
                    url,
                    text,
                    match,
                    agent="lubrication_extractor",
                    segment="explicit",
                )
            )

        component_spans = [
            (match.start(), match.end()) for match in LUBRICATED_COMPONENT_RE.finditer(text)
        ]
        if has_injection_application(text):
            # Injection machines use specific lubricated parts (toggle, tie
            # bars, clamping/injection units, etc.). Allow local bare-lube
            # fallback claims only when such a component is actually nearby.
            component_spans.extend(
                (match.start(), match.end()) for match in INJECTION_COMPONENT_RE.finditer(text)
            )
        if component_spans:
            for match in _limited(BARE_LUBRICATION_RE.finditer(text), 8):
                if any(start <= match.start() < end for start, end in explicit_lube_spans):
                    continue
                if any(
                    abs(match.start() - start) <= 350 or abs(match.start() - end) <= 350
                    for start, end in component_spans
                ):
                    claims.append(
                        _claim(
                            "lubrication_evidence",
                            match.group(0),
                            url,
                            text,
                            match,
                            agent="lubrication_component_fallback",
                            segment="component_adjacent",
                        )
                    )

        for match in _limited(REJECT_RE.finditer(text), 5):
            claims.append(
                _claim(
                    "rejection_signal",
                    match.group(0),
                    url,
                    text,
                    match,
                    agent="rejection_extractor",
                    segment="disqualifying",
                )
            )
        for match in _limited(RESELLER_RE.finditer(text), 5):
            claims.append(
                _claim(
                    "rejection_signal",
                    match.group(0),
                    url,
                    text,
                    match,
                    agent="rejection_extractor",
                    segment="reseller",
                )
            )
        for pattern, segment in ((NEGATED_OEM_RE, "disqualifying"), (TRADER_RE, "non_oem")):
            for match in _limited(pattern.finditer(text), 5):
                claims.append(
                    _claim(
                        "rejection_signal",
                        match.group(0),
                        url,
                        text,
                        match,
                        agent="adversarial_extractor",
                        segment=segment,
                    )
                )

    return claims
