from __future__ import annotations

import json
import re

from .text_processing import repair_text

# Technical machine parameters are discovery/review signals only. They never
# replace verified OEM, application, or lubrication evidence.
TECHNICAL_SPEC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "clamping_force",
        re.compile(
            r"\b(?:clamping|clamp|locking)\s+force\b[^.;\n]{0,35}?"
            r"\b\d{1,4}(?:[.,]\d+)?\s*(?:ton(?:ne)?s?|kn)\b"
            r"|\b\d{1,4}(?:[.,]\d+)?\s*(?:ton(?:ne)?s?|kn)\b[^.;\n]{0,25}?"
            r"\b(?:clamping|clamp|locking)\s+force\b",
            re.I,
        ),
    ),
    (
        "tie_bar_spacing",
        re.compile(
            r"\btie[\s-]*bars?\b[^.;\n]{0,55}?"
            r"\b\d{2,4}(?:[.,]\d+)?\s*(?:mm|millimet(?:er|re)s?)?\s*(?:x|×)\s*"
            r"\d{2,4}(?:[.,]\d+)?\s*(?:mm|millimet(?:er|re)s?|inch(?:es)?)\b"
            r"|\btie[\s-]*bars?\s+(?:spacing|distance|clearance)\b[^.;\n]{0,30}?"
            r"\b\d{2,4}(?:[.,]\d+)?\s*(?:mm|millimet(?:er|re)s?|inch(?:es)?)\b",
            re.I,
        ),
    ),
    (
        "screw_diameter",
        re.compile(
            r"\bscrew\s+diameter\b[^.;\n]{0,25}?\b\d{1,3}(?:[.,]\d+)?\s*mm\b"
            r"|\b\d{1,3}(?:[.,]\d+)?\s*mm\s+screw\s+diameter\b",
            re.I,
        ),
    ),
    (
        "shot_weight",
        re.compile(
            r"\bshot\s+(?:weight|size|capacity)\b[^.;\n]{0,25}?"
            r"\b\d{1,5}(?:[.,]\d+)?\s*(?:g|gm|grams?|kg)\b"
            r"|\b\d{1,5}(?:[.,]\d+)?\s*(?:g|gm|grams?|kg)\s+shot\s+(?:weight|size|capacity)\b",
            re.I,
        ),
    ),
    (
        "tonnage",
        re.compile(
            r"\btonnage\b[^.;\n]{0,20}?\b\d{1,4}(?:[.,]\d+)?\s*(?:t|ton(?:ne)?s?)\b"
            r"|\b\d{1,4}(?:[.,]\d+)?\s*(?:t|ton(?:ne)?s?)\b[^.;\n]{0,20}?\btonnage\b"
            r"|\b\d{1,4}(?:[.,]\d+)?\s*ton(?:ne)?s?\s+(?:injection\s+)?"
            r"(?:mou?lding|molding)(?:\s+machines?|er)?\b",
            re.I,
        ),
    ),
    (
        "injection_pressure",
        re.compile(
            r"\binjection\s+pressure\b[^.;\n]{0,25}?"
            r"\b\d{2,4}(?:[.,]\d+)?\s*(?:bar|mpa|psi|kg\s*/\s*cm)\b",
            re.I,
        ),
    ),
    (
        "machine_type",
        re.compile(
            r"\b(?:toggle[\s-]*type|toggle[\s-]*clamping|servo[\s-]*hydraulic|"
            r"hydraulic\s+servo|all[\s-]*electric|electric\s+injection)\b",
            re.I,
        ),
    ),
)


def extract_technical_specs(text: str) -> dict[str, list[str]]:
    """Return matched technical machine-parameter snippets grouped by type."""
    normalized = repair_text(text)
    if not normalized:
        return {}
    specs: dict[str, list[str]] = {}
    for key, pattern in TECHNICAL_SPEC_PATTERNS:
        values: list[str] = []
        seen: set[str] = set()
        for match in pattern.finditer(normalized):
            snippet = repair_text(match.group(0))
            folded = snippet.casefold()
            if snippet and folded not in seen:
                values.append(snippet)
                seen.add(folded)
            if len(values) >= 3:
                break
        if values:
            specs[key] = values
    return specs


def extract_technical_specs_from_pages(
    website_pages: list[tuple[str, str]],
) -> dict[str, list[str]]:
    combined: dict[str, list[str]] = {}
    for _, text in website_pages:
        page_specs = extract_technical_specs(text)
        for key, values in page_specs.items():
            existing = combined.setdefault(key, [])
            seen = {item.casefold() for item in existing}
            for value in values:
                if value.casefold() not in seen and len(existing) < 4:
                    existing.append(value)
                    seen.add(value.casefold())
    return combined


def technical_specs_json(website_pages: list[tuple[str, str]]) -> str:
    return json.dumps(
        extract_technical_specs_from_pages(website_pages),
        ensure_ascii=False,
        sort_keys=True,
    )
