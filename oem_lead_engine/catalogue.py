from __future__ import annotations

import re
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from .injection_moulding import (
    INJECTION_COMPONENT_RE,
    INJECTION_MOULDING_APPLICATION_RE,
)
from .models import Company
from .scrapers.common import host_is_directory
from .source_tiers import best_tier, tier_for_source
from .technical_specs import extract_technical_specs_from_pages, technical_specs_json

if TYPE_CHECKING:
    from .agents.claims import EvidenceClaim

PROXIMITY_CHARS = 1400

# Applications transcribed from the supplied JainTech/JTHL catalogue. Keep
# these specific: generic words such as "packaging" or "machine" are not enough.
CATALOGUE_APPLICATIONS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "Machine tools",
        "catalogue",
        re.compile(
            r"\b(?:machine tools?|cnc (?:lathes?|turning centers?|milling machines?|"
            r"machining centers?)|machining centers?|industrial lathes?|"
            r"milling machines?|grinding machines?)\b",
            re.I,
        ),
    ),
    (
        "Packaging equipment",
        "catalogue",
        re.compile(
            r"\b(?:packaging|packing)\s+(?:equipment|machines?|lines?)\b|"
            r"\b(?:form[- ]fill[- ]seal|pouch[- ]pack(?:ing)?\s+machines?)\b",
            re.I,
        ),
    ),
    (
        "Rubber mixing machines",
        "catalogue",
        re.compile(r"\brubber\s+(?:mix(?:ing|er)\s+machines?|kneaders?|mills?)\b", re.I),
    ),
    (
        "Food processing machines",
        "catalogue",
        re.compile(r"\bfood[- ]processing\s+(?:machines?|equipment|machinery)\b", re.I),
    ),
    (
        "Woodworking machines",
        "catalogue",
        re.compile(r"\bwood[- ]working\s+(?:machines?|equipment|machinery)\b", re.I),
    ),
    (
        "Paper and pulp processing machines",
        "catalogue",
        re.compile(r"\bpaper\s*(?:and|&)\s*pulp\s+(?:processing\s+)?(?:machines?|equipment|machinery)\b", re.I),
    ),
    (
        "Presses and hammers",
        "catalogue",
        re.compile(
            r"\b(?:hydraulic|mechanical|power|forging)\s+press(?:es)?\b|"
            r"\bpress\s+brakes?\b|\bforging\s+hammers?\b",
            re.I,
        ),
    ),
    (
        "Calendaring machines",
        "catalogue",
        re.compile(r"\b(?:calendering|calendaring)\s+(?:machines?|equipment|lines?)\b", re.I),
    ),
    (
        "Guar gum processing machines",
        "catalogue",
        re.compile(r"\bguar\s+gum\s+processing\s+(?:machines?|equipment|machinery)\b", re.I),
    ),
    (
        "Pharmaceutical machines",
        "catalogue",
        re.compile(r"\bpharmaceutical\s+(?:machines?|equipment|machinery)\b", re.I),
    ),
    (
        "Pouch packaging machines",
        "catalogue",
        re.compile(r"\bpouch[- ](?:packaging|packing)\s+machines?\b", re.I),
    ),
    (
        "Knitting machines",
        "catalogue",
        re.compile(r"\bknitting\s+(?:machines?|machinery)\b", re.I),
    ),
    (
        "Steel rolling mills",
        "catalogue",
        re.compile(r"\bsteel\s+rolling\s+mills?\b", re.I),
    ),
    (
        "Printing machines",
        "catalogue",
        re.compile(r"\bprinting\s+(?:machines?|presses?)\b", re.I),
    ),
    (
        "Die-casting machines",
        "catalogue",
        re.compile(r"\bdie[- ]casting\s+(?:machines?|equipment)\b", re.I),
    ),
    (
        "Sheet-metal-working machines",
        "catalogue",
        re.compile(r"\bsheet[- ]metal\s+(?:working\s+)?(?:machines?|equipment|machinery)\b", re.I),
    ),
    (
        "Textile machines",
        "catalogue",
        re.compile(r"\btextile\s+(?:machines?|machinery|equipment)\b", re.I),
    ),
    (
        "Shearing machines and press brakes",
        "catalogue",
        re.compile(r"\bshearing\s+(?:machines?|equipment)\b|\bpress\s+brakes?\b", re.I),
    ),
    (
        "Galvanizing plants",
        "catalogue",
        re.compile(r"\bgalvanizing\s+(?:plants?|lines?|equipment)\b", re.I),
    ),
    (
        "Kneader/mixing machines",
        "catalogue",
        re.compile(r"\b(?:industrial\s+)?kneaders?\b|\bkneading\s+(?:machines?|equipment)\b", re.I),
    ),
    (
        "Rod mills",
        "catalogue",
        re.compile(r"\brod\s+mills?\b", re.I),
    ),
    (
        "Sugar mills",
        "catalogue",
        re.compile(r"\bsugar\s+mills?\b", re.I),
    ),
    (
        "Stone-processing machines",
        "catalogue",
        re.compile(r"\bstone\s+(?:processing|cutting|polishing)\s+(?:machines?|equipment)\b", re.I),
    ),
    (
        "Injection-moulding machinery (adjacent segment)",
        "adjacent",
        INJECTION_MOULDING_APPLICATION_RE,
    ),
)

MANUFACTURER_RE = re.compile(
    r"\b(?:manufacturer\s+of|manufacturers\s+of|manufacturing\s+of|"
    r"we\s+(?:design\s+and\s+)?manufacture|we\s+are\s+(?:a\s+)?manufacturer|"
    r"manufactured\s+by|design(?:ed|ing)?\s+and\s+manufactur(?:e|ing)|"
    r"manufacturer\s+and\s+exporter\s+of)\b",
    re.I,
)
LUBRICATION_RE = re.compile(
    r"\b(?:central(?:i[sz]ed)?\s+(?:(?:oil|grease)\s+)?lubrication|"
    r"automatic\s+(?:(?:oil|grease)\s+)?lubrication|auto[\s-]?lubrication|"
    r"(?:one[\s-]?shot|progressive)\s+lubrication|"
    r"lubrication\s+(?:systems?|pumps?|points?|lines?|circuits?|units?|devices?)|"
    r"grease\s+(?:lubrication|pumps?|points?|lines?|systems?|units?|circuits?)|"
    r"greasing\s+(?:systems?|points?|units?)|"
    r"(?:oil|grease)\s+lubrication\s+(?:systems?|pumps?|units?|circuits?)|"
    r"lubricating\s+(?:oil|grease)\s+(?:systems?|pumps?))\b",
    re.I,
)
LUBRICATED_COMPONENT_RE = re.compile(
    r"\b(?:bearings?|guideways?|guide rails?|tie bars?|platens?|slides?|"
    r"sliding parts?|moving parts?|linear guides?)\b",
    re.I,
)
REJECT_RE = re.compile(
    r"\b(?:3d[\s-]*printing\s+(?:service|services|shop|company)|"
    r"3d\s+printer\s+(?:manufacturer|dealer|supplier)|"
    r"custom\s+(?:plastic\s+)?(?:injection\s+)?moulding\s+services?|"
    r"molding\s+services?|moulding\s+job[- ]work|molding\s+job[- ]work|"
    r"contract\s+(?:plastic\s+)?moulding|"
    r"(?:used|second[- ]hand|refurbished)\s+injection\s+(?:moulding|molding)\s+machines?)\b",
    re.I,
)
RESELLER_RE = re.compile(
    r"\b(?:authorized|authorised)\s+(?:dealer|distributor|reseller)\b|"
    r"\b(?:dealer|reseller|trader|trading company)\s+(?:of|for)\s+"
    r"(?:injection|packaging|machine|press|textile|printing)\s+machines?\b",
    re.I,
)
SELLER_DOMAINS = {
    "jaintechhydrolub.com",
    "jthl.in",
    "jaintechimportexport.com",
}
SELLER_NAME_TOKENS = {"jaintech", "jthl", "hydrolub"}
OEM_NEGATION_PREFIX_RE = re.compile(
    r"\b(?:not(?!\s+only\b)|never|no\s+longer|isn['’]?t|aren['’]?t|wasn['’]?t|weren['’]?t|"
    r"don['’]?t|do\s+not|doesn['’]?t|does\s+not|cannot|can['’]?t)\b[^.;]{0,40}$",
    re.I,
)
REJECTION_NEGATION_PREFIX_RE = re.compile(
    r"\b(?:no|not|never|without|do\s+not|don['’]?t|does\s+not|doesn['’]?t|"
    r"isn['’]?t|aren['’]?t|we\s+do\s+not|we\s+don['’]?t)\b[^.;]{0,35}$",
    re.I,
)


def match_is_negated(
    text: str,
    match: re.Match[str],
    *,
    pattern: re.Pattern[str] = REJECTION_NEGATION_PREFIX_RE,
) -> bool:
    prefix = text[max(0, match.start() - 55) : match.start()]
    return bool(pattern.search(prefix))
GENERIC_IDENTITY_TOKENS = {
    "and", "india", "indian", "machine", "machines", "machinery", "plastic",
    "plastics", "injection", "moulding", "molding", "engineering", "industries",
    "industry", "international", "private", "limited", "pvt", "ltd", "company",
    "corporation", "enterprise", "enterprises", "technology", "technologies",
    "works", "manufacturer", "manufacturers", "trading", "export", "exports",
}


def _snippet(text: str, match: re.Match[str], radius: int = 100) -> str:
    start = max(0, match.start() - radius)
    end = min(len(text), match.end() + radius)
    return " ".join(text[start:end].split())


def _company_tokens(name: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9]+", name.casefold())
        if token not in GENERIC_IDENTITY_TOKENS and len(token) >= 3
    }


def _is_seller_domain(host: str) -> bool:
    host = host.lower().removeprefix("www.")
    return any(host == domain or host.endswith(f".{domain}") for domain in SELLER_DOMAINS)


def _assess_catalogue_fit_baseline(
    company: Company,
    website_pages: list[tuple[str, str]],
) -> Company:
    """Baseline deterministic rules; then independent verification wraps this."""
    company.catalogue_application = ""
    company.oem_evidence = ""
    company.fit_evidence = ""
    company.application_focus = ""
    company.focus_evidence = ""
    company.source_tier = best_tier(
        company.source_tier, tier_for_source(company.source)
    )
    company.technical_specs = technical_specs_json(website_pages)
    company.qualification_status = "unverified"
    company.qualification_reason = ""

    host = (urlsplit(company.website).hostname or "").lower() if company.website else ""
    if _is_seller_domain(host) or (company.company_name and any(
        token in company.company_name.casefold() for token in SELLER_NAME_TOKENS
    )):
        company.qualification_status = "rejected"
        company.qualification_reason = "This is the catalogue supplier, not a prospect."
        return company
    if not company.website or host_is_directory(host):
        company.qualification_reason = "No non-directory official website to verify."
        return company
    if not website_pages:
        company.qualification_reason = "No readable first-party website pages were crawled."
        return company

    normalized_pages = [
        (url, " ".join(text.split()))
        for url, text in website_pages
        if text and text.strip()
    ]
    if not normalized_pages:
        company.qualification_reason = "Crawled pages contained no usable text."
        return company

    tokens = _company_tokens(company.company_name)
    searchable_identity = f"{host} " + " ".join(text.casefold() for _, text in normalized_pages)
    if not tokens or not any(token in searchable_identity for token in tokens):
        company.qualification_reason = "Website identity could not be matched to the directory company."
        return company

    all_text = " ".join(text for _, text in normalized_pages)
    reject_match = next(
        (match for match in REJECT_RE.finditer(all_text) if not match_is_negated(all_text, match)),
        None,
    )
    if reject_match:
        company.qualification_status = "rejected"
        company.qualification_reason = f"Disqualifying business evidence: {_snippet(all_text, reject_match)}"
        return company

    seller_match = next(
        (match for match in RESELLER_RE.finditer(all_text) if not match_is_negated(all_text, match)),
        None,
    )
    manufacturer_matches: list[tuple[str, str, re.Match[str]]] = []
    for url, text in normalized_pages:
        for match in MANUFACTURER_RE.finditer(text):
            manufacturer_matches.append((url, text, match))
    if seller_match and not manufacturer_matches:
        company.qualification_status = "rejected"
        company.qualification_reason = f"Reseller/dealer evidence without OEM proof: {_snippet(all_text, seller_match)}"
        return company
    if not manufacturer_matches:
        company.qualification_status = "review_required"
        company.qualification_reason = (
            "No first-party manufacturer statement found on the company website."
        )
        return company
    first_url, first_text, first_match = manufacturer_matches[0]
    company.oem_evidence = f"{first_url}: {_snippet(first_text, first_match)}"

    # Manufacturer, application, and lubrication evidence must be on the same
    # first-party page and near one another, not scattered across unrelated pages.
    selected_application: tuple[
        str, str, str, str, re.Match[str], re.Match[str], re.Match[str]
    ] | None = None
    applications_found: list[tuple[str, str, str, re.Match[str]]] = []
    for url, text in normalized_pages:
        for label, segment, app_pattern in CATALOGUE_APPLICATIONS:
            app_match = app_pattern.search(text)
            if not app_match:
                continue
            applications_found.append((url, label, text, app_match))
            lube_match = LUBRICATION_RE.search(text)
            if not lube_match:
                component_match = LUBRICATED_COMPONENT_RE.search(text)
                if component_match is None and segment == "adjacent":
                    component_match = INJECTION_COMPONENT_RE.search(text)
                bare_lube = re.search(r"\b(?:lubrication|lubricating|grease|greasing)\b", text, re.I)
                if bare_lube and component_match:
                    lube_match = bare_lube
            if not lube_match:
                continue
            # Reject distant footer/nav co-occurrence; the two signals must be
            # in the same local product/specification passage.
            if abs(app_match.start() - lube_match.start()) > PROXIMITY_CHARS:
                continue
            manufacturer_match = next(
                (
                    match
                    for manufacturer_url, _, match in manufacturer_matches
                    if manufacturer_url == url
                    and abs(match.start() - app_match.start()) <= PROXIMITY_CHARS
                ),
                None,
            )
            if manufacturer_match is None:
                continue
            selected_application = (
                url,
                label,
                segment,
                text,
                manufacturer_match,
                app_match,
                lube_match,
            )
            break
        if selected_application:
            break

    if not selected_application:
        if applications_found and not company.catalogue_application:
            _, label, app_text, app_match = applications_found[0]
            company.catalogue_application = label
            company.fit_evidence = f"Application evidence: {_snippet(app_text, app_match)}"
        company.qualification_status = "review_required"
        if not applications_found:
            company.qualification_reason = (
                "Manufacturer language was found, but no catalogue-listed machine application "
                "was confirmed on the first-party website."
            )
        else:
            company.qualification_reason = (
                "Potential catalogue machine application found, but the same first-party "
                "product/specification page did not provide nearby explicit lubrication evidence "
                "and manufacturer proof."
            )
        return company

    app_url, label, segment, app_text, manufacturer_match, app_match, lube_match = selected_application
    company.oem_evidence = f"{app_url}: {_snippet(app_text, manufacturer_match)}"
    company.catalogue_application = label
    company.fit_evidence = (
        f"{app_url}: application [{_snippet(app_text, app_match)}]; "
        f"lubrication [{_snippet(app_text, lube_match)}]"
    )
    if segment == "adjacent":
        company.qualification_status = "qualified_adjacent"
        company.qualification_reason = (
            "First-party OEM and lubrication evidence found for injection-moulding machinery; "
            "this application is adjacent to, but not explicitly listed in, the catalogue."
        )
    else:
        company.qualification_status = "qualified"
        company.qualification_reason = (
            "First-party OEM, catalogue-listed machine application, and explicit lubrication "
            "evidence found on the same company page."
        )
    return company


def assess_catalogue_fit(
    company: Company,
    website_pages: list[tuple[str, str]],
    *,
    claims: list["EvidenceClaim"] | None = None,
) -> Company:
    """Apply baseline catalogue rules, then independent structured verification.

    The verifier can downgrade or reject a baseline match when quotes,
    identity, OEM language, application fit, proximity, or adversarial checks
    fail. It never upgrades a baseline non-qualification.
    """
    from .agents import verify_company_evidence

    _assess_catalogue_fit_baseline(company, website_pages)
    baseline_status = company.qualification_status
    baseline_reason = company.qualification_reason
    return verify_company_evidence(
        company,
        website_pages,
        claims_override=claims,
        baseline_status=baseline_status,
        baseline_reason=baseline_reason,
    )
