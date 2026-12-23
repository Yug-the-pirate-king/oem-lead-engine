from __future__ import annotations

import re

INJECTION_MOULDING_FOCUS = "injection_moulding"

# Injection-moulding machinery is the primary commercial focus, but the
# supplied catalogue does not explicitly list it as an application. Keep the
# pattern explicit so discovery/evidence does not drift into generic moulding.
INJECTION_MOULDING_APPLICATION_RE = re.compile(
    r"\b(?:plastic\s+)?injection[\s-]*(?:moulding|molding)\s+"
    r"(?:machines?|machinery|press(?:es)?)\b|"
    r"\bvertical\s+injection\s+(?:moulding|molding)\b",
    re.I,
)

# Moving/lubricated components characteristically found on injection-moulding
# machines. These are used for (a) local fallback lubrication claims and
# (b) injection-moulding focus evidence, not as standalone qualification.
INJECTION_COMPONENT_RE = re.compile(
    r"\b(?:toggle(?:\s+(?:mechanism|linkage|pins?|bush(?:es)?|levers?))?|"
    r"tie[\s-]?(?:bars?|rods?)|"
    r"clamp(?:ing)?\s+(?:unit|mechanism|system|cylinder)|"
    r"mou?ld(?:ing)?\s+(?:clamp(?:ing)?(?:\s+(?:unit|mechanism|cylinder))?|"
    r"opening|closing|area|assembly|platen)|"
    r"platens?|"
    r"injection\s+(?:unit|screw|cylinder|carriage|nozzle)|"
    r"(?:screw|barrel)\s+(?:drive|bearing|support)|"
    r"guideways?|guide\s*(?:rails?|ways?)|linear\s+guides?|"
    r"bearings?|bush(?:es|ings)?|slides?|sliding\s+parts?|moving\s+parts?|"
    r"ejector\s+(?:pins?|mechanism|system)|mou?ld\s+height)\b",
    re.I,
)


def has_injection_application(text: str) -> bool:
    """Return whether text explicitly names an injection-moulding machine."""
    return bool(INJECTION_MOULDING_APPLICATION_RE.search(text or ""))


def matched_injection_components(text: str) -> list[str]:
    """Return distinctive injection-machine component terms found in text."""
    seen: set[str] = set()
    components: list[str] = []
    for match in INJECTION_COMPONENT_RE.finditer(text or ""):
        normalized = " ".join(match.group(0).casefold().split())
        if normalized and normalized not in seen:
            seen.add(normalized)
            components.append(normalized)
    return sorted(components)
