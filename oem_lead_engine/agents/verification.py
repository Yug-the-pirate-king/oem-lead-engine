from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from ..catalogue import (
    CATALOGUE_APPLICATIONS,
    LUBRICATED_COMPONENT_RE,
    LUBRICATION_RE,
    MANUFACTURER_RE,
    OEM_NEGATION_PREFIX_RE,
    PROXIMITY_CHARS,
    REJECT_RE,
    REJECTION_NEGATION_PREFIX_RE,
    RESELLER_RE,
    SELLER_NAME_TOKENS,
    _company_tokens,
    _is_seller_domain,
)
from ..injection_moulding import (
    INJECTION_COMPONENT_RE,
    INJECTION_MOULDING_FOCUS,
    has_injection_application,
)
from ..models import Company, workflow_status_for
from ..scrapers.common import host_is_directory
from ..technical_specs import extract_technical_specs_from_pages
from .claims import (
    EvidenceClaim,
    claims_to_json,
    evidence_fingerprint,
    host_from_url,
    normalize_text,
)
from .extraction import (
    BARE_LUBRICATION_RE,
    NEGATED_OEM_RE,
    TRADER_RE,
    extract_claims,
)

COMPONENT_PROXIMITY_CHARS = 350


@dataclass
class CheckResult:
    agent: str
    decision: str
    reason: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _normalized_pages(website_pages: list[tuple[str, str]]) -> list[tuple[str, str]]:
    pages: list[tuple[str, str]] = []
    seen: set[str] = set()
    for url, text in website_pages:
        normalized = normalize_text(text)
        if url and normalized and url not in seen:
            pages.append((url, normalized))
            seen.add(url)
    return pages


def _claim_position(text: str, claim: EvidenceClaim) -> int:
    if 0 <= claim.span_start <= len(text):
        return claim.span_start
    quote = normalize_text(claim.exact_quote)
    return text.find(quote) if quote else -1


def verify_claim_quotes(
    claims: list[EvidenceClaim],
    website_pages: list[tuple[str, str]],
    *,
    allowed_host: str = "",
) -> list[EvidenceClaim]:
    """Verify every claim's exact quote against its cited first-party page."""
    pages = dict(_normalized_pages(website_pages))
    allowed = host_from_url(allowed_host) if allowed_host else ""
    for claim in claims:
        quote = normalize_text(claim.exact_quote)
        text = pages.get(claim.source_url)
        source_host = host_from_url(claim.source_url)
        if not quote:
            claim.status = "unverified"
            claim.verification_note = "Claim has no exact source quote."
        elif text is None:
            claim.status = "unverified"
            claim.verification_note = "Cited source URL was not among the crawled first-party pages."
        elif quote not in text:
            claim.status = "unverified"
            claim.verification_note = (
                "Exact quote was not found verbatim on the cited source page."
            )
        elif allowed and source_host != allowed:
            claim.status = "unverified"
            claim.verification_note = (
                "Cited source URL is not on the company's official website host."
            )
        else:
            claim.status = "verified"
            claim.verification_note = "Exact quote verified verbatim on the cited first-party page."
    return claims


def check_quotes(
    claims: list[EvidenceClaim],
    website_pages: list[tuple[str, str]],
    company_host: str,
) -> CheckResult:
    verify_claim_quotes(claims, website_pages, allowed_host=company_host)
    if not claims:
        return CheckResult(
            "quote_verifier",
            "fail",
            "No evidence claims were extracted from first-party pages.",
            {"total": 0, "unverified": 0},
        )
    unverified = [claim for claim in claims if claim.status != "verified"]
    details = {
        "total": len(claims),
        "unverified": len(unverified),
        "unverified_types": sorted({claim.claim_type for claim in unverified}),
    }
    if unverified:
        first = unverified[0]
        return CheckResult(
            "quote_verifier",
            "fail",
            f"{len(unverified)} of {len(claims)} claims failed exact-quote verification; "
            f"first failure ({first.claim_type}): {first.verification_note}",
            details,
        )
    return CheckResult(
        "quote_verifier",
        "pass",
        f"All {len(claims)} extracted claims were verified verbatim on cited first-party pages.",
        details,
    )


def check_identity(
    company: Company,
    claims: list[EvidenceClaim],
) -> CheckResult:
    host = host_from_url(company.website)
    if not host:
        return CheckResult("identity_verifier", "fail", "No official website host to verify.")
    if host_is_directory(host):
        return CheckResult(
            "identity_verifier",
            "fail",
            f"Website host {host} is a directory, not a first-party company site.",
        )
    tokens = _company_tokens(company.company_name)
    if not tokens:
        return CheckResult(
            "identity_verifier",
            "fail",
            "Company name has no distinctive identity token to match.",
        )
    verified = [
        claim
        for claim in claims
        if claim.claim_type == "identity" and claim.status == "verified"
    ]
    if not verified:
        return CheckResult(
            "identity_verifier",
            "fail",
            "No verified first-party page quote matched the directory company identity.",
        )
    host_tokens = set(re.findall(r"[a-z0-9]+", host.casefold()))
    host_has_token = bool(tokens & host_tokens) or any(token in host for token in tokens)
    full_name = normalize_text(company.company_name).casefold()
    for claim in verified:
        quote = normalize_text(claim.exact_quote).casefold()
        matched_tokens = {
            token for token in tokens if re.search(rf"\b{re.escape(token)}\b", quote)
        }
        if full_name and full_name in quote:
            return CheckResult(
                "identity_verifier",
                "pass",
                "A verified first-party quote contains the full company name and matches the website host.",
                {"host": host, "identity_claim": claim.to_dict()},
            )
        if matched_tokens and host_has_token:
            return CheckResult(
                "identity_verifier",
                "pass",
                f"Verified first-party identity tokens ({', '.join(sorted(matched_tokens))}) "
                f"match the website host {host}.",
                {"host": host, "matched_tokens": sorted(matched_tokens)},
            )
        if len(matched_tokens) >= 2:
            return CheckResult(
                "identity_verifier",
                "pass",
                f"Verified first-party quote independently matches multiple company tokens "
                f"({', '.join(sorted(matched_tokens))}).",
                {"host": host, "matched_tokens": sorted(matched_tokens)},
            )
    return CheckResult(
        "identity_verifier",
        "fail",
        "Verified identity quote does not tie the website host strongly enough to the company name.",
        {"host": host},
    )


def _validate_oem_claim(claim: EvidenceClaim) -> bool:
    return bool(MANUFACTURER_RE.search(normalize_text(claim.exact_quote)))


def check_oem(
    company: Company,
    pages: list[tuple[str, str]],
    claims: list[EvidenceClaim],
) -> CheckResult:
    pages_map = dict(pages)
    candidates = [
        claim
        for claim in claims
        if claim.claim_type == "oem" and claim.status == "verified"
    ]
    if not candidates:
        return CheckResult(
            "oem_verifier",
            "fail",
            "No verbatim first-party manufacturer statement was verified.",
        )

    valid: list[EvidenceClaim] = []
    negated: list[EvidenceClaim] = []
    unsupported: list[EvidenceClaim] = []
    for claim in candidates:
        if not _validate_oem_claim(claim):
            claim.status = "unverified"
            claim.verification_note = (
                "Quote is verbatim, but does not contain manufacturer/OEM language."
            )
            unsupported.append(claim)
            continue
        text = pages_map.get(claim.source_url, "")
        position = _claim_position(text, claim)
        prefix = text[max(0, position - 55) : max(0, position)] if position >= 0 else ""
        if OEM_NEGATION_PREFIX_RE.search(prefix):
            claim.status = "contradicted"
            claim.verification_note = "Manufacturer phrase is negated in its source context."
            negated.append(claim)
        else:
            valid.append(claim)

    if not valid:
        reason = (
            "Manufacturer language was found only in a negated context."
            if negated
            else "No verified quote contained a valid manufacturer statement."
        )
        return CheckResult(
            "oem_verifier",
            "fail",
            reason,
            {"negated": len(negated), "unsupported": len(unsupported)},
        )
    return CheckResult(
        "oem_verifier",
        "pass",
        f"{len(valid)} verified first-party manufacturer statement(s) found without negation.",
        {"valid": len(valid), "negated": len(negated), "unsupported": len(unsupported)},
    )


def _validate_application_claim(claim: EvidenceClaim) -> bool:
    quote = normalize_text(claim.exact_quote)
    for label, segment, pattern in CATALOGUE_APPLICATIONS:
        if label != claim.value:
            continue
        if claim.segment and claim.segment != segment:
            return False
        return bool(pattern.search(quote))
    return False


def _component_spans(text: str) -> list[tuple[int, int]]:
    spans = [
        (match.start(), match.end()) for match in LUBRICATED_COMPONENT_RE.finditer(text)
    ]
    if has_injection_application(text):
        # Injection-only components expand the local fallback vocabulary; the
        # generic component terms remain covered by INJECTION_COMPONENT_RE too.
        spans.extend(
            (match.start(), match.end()) for match in INJECTION_COMPONENT_RE.finditer(text)
        )
    return spans


def _validate_lube_claim(claim: EvidenceClaim, text: str) -> bool:
    quote = normalize_text(claim.exact_quote)
    if claim.segment == "explicit":
        return bool(LUBRICATION_RE.search(quote))
    if claim.segment == "component_adjacent":
        if not BARE_LUBRICATION_RE.search(quote):
            return False
        position = _claim_position(text, claim)
        if position < 0:
            return False
        components = _component_spans(text)
        return any(
            abs(position - start) <= COMPONENT_PROXIMITY_CHARS
            or abs(position - end) <= COMPONENT_PROXIMITY_CHARS
            for start, end in components
        )
    return bool(LUBRICATION_RE.search(quote))


def _injection_focus_for(
    application: EvidenceClaim,
    local_lubes: list[EvidenceClaim],
    text: str,
) -> dict[str, Any] | None:
    """Classify verified injection-moulding focus evidence fail-closed."""
    if application.segment != "adjacent" or not local_lubes:
        return None
    explicit_lubes = [
        claim
        for claim in local_lubes
        if claim.segment == "explicit" and LUBRICATION_RE.search(normalize_text(claim.exact_quote))
    ]
    explicit_system = bool(explicit_lubes)
    app_position = _claim_position(text, application)
    component_matches = [
        (match.start(), match.end(), " ".join(match.group(0).casefold().split()))
        for match in INJECTION_COMPONENT_RE.finditer(text)
    ]

    def _components_near(claim: EvidenceClaim) -> list[str]:
        position = _claim_position(text, claim)
        if position < 0:
            return []
        return sorted(
            {
                name
                for start, end, name in component_matches
                if abs(position - start) <= COMPONENT_PROXIMITY_CHARS
                or abs(position - end) <= COMPONENT_PROXIMITY_CHARS
            }
        )

    with_components: list[tuple[EvidenceClaim, list[str]]] = []
    for claim in local_lubes:
        components = _components_near(claim)
        if components:
            with_components.append((claim, components))

    if with_components:
        focus_lube, matched_components = min(
            with_components,
            key=lambda item: (
                0 if item[0].segment == "explicit" else 1,
                abs(_claim_position(text, item[0]) - app_position),
            ),
        )
        level = "component_specific"
    elif explicit_system:
        focus_lube = min(
            explicit_lubes,
            key=lambda claim: abs(_claim_position(text, claim) - app_position),
        )
        matched_components = []
        level = "system_level"
    else:
        return None

    evidence = (
        f"{application.source_url}: focus={INJECTION_MOULDING_FOCUS}; level={level}; "
        f"matched_components=[{', '.join(matched_components)}]; "
        f"explicit_system_lubrication={'yes' if explicit_system else 'no'}; "
        f"application [{application.exact_quote}]; lubrication [{focus_lube.exact_quote}]"
    )
    return {
        "focus": INJECTION_MOULDING_FOCUS,
        "level": level,
        "source_url": application.source_url,
        "matched_components": matched_components,
        "explicit_system_lubrication": explicit_system,
        "application_quote": application.exact_quote,
        "lubrication_quote": focus_lube.exact_quote,
        "evidence": evidence,
    }


def check_catalogue_fit(
    company: Company,
    pages: list[tuple[str, str]],
    claims: list[EvidenceClaim],
) -> tuple[CheckResult, tuple[EvidenceClaim, EvidenceClaim, EvidenceClaim] | None]:
    pages_map = dict(pages)

    for claim in claims:
        if claim.status != "verified":
            continue
        if claim.claim_type == "catalogue_application" and not _validate_application_claim(claim):
            claim.status = "unverified"
            claim.verification_note = (
                "Quote is verbatim, but does not support the labelled catalogue application."
            )
        elif claim.claim_type == "lubrication_evidence" and not _validate_lube_claim(
            claim, pages_map.get(claim.source_url, "")
        ):
            claim.status = "unverified"
            claim.verification_note = (
                "Quote is verbatim, but does not provide explicit/local lubrication evidence."
            )
        elif claim.claim_type == "oem":
            if not _validate_oem_claim(claim):
                claim.status = "unverified"
                claim.verification_note = (
                    "Quote is verbatim, but does not contain manufacturer/OEM language."
                )
            else:
                text = pages_map.get(claim.source_url, "")
                position = _claim_position(text, claim)
                prefix = text[max(0, position - 55) : max(0, position)] if position >= 0 else ""
                if OEM_NEGATION_PREFIX_RE.search(prefix):
                    claim.status = "contradicted"
                    claim.verification_note = (
                        "Manufacturer phrase is negated in its source context."
                    )

    verified_apps = [
        claim
        for claim in claims
        if claim.claim_type == "catalogue_application" and claim.status == "verified"
    ]
    verified_lubes = [
        claim
        for claim in claims
        if claim.claim_type == "lubrication_evidence" and claim.status == "verified"
    ]
    verified_oems = [
        claim for claim in claims if claim.claim_type == "oem" and claim.status == "verified"
    ]
    counts = {
        "applications": len(verified_apps),
        "lubrication": len(verified_lubes),
        "oem": len(verified_oems),
    }
    if not verified_apps:
        return (
            CheckResult(
                "catalogue_fit_verifier",
                "fail",
                "No verified first-party quote established a catalogue-listed or adjacent machine application.",
                counts,
            ),
            None,
        )
    if not verified_lubes:
        return (
            CheckResult(
                "catalogue_fit_verifier",
                "fail",
                "Application evidence was found, but no verified explicit or locally component-linked "
                "lubrication quote was present on the first-party site.",
                counts,
            ),
            None,
        )
    if not verified_oems:
        return (
            CheckResult(
                "catalogue_fit_verifier",
                "fail",
                "Application evidence was found, but no verified manufacturer statement was on the same page.",
                counts,
            ),
            None,
        )

    candidates: list[tuple[EvidenceClaim, EvidenceClaim, EvidenceClaim]] = []
    for application in verified_apps:
        local_oems = [
            claim
            for claim in verified_oems
            if claim.source_url == application.source_url
            and abs(claim.span_start - application.span_start) <= PROXIMITY_CHARS
        ]
        local_lubes = [
            claim
            for claim in verified_lubes
            if claim.source_url == application.source_url
            and abs(claim.span_start - application.span_start) <= PROXIMITY_CHARS
        ]
        if local_oems and local_lubes:
            oem = min(local_oems, key=lambda claim: abs(claim.span_start - application.span_start))
            lube = min(
                local_lubes, key=lambda claim: abs(claim.span_start - application.span_start)
            )
            candidates.append((application, oem, lube))

    if not candidates:
        return (
            CheckResult(
                "catalogue_fit_verifier",
                "fail",
                "Application, manufacturer, and lubrication quotes were not within "
                f"{PROXIMITY_CHARS} characters of one another on the same first-party page.",
                counts,
            ),
            None,
        )

    application, oem, lube = candidates[0]
    segment = application.segment
    injection_focus = None
    if segment == "adjacent":
        source_text = pages_map.get(application.source_url, "")
        local_lubes = [
            claim
            for claim in verified_lubes
            if claim.source_url == application.source_url
            and abs(claim.span_start - application.span_start) <= PROXIMITY_CHARS
        ]
        injection_focus = _injection_focus_for(application, local_lubes, source_text)
        if injection_focus is None:
            return (
                CheckResult(
                    "catalogue_fit_verifier",
                    "fail",
                    "Injection-moulding application was found, but no verified "
                    "component-specific or explicit system-level lubrication focus "
                    "evidence could be established.",
                    counts,
                ),
                None,
            )

    details = {
        **counts,
        "injection_focus": injection_focus,
        "selected": {
            "source_url": application.source_url,
            "application": application.to_dict(),
            "oem": oem.to_dict(),
            "lubrication": lube.to_dict(),
        },
    }
    if segment == "adjacent":
        components = ", ".join(injection_focus["matched_components"]) if injection_focus else ""
        focus_label = injection_focus["level"] if injection_focus else "unclassified"
        if components:
            focus_label = f"{focus_label} ({components})"
        return (
            CheckResult(
                "catalogue_fit_verifier",
                "pass",
                "Verified first-party OEM and nearby lubrication quotes support "
                f"injection-moulding machinery focus [{focus_label}], which is adjacent to "
                "(not explicitly listed in) the catalogue.",
                details,
            ),
            candidates[0],
        )
    return (
        CheckResult(
            "catalogue_fit_verifier",
            "pass",
            "Verified first-party OEM, catalogue-listed machine application, and nearby lubrication "
            "quotes all occur on the same page.",
            details,
        ),
        candidates[0],
    )


def _validate_rejection_claim(claim: EvidenceClaim) -> bool:
    quote = normalize_text(claim.exact_quote)
    if claim.segment == "reseller":
        return bool(RESELLER_RE.search(quote))
    if claim.segment == "non_oem":
        return bool(TRADER_RE.search(quote))
    return bool(REJECT_RE.search(quote) or NEGATED_OEM_RE.search(quote))


def check_adversarial(
    company: Company,
    pages: list[tuple[str, str]],
    claims: list[EvidenceClaim],
) -> CheckResult:
    pages_map = dict(pages)
    host = host_from_url(company.website)
    name_folded = normalize_text(company.company_name).casefold()
    if _is_seller_domain(host) or any(token in name_folded for token in SELLER_NAME_TOKENS):
        return CheckResult(
            "adversarial_rejection",
            "reject",
            "Company matches the catalogue supplier (JainTech/JTHL), not a prospect.",
        )

    active_rejections: list[EvidenceClaim] = []
    contradicted_rejections = 0
    for claim in claims:
        if claim.claim_type != "rejection_signal" or claim.status != "verified":
            continue
        if not _validate_rejection_claim(claim):
            claim.status = "unverified"
            claim.verification_note = (
                "Quote is verbatim, but does not support the labelled rejection signal."
            )
            continue
        text = pages_map.get(claim.source_url, "")
        position = claim.span_start if 0 <= claim.span_start <= len(text) else _claim_position(text, claim)
        prefix = text[max(0, position - 45) : position] if position >= 0 else ""
        if REJECTION_NEGATION_PREFIX_RE.search(prefix):
            claim.status = "contradicted"
            claim.verification_note = (
                "Rejection phrase is negated in context and is not treated as disqualifying."
            )
            contradicted_rejections += 1
            continue
        active_rejections.append(claim)

    contradicted_oems = [
        claim for claim in claims if claim.claim_type == "oem" and claim.status == "contradicted"
    ]
    if contradicted_oems:
        claim = contradicted_oems[0]
        return CheckResult(
            "adversarial_rejection",
            "reject",
            f"Conflicting evidence: manufacturer claim is negated in context ({claim.source_url}).",
            {"negated_oem_claims": len(contradicted_oems)},
        )
    if active_rejections:
        strongest = next(
            (claim for claim in active_rejections if claim.segment == "disqualifying"),
            active_rejections[0],
        )
        return CheckResult(
            "adversarial_rejection",
            "reject",
            f"Disqualifying business-model evidence ({strongest.segment}): "
            f"{strongest.source_url}: {strongest.exact_quote}",
            {
                "active_rejections": len(active_rejections),
                "contradicted_rejections": contradicted_rejections,
                "selected": strongest.to_dict(),
            },
        )
    return CheckResult(
        "adversarial_rejection",
        "pass",
        "No active disqualifying, reseller, or contradictory business-model evidence remained.",
        {
            "active_rejections": 0,
            "contradicted_rejections": contradicted_rejections,
        },
    )


def verify_company_evidence(
    company: Company,
    website_pages: list[tuple[str, str]],
    *,
    claims_override: list[EvidenceClaim] | None = None,
    baseline_status: str | None = None,
    baseline_reason: str = "",
) -> Company:
    """Run independent quote, identity, OEM, fit, and adversarial checks.

    When baseline_status is supplied, the stricter of the baseline and agent
    decisions wins: verification can downgrade or reject, never silently
    upgrade a baseline non-qualification.
    """
    pages = _normalized_pages(website_pages)
    company.application_focus = ""
    company.focus_evidence = ""
    if claims_override is None:
        claims = extract_claims(company, pages)
    else:
        claims = [EvidenceClaim.from_dict(item.to_dict()) for item in claims_override]

    company_host = host_from_url(company.website)
    quote_check = check_quotes(claims, pages, company_host)
    identity_check = check_identity(company, claims)
    oem_check = check_oem(company, pages, claims)
    fit_check, selected = check_catalogue_fit(company, pages, claims)
    adversarial_check = check_adversarial(company, pages, claims)

    if adversarial_check.decision == "reject":
        agent_verdict = "rejected"
        agent_reason = adversarial_check.reason
    elif quote_check.decision != "pass":
        agent_verdict = "review_required"
        agent_reason = quote_check.reason
    elif identity_check.decision != "pass":
        agent_verdict = "review_required"
        agent_reason = identity_check.reason
    elif oem_check.decision != "pass":
        agent_verdict = "review_required"
        agent_reason = oem_check.reason
    elif fit_check.decision != "pass" or selected is None:
        agent_verdict = "review_required"
        agent_reason = fit_check.reason
    elif selected[0].segment == "adjacent":
        agent_verdict = "qualified_adjacent"
        agent_reason = fit_check.reason
    else:
        agent_verdict = "qualified"
        agent_reason = fit_check.reason

    if agent_verdict == "rejected" or baseline_status == "rejected":
        final_status = "rejected"
        final_reason = (
            adversarial_check.reason
            if agent_verdict == "rejected"
            else (baseline_reason or adversarial_check.reason)
        )
    elif baseline_status in {"qualified", "qualified_adjacent"}:
        if agent_verdict == baseline_status:
            final_status = baseline_status
            final_reason = baseline_reason or agent_reason
        else:
            final_status = "review_required"
            final_reason = (
                "Independent verification did not confirm the baseline qualification "
                f"({agent_verdict}: {agent_reason})"
            )
    elif baseline_status is None:
        final_status = agent_verdict
        final_reason = agent_reason
    elif baseline_status == "unverified":
        final_status = "unverified"
        final_reason = baseline_reason or "No first-party evidence was available."
    else:
        final_status = "review_required"
        final_reason = baseline_reason or agent_reason

    workflow_status = (
        "ready_for_human"
        if final_status in {"qualified", "qualified_adjacent"}
        else workflow_status_for(final_status)
    )
    injection_focus = fit_check.details.get("injection_focus") if fit_check.decision == "pass" else None
    if (
        final_status == "qualified_adjacent"
        and selected is not None
        and selected[0].segment == "adjacent"
        and isinstance(injection_focus, dict)
        and injection_focus.get("level") in {"component_specific", "system_level"}
        and injection_focus.get("evidence")
    ):
        company.application_focus = INJECTION_MOULDING_FOCUS
        company.focus_evidence = str(injection_focus["evidence"])

    verified_oems = [
        claim for claim in claims if claim.claim_type == "oem" and claim.status == "verified"
    ]
    verified_apps = [
        claim
        for claim in claims
        if claim.claim_type == "catalogue_application" and claim.status == "verified"
    ]
    if selected is not None:
        application, oem, lubrication = selected
        company.catalogue_application = application.value
        company.oem_evidence = f"{oem.source_url}: {oem.exact_quote}"
        company.fit_evidence = (
            f"{application.source_url}: application [{application.exact_quote}]; "
            f"lubrication [{lubrication.exact_quote}]"
        )
    else:
        company.catalogue_application = verified_apps[0].value if verified_apps else ""
        company.oem_evidence = (
            f"{verified_oems[0].source_url}: {verified_oems[0].exact_quote}"
            if verified_oems
            else ""
        )
        company.fit_evidence = (
            f"{verified_apps[0].source_url}: application [{verified_apps[0].exact_quote}]"
            if verified_apps
            else ""
        )

    fingerprint = evidence_fingerprint(claims, qualification_status=final_status)
    report = {
        "agent_verdict": agent_verdict,
        "agent_reason": agent_reason,
        "baseline_qualification_status": baseline_status or "",
        "baseline_qualification_reason": baseline_reason,
        "final_qualification_status": final_status,
        "final_qualification_reason": final_reason,
        "workflow_status": workflow_status,
        "application_focus": company.application_focus,
        "injection_focus": injection_focus,
        "source_tier": company.source_tier,
        "technical_specs": extract_technical_specs_from_pages(website_pages),
        "evidence_fingerprint": fingerprint,
        "claim_counts": {
            status: sum(1 for claim in claims if claim.status == status)
            for status in ("verified", "unverified", "contradicted")
        },
        "selected_claims": (
            {
                "application": selected[0].to_dict(),
                "oem": selected[1].to_dict(),
                "lubrication": selected[2].to_dict(),
            }
            if selected
            else None
        ),
        "verifier_results": {
            result.agent: result.to_dict()
            for result in (
                quote_check,
                identity_check,
                oem_check,
                fit_check,
                adversarial_check,
            )
        },
    }

    company.evidence_claims = claims_to_json(claims)
    company.verification_report = json.dumps(report, ensure_ascii=False)
    company.evidence_fingerprint = fingerprint
    company.qualification_status = final_status
    company.qualification_reason = final_reason
    company.workflow_status = workflow_status
    return company
