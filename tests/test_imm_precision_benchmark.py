from __future__ import annotations

import csv
from pathlib import Path

from oem_lead_engine.decision_log import DecisionLogger
from oem_lead_engine.enrichment.crawler import verify_imm_manufacturer_on_website
from oem_lead_engine.enrichment.website_search import build_website_queries
from oem_lead_engine.models import Company
from oem_lead_engine.scrapers.common import evaluate_product_list, is_machine_oem_candidate

# Real-listing style benchmark dataset covering PMMAI, IndiaMART, and Google Maps patterns.
# Tuple: (company_name, product_or_listing, should_keep_as_imm_oem, category_label)
BENCHMARK_LISTINGS: list[tuple[str, str, bool, str]] = [
    # True IMM Manufacturers (MUST KEEP)
    (
        "Electronica Plastic Machines Ltd.",
        "Horizontal Toggle & Servo Injection Moulding Machines",
        True,
        "imm_horizontal_toggle_servo",
    ),
    (
        "Swift Auxi Technik Pvt. Ltd.",
        "Vertical Injection Moulding Machine, Double Slider Insert Moulding Machine",
        True,
        "imm_vertical",
    ),
    (
        "Shibaura Machine India Pvt. Ltd.",
        "All-Electric & Servo Hydraulic Injection Molding Machine",
        True,
        "imm_servo_us_spelling",
    ),
    (
        "Windsor Machines Ltd.",
        "Toggle Injection Moulding Machine; Two Platen Injection Moulding Machine",
        True,
        "imm_toggle",
    ),
    (
        "Ferromatik Milacron India Pvt. Ltd.",
        "Injection Blow Moulding Machine & High Speed Injection Moulding Machine",
        True,
        "imm_injection_blow",
    ),
    (
        "S.S. Mechanical Engineers Pvt. Ltd.",
        "Plastic Injection Moulding Machine, Hopper Dryer, Auto Loader, Screw & Barrel",
        True,
        "imm_multi_product_with_aux_and_spares",
    ),
    (
        "Prasad Machinery Pvt. Ltd.",
        "Vertical Injection Molding Machine, Chiller, Granulator, Plastic Moulds",
        True,
        "imm_multi_product_with_moulds_and_aux",
    ),
    (
        "Nisarg Engineering Works",
        "Servo Plastic Injection Moulding Machine | Manufacturer",
        True,
        "imm_servo_manufacturer",
    ),
    # Non-IMM / Dealers / Parts / Auxiliaries / Moulds / Job-work / Used (MUST DROP)
    (
        "Apex Machinery Traders",
        "Authorized Dealer & Distributor of Injection Moulding Machines",
        False,
        "dealer_distributor",
    ),
    (
        "Global Plast Imports LLP",
        "Importer and Trader of Chinese Injection Molding Machines",
        False,
        "importer_trader",
    ),
    (
        "Shree Sai Used Machinery",
        "Used & Refurbished Plastic Injection Moulding Machine Seller",
        False,
        "used_refurbished",
    ),
    (
        "Bimetallic Screw Barrel Industries",
        "Nitrided Screw, Barrel, Nozzle & Heater Band for Injection Moulding Machine",
        False,
        "spare_parts_screw_barrel_nozzle",
    ),
    (
        "CoolTech Auxiliaries Pvt. Ltd.",
        "Hopper Dryer, Auto Loader, Industrial Chiller & Granulator for Injection Moulding",
        False,
        "auxiliary_equipment",
    ),
    (
        "Precision Die & Moulds",
        "Plastic Injection Mould Maker & Custom Die Manufacturer",
        False,
        "mould_die_maker",
    ),
    (
        "Kaveri Polymer Products",
        "Injection Moulded Plastic Parts & Custom Job Work Services",
        False,
        "moulded_parts_job_work",
    ),
    (
        "Metro Hydraulic Repairs",
        "Injection Moulding Machine Repair, Retrofitting & Rental Service",
        False,
        "repair_rental",
    ),
    (
        "Bharat Paper & CNC Works",
        "Paper Cutting Machine, CNC Turning Lathe & VMC Machining Center",
        False,
        "non_imm_paper_cnc_vmc",
    ),
]


def test_benchmark_zero_false_positives_and_zero_missed_manufacturers() -> None:
    false_positives: list[str] = []
    missed: list[str] = []

    for name, listing, expected_keep, label in BENCHMARK_LISTINGS:
        predicted, reason = evaluate_product_list(listing, company_context=name)
        if predicted and not expected_keep:
            false_positives.append(f"{name} [{label}]: {reason}")
        elif not predicted and expected_keep:
            missed.append(f"{name} [{label}]: {reason}")

    assert not false_positives, f"False positives: {false_positives}"
    assert not missed, f"Missed manufacturers: {missed}"


def test_multi_product_company_not_rejected_for_one_unrelated_product() -> None:
    product = "Paper Cutting Machine; Hopper Dryer; Horizontal Servo Injection Moulding Machine"
    kept, reason = evaluate_product_list(product, company_context="Nisarg Engineering")
    assert kept is True, f"Expected multi-product OEM to be kept, got drop: {reason}"
    assert is_machine_oem_candidate(product) is True


def test_website_verification_confirmed_vs_review_and_evidence_saved() -> None:
    oem = Company(company_name="Swift Auxi Technik Pvt. Ltd.", source="pmmai", website="https://www.swiftauxi.com/")
    pages_confirmed = [
        (
            "https://www.swiftauxi.com/machines",
            "We are an Indian OEM manufacturing vertical injection moulding machines and toggle servo systems in-house.",
        )
    ]
    verified = verify_imm_manufacturer_on_website(oem, pages_confirmed)
    assert verified.verification_status == "confirmed"
    assert "vertical injection moulding machines" in verified.oem_evidence.lower()
    assert verified.source_url == "https://www.swiftauxi.com/machines"

    dealer = Company(company_name="Apex Machinery Traders", source="indiamart_biz10", website="https://www.apextraders.in/")
    pages_dealer = [
        (
            "https://www.apextraders.in/about",
            "Apex Machinery Traders is an authorized dealer and importer of injection moulding machines.",
        )
    ]
    reviewed = verify_imm_manufacturer_on_website(dealer, pages_dealer)
    assert reviewed.verification_status == "review"


def test_website_search_queries_cover_both_moulding_and_molding_spellings() -> None:
    queries = build_website_queries(Company(company_name="Electronica", city="Pune", source="pmmai"))
    joined = " ".join(queries).lower()
    assert '"injection moulding machine manufacturer"' in joined
    assert '"injection molding machine manufacturer"' in joined


def test_decision_logger_exports_pipeline_decisions_csv(tmp_path: Path) -> None:
    dlog = DecisionLogger()
    dlog.record(
        stage="indiamart_parse",
        company_name="Apex Machinery Traders",
        source="indiamart_biz10",
        decision="drop",
        reason="dealer_or_trader_without_own_manufacturing",
        evidence_url="https://dir.indiamart.com/pune/injection-molding-machines.html?biz=10",
    )
    out = dlog.export_csv(tmp_path / "pipeline_decisions.csv")
    with out.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["decision"] == "drop"
    assert rows[0]["company_name"] == "Apex Machinery Traders"


def test_strict_exclusions_and_dialer_unconfirmed_gate(tmp_path: Path) -> None:
    from oem_lead_engine.storage import LeadStore

    for bad_listing in (
        "Machinery Store & Wholesale Injection Moulding Machine",
        "Hot Runner System, Tie Bar & Ejector Pin for Injection Moulding",
        "Extrusion Blow Moulding Machine Manufacturer",
    ):
        kept, _ = evaluate_product_list(bad_listing, company_context="Generic Co")
        assert kept is False, f"Expected strict exclusion for: {bad_listing}"

    store = LeadStore(tmp_path / "leads.sqlite")
    try:
        store.upsert_many(
            [
                Company(
                    company_name="Confirmed IMM OEM",
                    source="gmaps",
                    product="Manufacturer",
                    phones="+919876543210",
                    website="https://confirmed-imm.in",
                    crawled_at="2026-12-29T10:00:00+00:00",
                    verification_status="confirmed",
                    oem_evidence="We manufacture horizontal servo injection moulding machines.",
                ),
                Company(
                    company_name="Unconfirmed Generic Shop",
                    source="gmaps",
                    product="Manufacturer",
                    phones="+919876543211",
                    website="https://generic-shop.in",
                    crawled_at="2026-12-29T10:00:00+00:00",
                    verification_status="review",
                    oem_evidence="",
                ),
            ]
        )
        dialer_csv = store.export_dialer_csv(tmp_path / "dialer.csv")
        with dialer_csv.open("r", encoding="utf-8-sig", newline="") as handle:
            names = [row["Name"] for row in csv.DictReader(handle)]
        assert names == ["Confirmed IMM OEM"]
    finally:
        store.close()


def test_gmaps_oem_category_with_website_does_not_raise_unbound_error(tmp_path: Path) -> None:
    from oem_lead_engine.scrapers.gmaps import parse_gmaps_csv

    csv_file = tmp_path / "results_shard_1.csv"
    with csv_file.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["title", "category", "descriptions", "about", "phone", "emails", "website", "address", "complete_address", "owner", "link"],
        )
        writer.writeheader()
        writer.writerow(
            {
                "title": "Apex Hydraulics Pvt Ltd",
                "category": "Industrial equipment supplier",
                "descriptions": "",
                "about": "",
                "phone": "+91 9876543210",
                "emails": "info@apexhydraulics.in",
                "website": "https://apexhydraulics.in",
                "address": "Ahmedabad, Gujarat",
                "complete_address": "",
                "owner": "",
                "link": "https://maps.google.com/?cid=1",
            }
        )
    parsed = parse_gmaps_csv(csv_file)
    assert len(parsed) == 1
    assert parsed[0].company_name == "Apex Hydraulics Pvt Ltd"
    assert parsed[0].website == "https://apexhydraulics.in"
