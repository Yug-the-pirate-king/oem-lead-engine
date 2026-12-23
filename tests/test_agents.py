import asyncio
import csv
import json
import sys
from pathlib import Path

import pytest

from oem_lead_engine.agents import (
    EvidenceClaim,
    claims_from_json,
    extract_claims,
    normalize_text,
    verify_claim_quotes,
)
from oem_lead_engine.catalogue import assess_catalogue_fit
from oem_lead_engine.cli import parse_args, run
from oem_lead_engine.injection_moulding import INJECTION_MOULDING_FOCUS
from oem_lead_engine.models import Company
from oem_lead_engine.storage import LeadStore


def _qualified_sample() -> tuple[Company, list[tuple[str, str]]]:
    company = Company(
        company_name="Target Machine Tools Pvt Ltd",
        source="pmmai",
        website="https://target-machine-tools.in/",
    )
    pages = [
        (
            "https://target-machine-tools.in/products",
            "Target Machine Tools Pvt Ltd is a manufacturer of CNC machine tools. "
            "Our machining centers use an automatic centralized lubrication system "
            "for bearings and guideways.",
        )
    ]
    return company, pages


def _injection_sample(
    company_name: str = "Target Injection Machines",
    website: str = "https://target-injection.in/",
    *,
    body: str = "The toggle and tie bars use an automatic centralized lubrication system.",
) -> tuple[Company, list[tuple[str, str]]]:
    company = Company(
        company_name=company_name,
        source="pmmai",
        website=website,
    )
    pages = [
        (
            website.rstrip("/") + "/products",
            f"{company_name} is a manufacturer of plastic injection moulding machines. {body}",
        )
    ]
    return company, pages


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def test_quote_verification_accepts_normalized_quotes_and_rejects_tampering() -> None:
    company, pages = _qualified_sample()
    claims = extract_claims(company, pages)
    assert claims
    verify_claim_quotes(claims, pages, allowed_host=company.website)
    assert all(claim.status == "verified" for claim in claims)
    for claim in claims:
        assert claim.exact_quote in normalize_text(pages[0][1])

    whitespace = EvidenceClaim(
        claim_type="identity",
        value="Target Machine Tools Pvt Ltd",
        source_url=pages[0][0],
        exact_quote="Target   Machine\nTools Pvt Ltd",
    )
    verify_claim_quotes([whitespace], pages, allowed_host=company.website)
    assert whitespace.status == "verified"

    tampered = EvidenceClaim(
        claim_type="oem",
        value="manufacturer of",
        source_url=pages[0][0],
        exact_quote="We manufacture spacecraft on Mars.",
    )
    verify_claim_quotes([tampered], pages, allowed_host=company.website)
    assert tampered.status == "unverified"
    assert "not found verbatim" in tampered.verification_note

    foreign_page = "https://unrelated-host.example/products"
    foreign = EvidenceClaim(
        claim_type="oem",
        value="manufacturer of",
        source_url=foreign_page,
        exact_quote="is a manufacturer of CNC machine tools",
    )
    verify_claim_quotes(
        [foreign],
        pages + [(foreign_page, pages[0][1])],
        allowed_host=company.website,
    )
    assert foreign.status == "unverified"
    assert "official website host" in foreign.verification_note


def test_qualified_candidate_produces_verified_claims_and_ready_for_human() -> None:
    company, pages = _qualified_sample()
    result = assess_catalogue_fit(company, pages)
    assert result.qualification_status == "qualified"
    assert result.workflow_status == "ready_for_human"
    assert result.human_decision == ""
    assert result.evidence_fingerprint

    claims = claims_from_json(result.evidence_claims)
    assert claims
    assert all(claim.status == "verified" for claim in claims)
    assert {
        "identity",
        "oem",
        "catalogue_application",
        "lubrication_evidence",
    }.issubset({claim.claim_type for claim in claims})
    for claim in claims:
        assert claim.source_url == pages[0][0]
        assert claim.exact_quote in normalize_text(pages[0][1])

    report = json.loads(result.verification_report)
    assert report["agent_verdict"] == "qualified"
    assert report["final_qualification_status"] == "qualified"
    assert report["workflow_status"] == "ready_for_human"
    for agent in (
        "quote_verifier",
        "identity_verifier",
        "oem_verifier",
        "catalogue_fit_verifier",
        "adversarial_rejection",
    ):
        assert report["verifier_results"][agent]["decision"] == "pass"

    # Deterministic fingerprint for identical verified evidence.
    again = assess_catalogue_fit(
        Company(
            company_name="Target Machine Tools Pvt Ltd",
            source="pmmai",
            website="https://target-machine-tools.in/",
        ),
        pages,
    )
    assert again.qualification_status == "qualified"
    assert again.evidence_fingerprint == result.evidence_fingerprint


def test_tampered_lubrication_claim_is_unpublishable_and_fails_closed() -> None:
    company, pages = _qualified_sample()
    claims = extract_claims(company, pages)
    lubrication = next(
        claim for claim in claims if claim.claim_type == "lubrication_evidence"
    )
    lubrication.exact_quote = "An unverified lubrication promise not on the page."

    result = assess_catalogue_fit(
        Company(
            company_name=company.company_name,
            source=company.source,
            website=company.website,
        ),
        pages,
        claims=claims,
    )
    assert result.qualification_status == "review_required"
    assert result.workflow_status == "review_required"
    report = json.loads(result.verification_report)
    assert report["verifier_results"]["quote_verifier"]["decision"] == "fail"
    assert report["agent_verdict"] == "review_required"
    assert "unverified lubrication promise" not in result.fit_evidence
    assert "unverified lubrication promise" not in result.oem_evidence
    claims_after = claims_from_json(result.evidence_claims)
    assert any(
        claim.claim_type == "lubrication_evidence"
        and claim.status == "unverified"
        and claim.exact_quote == "An unverified lubrication promise not on the page."
        for claim in claims_after
    )
    assert result.evidence_fingerprint


def test_conflicting_reseller_evidence_rejects_even_with_manufacturer_claim() -> None:
    company = Company(
        company_name="Target Packaging Machines Pvt Ltd",
        source="pmmai",
        website="https://target-packaging-machines.in/",
    )
    pages = [
        (
            "https://target-packaging-machines.in/about",
            "Target Packaging Machines Pvt Ltd is a manufacturer of packaging machines. "
            "We are also an authorized dealer of injection molding machines. "
            "Our packaging machines use an automatic centralized lubrication system.",
        )
    ]
    result = assess_catalogue_fit(company, pages)
    assert result.qualification_status == "rejected"
    assert result.workflow_status == "rejected"
    report = json.loads(result.verification_report)
    assert report["verifier_results"]["adversarial_rejection"]["decision"] == "reject"
    claims = claims_from_json(result.evidence_claims)
    assert any(
        claim.claim_type == "rejection_signal"
        and claim.segment == "reseller"
        and claim.status == "verified"
        for claim in claims
    )


def test_negated_manufacturer_claim_is_adversarially_rejected() -> None:
    company = Company(
        company_name="Target Machine Tools Pvt Ltd",
        source="pmmai",
        website="https://target-machine-tools.in/",
    )
    pages = [
        (
            "https://target-machine-tools.in/products",
            "Target Machine Tools Pvt Ltd is not a manufacturer of machine tools. "
            "Our machining centers use an automatic centralized lubrication system for bearings.",
        )
    ]
    result = assess_catalogue_fit(company, pages)
    assert result.qualification_status == "rejected"
    assert result.workflow_status == "rejected"
    report = json.loads(result.verification_report)
    assert report["verifier_results"]["adversarial_rejection"]["decision"] == "reject"
    claims = claims_from_json(result.evidence_claims)
    assert any(
        claim.claim_type == "oem" and claim.status == "contradicted" for claim in claims
    )


def test_negated_job_work_disclaimer_does_not_falsely_reject_oem() -> None:
    company = Company(
        company_name="Target Machine Tools Pvt Ltd",
        source="pmmai",
        website="https://target-machine-tools.in/",
    )
    pages = [
        (
            "https://target-machine-tools.in/products",
            "We do not offer custom plastic moulding services. "
            "Target Machine Tools Pvt Ltd is a manufacturer of CNC machine tools. "
            "Our machining centers use an automatic centralized lubrication system for bearings.",
        )
    ]
    result = assess_catalogue_fit(company, pages)
    assert result.qualification_status == "qualified"
    assert result.workflow_status == "ready_for_human"
    claims = claims_from_json(result.evidence_claims)
    assert any(
        claim.claim_type == "rejection_signal" and claim.status == "contradicted"
        for claim in claims
    )


def test_human_approval_is_hard_gate_and_evidence_change_revokes_it(tmp_path: Path) -> None:
    company, pages = _qualified_sample()
    store = LeadStore(tmp_path / "leads.sqlite")
    try:
        qualified = assess_catalogue_fit(company, pages)
        assert qualified.qualification_status == "qualified"
        store.upsert(qualified)

        weak = assess_catalogue_fit(
            Company(
                company_name="Target Injection Machines",
                source="pmmai",
                website="https://target-injection.in/",
            ),
            [
                (
                    "https://target-injection.in/products",
                    "Target Injection Machines is a manufacturer of plastic injection moulding machines.",
                )
            ],
        )
        assert weak.qualification_status == "review_required"
        store.upsert(weak)
        with pytest.raises(ValueError, match="Only verified evidence-backed candidates"):
            store.approve_lead("Target Injection Machines", reviewer="Asha")

        approved_path = tmp_path / "approved.csv"
        store.export_csv(approved_path, workflow_statuses=("approved_for_outreach",))
        assert _read_csv_rows(approved_path) == []

        approved = store.approve_lead(
            "Target Machine Tools Pvt Ltd",
            reviewer="Asha",
            notes="Checked product page and lubrication quote.",
        )
        assert approved.workflow_status == "approved_for_outreach"
        assert approved.human_decision == "approved"
        assert approved.reviewed_by == "Asha"
        assert approved.reviewed_at
        assert store.get_company(company.company_name).human_decision == "approved"

        store.export_csv(approved_path, workflow_statuses=("approved_for_outreach",))
        approved_rows = _read_csv_rows(approved_path)
        assert [row["company_name"] for row in approved_rows] == [company.company_name]
        assert approved_rows[0]["human_decision"] == "approved"

        queue_path = tmp_path / "queue.csv"
        store.export_csv(queue_path, workflow_statuses=("ready_for_human",))
        assert _read_csv_rows(queue_path) == []

        # Re-crawl with identical evidence preserves prior human approval.
        same = assess_catalogue_fit(
            Company(
                company_name=company.company_name,
                source=company.source,
                website=company.website,
            ),
            pages,
        )
        assert same.evidence_fingerprint == approved.evidence_fingerprint
        store.upsert(same)
        persisted = store.get_company(company.company_name)
        assert persisted.workflow_status == "approved_for_outreach"
        assert persisted.human_decision == "approved"
        assert persisted.reviewed_by == "Asha"

        # Changed evidence invalidates the prior approval and re-enters review.
        changed_pages = [
            (
                pages[0][0],
                pages[0][1] + " An automatic lubrication system also serves the guideways.",
            )
        ]
        changed = assess_catalogue_fit(
            Company(
                company_name=company.company_name,
                source=company.source,
                website=company.website,
            ),
            changed_pages,
        )
        assert changed.qualification_status == "qualified"
        assert changed.workflow_status == "ready_for_human"
        assert changed.evidence_fingerprint != approved.evidence_fingerprint
        store.upsert(changed)
        invalidated = store.get_company(company.company_name)
        assert invalidated.workflow_status == "ready_for_human"
        assert invalidated.human_decision == ""
        assert invalidated.reviewed_by == ""
        store.export_csv(approved_path, workflow_statuses=("approved_for_outreach",))
        assert _read_csv_rows(approved_path) == []

        rejected = store.reject_lead(
            company.company_name, reviewer="Asha", notes="Not in target campaign."
        )
        assert rejected.workflow_status == "rejected"
        assert rejected.qualification_status == "rejected"
        assert "Rejected by human reviewer (Asha)" in rejected.qualification_reason

        store.export_csv(approved_path, workflow_statuses=("approved_for_outreach",))
        assert _read_csv_rows(approved_path) == []
        strict_path = tmp_path / "strict.csv"
        store.export_csv(strict_path, statuses=("qualified",))
        assert _read_csv_rows(strict_path) == []
        with pytest.raises(ValueError, match="Only verified evidence-backed candidates"):
            store.approve_lead(company.company_name, reviewer="Asha")

        history = store.review_history(company.company_name)
        assert [event["decision"] for event in history] == ["approved", "rejected"]

        # A human rejection persists for unchanged evidence on later crawls.
        same_changed = assess_catalogue_fit(
            Company(
                company_name=company.company_name,
                source=company.source,
                website=company.website,
            ),
            changed_pages,
        )
        assert same_changed.evidence_fingerprint == changed.evidence_fingerprint
        store.upsert(same_changed)
        still_rejected = store.get_company(company.company_name)
        assert still_rejected.workflow_status == "rejected"
        assert still_rejected.qualification_status == "rejected"
        assert still_rejected.human_decision == "rejected"
        assert len(store.review_history(company.company_name)) == 2
    finally:
        store.close()


def test_adjacent_approval_export_is_separate_from_strict_catalogue_export(tmp_path: Path) -> None:
    company = Company(
        company_name="Target Injection Machines",
        source="pmmai",
        website="https://target-injection.in/",
    )
    pages = [
        (
            "https://target-injection.in/products",
            "Target Injection Machines is a manufacturer of plastic injection moulding machines. "
            "The toggle and tie bars use an automatic centralized lubrication system.",
        )
    ]
    result = assess_catalogue_fit(company, pages)
    assert result.qualification_status == "qualified_adjacent"
    assert result.workflow_status == "ready_for_human"
    assert "adjacent" in result.catalogue_application
    store = LeadStore(tmp_path / "leads.sqlite")
    try:
        store.upsert(result)
        store.approve_lead("Target Injection Machines", reviewer="Ravi", notes="Adjacent fit accepted.")
        approved = store.get_company("Target Injection Machines")
        assert approved.workflow_status == "approved_for_outreach"
        assert approved.qualification_status == "qualified_adjacent"

        approved_path = tmp_path / "approved.csv"
        store.export_csv(approved_path, workflow_statuses=("approved_for_outreach",))
        rows = _read_csv_rows(approved_path)
        assert [row["company_name"] for row in rows] == ["Target Injection Machines"]
        assert rows[0]["qualification_status"] == "qualified_adjacent"

        strict_path = tmp_path / "strict.csv"
        store.export_csv(strict_path, statuses=("qualified",))
        assert _read_csv_rows(strict_path) == []
    finally:
        store.close()


def test_cli_review_mode_approves_and_rejects_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "leads.sqlite"
    output_dir = tmp_path / "out"
    company, pages = _qualified_sample()
    result = assess_catalogue_fit(company, pages)
    result.phones = "+919876543210"
    store = LeadStore(db_path)
    try:
        store.upsert(result)
    finally:
        store.close()

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "oem_lead_engine.cli",
            "--db",
            str(db_path),
            "--output-dir",
            str(output_dir),
            "--list-review-queue",
            "--approve-company",
            company.company_name,
            "--reviewer",
            "Asha",
            "--review-notes",
            "Evidence checked.",
        ],
    )
    args = parse_args()
    assert asyncio.run(run(args)) == 0

    approved_rows = _read_csv_rows(output_dir / "approved_outreach_leads.csv")
    assert [row["company_name"] for row in approved_rows] == [company.company_name]
    assert approved_rows[0]["reviewed_by"] == "Asha"

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "oem_lead_engine.cli",
            "--db",
            str(db_path),
            "--output-dir",
            str(output_dir),
            "--reject-company",
            company.company_name,
            "--reviewer",
            "Asha",
            "--review-notes",
            "Duplicate regional coverage.",
        ],
    )
    assert asyncio.run(run(parse_args())) == 0
    approved_rows = _read_csv_rows(output_dir / "approved_outreach_leads.csv")
    assert approved_rows == []
    store = LeadStore(db_path)
    try:
        rejected = store.get_company(company.company_name)
        assert rejected.workflow_status == "rejected"
        assert rejected.human_decision == "rejected"
        assert rejected.reviewed_by == "Asha"
    finally:
        store.close()


def test_injection_focus_classifies_component_specific_and_system_level_evidence() -> None:
    component_company, component_pages = _injection_sample()
    result = assess_catalogue_fit(component_company, component_pages)
    assert result.qualification_status == "qualified_adjacent"
    assert result.workflow_status == "ready_for_human"
    assert result.application_focus == INJECTION_MOULDING_FOCUS
    assert "adjacent" in result.catalogue_application
    assert "level=component_specific" in result.focus_evidence
    assert "toggle" in result.focus_evidence and "tie bars" in result.focus_evidence
    assert "centralized lubrication" in result.focus_evidence

    report = json.loads(result.verification_report)
    assert report["application_focus"] == INJECTION_MOULDING_FOCUS
    focus = report["injection_focus"]
    assert focus["focus"] == INJECTION_MOULDING_FOCUS
    assert focus["level"] == "component_specific"
    assert focus["matched_components"] == ["tie bars", "toggle"]
    assert focus["explicit_system_lubrication"] is True
    assert focus["source_url"] == component_pages[0][0]
    assert focus["evidence"] in result.focus_evidence

    component_claims = claims_from_json(result.evidence_claims)
    assert all(
        claim.status == "verified"
        for claim in component_claims
        if claim.claim_type in {"catalogue_application", "lubrication_evidence"}
    )

    system_company, system_pages = _injection_sample(
        company_name="System Level Machines Pvt Ltd",
        website="https://system-level-machines.in/",
        body="Each machine uses a one-shot lubrication system with progressive lubrication blocks.",
    )
    system_result = assess_catalogue_fit(system_company, system_pages)
    assert system_result.qualification_status == "qualified_adjacent"
    assert system_result.application_focus == INJECTION_MOULDING_FOCUS
    assert "level=system_level" in system_result.focus_evidence
    assert "one-shot lubrication" in system_result.focus_evidence
    system_focus = json.loads(system_result.verification_report)["injection_focus"]
    assert system_focus["level"] == "system_level"
    assert system_focus["matched_components"] == []
    assert system_focus["explicit_system_lubrication"] is True


def test_injection_component_fallback_requires_local_component_proximity() -> None:
    local_company, local_pages = _injection_sample(
        body="Toggle pins require grease during maintenance.",
    )
    local_result = assess_catalogue_fit(local_company, local_pages)
    assert local_result.qualification_status == "qualified_adjacent"
    assert local_result.application_focus == INJECTION_MOULDING_FOCUS
    assert "level=component_specific" in local_result.focus_evidence
    assert "toggle pins" in local_result.focus_evidence
    assert "explicit_system_lubrication=no" in local_result.focus_evidence
    local_focus = json.loads(local_result.verification_report)["injection_focus"]
    assert local_focus["matched_components"] == ["toggle pins"]
    assert local_focus["explicit_system_lubrication"] is False
    lube_claims = [
        claim
        for claim in claims_from_json(local_result.evidence_claims)
        if claim.claim_type == "lubrication_evidence"
    ]
    assert lube_claims
    assert all(claim.segment == "component_adjacent" for claim in lube_claims)

    filler = " ".join(["unrelated service note"] * 40)
    distant_company, distant_pages = _injection_sample(
        body=f"Toggle pins are greased during annual servicing. {filler} Grease is applied later.",
    )
    distant_result = assess_catalogue_fit(distant_company, distant_pages)
    assert distant_result.qualification_status == "review_required"
    assert distant_result.workflow_status == "review_required"
    assert distant_result.application_focus == ""
    assert distant_result.focus_evidence == ""
    distant_report = json.loads(distant_result.verification_report)
    assert distant_report["verifier_results"]["catalogue_fit_verifier"]["decision"] == "fail"
    assert distant_report["injection_focus"] is None

    non_injection_company = Company(
        company_name="Target Machine Tools Pvt Ltd",
        source="pmmai",
        website="https://target-machine-tools.in/",
    )
    non_injection = assess_catalogue_fit(
        non_injection_company,
        [
            (
                "https://target-machine-tools.in/products",
                "Target Machine Tools Pvt Ltd is a manufacturer of CNC machine tools. "
                "Toggle pins require grease.",
            )
        ],
    )
    assert non_injection.qualification_status == "review_required"
    assert non_injection.application_focus == ""


def test_injection_focused_exports_filter_and_gate_on_human_approval(tmp_path: Path) -> None:
    injection_company, injection_pages = _injection_sample()
    injection = assess_catalogue_fit(injection_company, injection_pages)
    injection.phones = "+919876543210"
    assert injection.application_focus == INJECTION_MOULDING_FOCUS

    normal_company, normal_pages = _qualified_sample()
    normal = assess_catalogue_fit(normal_company, normal_pages)
    normal.phones = "+919812345678"
    assert normal.application_focus == ""

    store = LeadStore(tmp_path / "leads.sqlite")
    try:
        store.upsert_many([injection, normal])

        focused_ready = tmp_path / "focused_ready.csv"
        store.export_csv(
            focused_ready,
            statuses=("qualified_adjacent",),
            workflow_statuses=("ready_for_human",),
            application_focus=INJECTION_MOULDING_FOCUS,
        )
        ready_rows = _read_csv_rows(focused_ready)
        assert [row["company_name"] for row in ready_rows] == [injection.company_name]
        assert ready_rows[0]["application_focus"] == INJECTION_MOULDING_FOCUS
        assert ready_rows[0]["focus_evidence"]

        focused_approved = tmp_path / "focused_approved.csv"
        store.export_csv(
            focused_approved,
            workflow_statuses=("approved_for_outreach",),
            application_focus=INJECTION_MOULDING_FOCUS,
        )
        assert _read_csv_rows(focused_approved) == []

        store.approve_lead(injection.company_name, reviewer="Asha", notes="Focused fit checked.")
        store.approve_lead(normal.company_name, reviewer="Asha", notes="General fit checked.")
        store.export_csv(
            focused_approved,
            workflow_statuses=("approved_for_outreach",),
            application_focus=INJECTION_MOULDING_FOCUS,
        )
        approved_rows = _read_csv_rows(focused_approved)
        assert [row["company_name"] for row in approved_rows] == [injection.company_name]
        assert all(row["company_name"] != normal.company_name for row in approved_rows)

        general_approved = tmp_path / "general_approved.csv"
        store.export_csv(general_approved, workflow_statuses=("approved_for_outreach",))
        assert {row["company_name"] for row in _read_csv_rows(general_approved)} == {
            injection.company_name,
            normal.company_name,
        }

        # A fresh non-injection assessment of the same company clears stale focus.
        reassessed = assess_catalogue_fit(
            Company(
                company_name=injection.company_name,
                source=injection.source,
                website=injection.website,
            ),
            [
                (
                    injection.website.rstrip("/") + "/products",
                    f"{injection.company_name} is a manufacturer of CNC machine tools. "
                    "Our machining centers use an automatic centralized lubrication system.",
                )
            ],
        )
        assert reassessed.qualification_status == "qualified"
        assert reassessed.application_focus == ""
        store.upsert(reassessed)
        cleared = store.get_company(injection.company_name)
        assert cleared.application_focus == ""
        assert cleared.focus_evidence == ""
    finally:
        store.close()


def test_store_backfills_focus_for_existing_adjacent_rows(tmp_path: Path) -> None:
    db_path = tmp_path / "leads.sqlite"
    company, pages = _injection_sample()
    result = assess_catalogue_fit(company, pages)
    store = LeadStore(db_path)
    try:
        store.upsert(result)
        store.connection.execute(
            "UPDATE leads SET application_focus = '', focus_evidence = ''"
        )
        store.connection.commit()
    finally:
        store.close()

    reopened = LeadStore(db_path)
    try:
        migrated = reopened.get_company(company.company_name)
        assert migrated is not None
        assert migrated.qualification_status == "qualified_adjacent"
        assert migrated.application_focus == INJECTION_MOULDING_FOCUS
    finally:
        reopened.close()


def test_cli_review_writes_dedicated_injection_moulding_exports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "leads.sqlite"
    output_dir = tmp_path / "out"

    approved_company, approved_pages = _injection_sample(
        company_name="Approved Injection Machines Pvt Ltd",
        website="https://approved-injection.in/",
    )
    approved = assess_catalogue_fit(approved_company, approved_pages)
    approved.phones = "+919876543210"

    pending_company, pending_pages = _injection_sample(
        company_name="Pending Injection Machines Pvt Ltd",
        website="https://pending-injection.in/",
        body="Toggle pins require grease during maintenance.",
    )
    pending = assess_catalogue_fit(pending_company, pending_pages)
    pending.phones = "+919876543211"

    normal_company, normal_pages = _qualified_sample()
    normal = assess_catalogue_fit(normal_company, normal_pages)
    normal.phones = "+919876543212"

    store = LeadStore(db_path)
    try:
        store.upsert_many([approved, pending, normal])
    finally:
        store.close()

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "oem_lead_engine.cli",
            "--db",
            str(db_path),
            "--output-dir",
            str(output_dir),
            "--list-review-queue",
            "--approve-company",
            approved.company_name,
            "--approve-company",
            normal.company_name,
            "--reviewer",
            "Asha",
            "--review-notes",
            "Focused evidence checked.",
        ],
    )
    assert asyncio.run(run(parse_args())) == 0

    focused_queue = _read_csv_rows(output_dir / "injection_moulding_review_queue.csv")
    assert [row["company_name"] for row in focused_queue] == [pending.company_name]
    assert focused_queue[0]["focus_evidence"]

    focused_leads = _read_csv_rows(output_dir / "injection_moulding_oem_leads.csv")
    assert {row["company_name"] for row in focused_leads} == {
        approved.company_name,
        pending.company_name,
    }
    assert all(row["application_focus"] == INJECTION_MOULDING_FOCUS for row in focused_leads)
    assert normal.company_name not in {row["company_name"] for row in focused_leads}

    focused_approved = _read_csv_rows(output_dir / "injection_moulding_approved_outreach.csv")
    assert [row["company_name"] for row in focused_approved] == [approved.company_name]
    assert focused_approved[0]["reviewed_by"] == "Asha"

    general_approved = _read_csv_rows(output_dir / "approved_outreach_leads.csv")
    assert {row["company_name"] for row in general_approved} == {
        approved.company_name,
        normal.company_name,
    }
    general_queue = _read_csv_rows(output_dir / "human_review_queue.csv")
    assert [row["company_name"] for row in general_queue] == [pending.company_name]
