from __future__ import annotations

from dataclasses import asdict, dataclass, fields


@dataclass
class Company:
    company_name: str
    source: str
    city: str = ""
    product: str = ""
    contact_person: str = ""
    emails: str = ""
    phones: str = ""
    whatsapp: str = ""
    website: str = ""
    source_url: str = ""
    profile_url: str = ""
    evidence: str = ""
    verification_status: str = "review_required"
    catalogue_application: str = ""
    oem_evidence: str = ""
    fit_evidence: str = ""
    application_focus: str = ""
    focus_evidence: str = ""
    qualification_status: str = "unverified"
    qualification_reason: str = ""
    crawled_at: str = ""
    evidence_claims: str = ""
    verification_report: str = ""
    workflow_status: str = "unverified"
    evidence_fingerprint: str = ""
    human_decision: str = ""
    reviewed_by: str = ""
    review_notes: str = ""
    reviewed_at: str = ""
    source_tier: str = ""
    technical_specs: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "Company":
        allowed = {item.name for item in fields(cls)}
        cleaned = {
            key: str(val or "")
            for key, val in value.items()
            if key in allowed
        }
        return cls(**cleaned)  # type: ignore[arg-type]


def workflow_status_for(qualification_status: str) -> str:
    """Map automated qualification status to the human-review workflow stage."""
    status = (qualification_status or "").strip()
    if status in {"qualified", "qualified_adjacent"}:
        return "ready_for_human"
    if status in {"unverified", "review_required", "rejected"}:
        return status
    return "review_required" if status else "unverified"
