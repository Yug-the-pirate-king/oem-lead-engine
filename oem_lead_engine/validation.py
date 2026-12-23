from __future__ import annotations

import json
import re
from typing import Any

from .scrapers.common import valid_email

ALLOWED_QUALIFICATION_STATUSES = {
    "unverified",
    "review_required",
    "rejected",
    "qualified",
    "qualified_adjacent",
    "not_catalogue_fit",
}
ALLOWED_WORKFLOW_STATUSES = {
    "unverified",
    "review_required",
    "rejected",
    "ready_for_human",
    "approved_for_outreach",
    "not_catalogue_fit",
}
DECIDABLE_STATUSES = {"qualified", "qualified_adjacent"}
ALLOWED_CLAIM_STATUSES = {"extracted", "verified", "unverified", "contradicted"}
PHONE_RE = re.compile(r"^\+91[1-9]\d{9}$")


class DataValidationError(ValueError):
    """Raised when stored records violate export/workflow invariants."""


def _split_values(value: object) -> list[str]:
    return [part.strip() for part in str(value or "").split(";") if part.strip()]


def _claims_errors(value: object) -> list[str]:
    try:
        parsed = json.loads(str(value or ""))
    except (TypeError, ValueError):
        return ["qualified record has no structured evidence_claims"]
    if not isinstance(parsed, list) or not parsed:
        return ["qualified record has no structured evidence_claims"]
    errors: list[str] = []
    verified = 0
    for index, claim in enumerate(parsed):
        if not isinstance(claim, dict):
            errors.append(f"evidence_claims[{index}] is not an object")
            continue
        for key in ("claim_type", "source_url", "exact_quote", "status"):
            if not str(claim.get(key) or "").strip():
                errors.append(f"evidence_claims[{index}] is missing {key}")
        status = str(claim.get("status") or "").strip()
        if status == "verified":
            verified += 1
        elif status and status not in ALLOWED_CLAIM_STATUSES:
            errors.append(f"evidence_claims[{index}] has unknown status {status!r}")
    if not verified:
        errors.append("qualified record has no verified evidence claim")
    return errors


def _report_errors(value: object) -> list[str]:
    try:
        parsed = json.loads(str(value or ""))
    except (TypeError, ValueError):
        return ["qualified record is missing a verification_report object"]
    if not isinstance(parsed, dict):
        return ["qualified record is missing a verification_report object"]
    if not isinstance(parsed.get("verifier_results"), dict):
        return ["verification_report is missing verifier_results"]
    return []


def validate_contact_fields(record: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    for email in _split_values(record.get("emails")):
        if not valid_email(email.lower()):
            errors.append(f"invalid email address: {email!r}")
    for field in ("phones", "whatsapp"):
        for phone in _split_values(record.get(field)):
            if not PHONE_RE.fullmatch(phone):
                errors.append(f"invalid {field} value: {phone!r}")
    return errors


def validate_export_record(record: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    name = str(record.get("company_name") or "").strip()
    if not name:
        errors.append("company_name is empty")
    if not str(record.get("source") or "").strip():
        errors.append("source is empty")

    qualification = str(record.get("qualification_status") or "").strip()
    workflow = str(record.get("workflow_status") or "").strip()
    if qualification not in ALLOWED_QUALIFICATION_STATUSES:
        errors.append(f"unknown qualification_status: {qualification!r}")
    if workflow not in ALLOWED_WORKFLOW_STATUSES:
        errors.append(f"unknown workflow_status: {workflow!r}")

    errors.extend(validate_contact_fields(record))

    if qualification in DECIDABLE_STATUSES:
        if workflow not in {"ready_for_human", "approved_for_outreach"}:
            errors.append(
                f"{qualification} record has inconsistent workflow_status: {workflow!r}"
            )
        fingerprint = str(record.get("evidence_fingerprint") or "").strip()
        if len(fingerprint) < 16:
            errors.append("qualified record is missing a usable evidence_fingerprint")
        errors.extend(_claims_errors(record.get("evidence_claims")))
        errors.extend(_report_errors(record.get("verification_report")))
        if not str(record.get("oem_evidence") or "").strip():
            errors.append("qualified record is missing oem_evidence")
        if not str(record.get("fit_evidence") or "").strip():
            errors.append("qualified record is missing fit_evidence")
        if qualification == "qualified_adjacent":
            if not str(record.get("application_focus") or "").strip():
                errors.append("qualified_adjacent record is missing application_focus")
            if not str(record.get("focus_evidence") or "").strip():
                errors.append("qualified_adjacent record is missing focus_evidence")

    if workflow == "ready_for_human" and qualification not in DECIDABLE_STATUSES:
        errors.append("ready_for_human record must be qualified or qualified_adjacent")
    if workflow == "approved_for_outreach":
        if qualification not in DECIDABLE_STATUSES:
            errors.append("approved_for_outreach record must be qualified or qualified_adjacent")
        if str(record.get("human_decision") or "").strip() != "approved":
            errors.append("approved_for_outreach record must have human_decision=approved")
        if not str(record.get("reviewed_by") or "").strip():
            errors.append("approved_for_outreach record must name a human reviewer")
        if not str(record.get("reviewed_at") or "").strip():
            errors.append("approved_for_outreach record must record reviewed_at")
    elif str(record.get("human_decision") or "").strip() == "approved":
        errors.append("human_decision=approved record must have workflow_status=approved_for_outreach")
    if workflow == "rejected" and qualification != "rejected":
        errors.append("rejected workflow_status requires qualification_status=rejected")
    return errors


def validate_export_records(records: list[dict[str, Any]]) -> None:
    violations: list[str] = []
    for index, record in enumerate(records):
        errors = validate_export_record(record)
        if errors:
            label = str(record.get("company_name") or f"row {index + 1}")
            violations.append(f"{label}: {'; '.join(errors)}")
    if violations:
        preview = " | ".join(violations[:5])
        remainder = f" (+{len(violations) - 5} more)" if len(violations) > 5 else ""
        raise DataValidationError(f"Export validation failed: {preview}{remainder}")
