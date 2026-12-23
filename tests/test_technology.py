import asyncio
import json
import sqlite3
import sys
from pathlib import Path

import httpx
import pytest

from oem_lead_engine import cli
from oem_lead_engine.catalogue import assess_catalogue_fit
from oem_lead_engine.entity_resolution import (
    dedupe_companies,
    legal_entity_key,
    normalize_name,
)
from oem_lead_engine.fetcher import PoliteFetcher
from oem_lead_engine.models import Company
from oem_lead_engine.scrapers.common import source_record
from oem_lead_engine.scrapers.tradeshows import (
    discover_plastivision,
    parse_csv_url_from_html,
    parse_plastivision_csv,
)
from oem_lead_engine.source_tiers import (
    ASSOCIATION_DIRECTORY,
    B2B_MARKETPLACE,
    DIRECT_SEARCH,
    GEO_CLUSTER,
    GOVERNMENT_TRADE_DATA,
    TRADE_SHOW,
    best_tier,
    tier_for_source,
)
from oem_lead_engine.storage import LeadStore
from oem_lead_engine.technical_specs import extract_technical_specs
from oem_lead_engine.text_processing import extract_html_text, extract_pdf_text, repair_text
from oem_lead_engine.validation import (
    DataValidationError,
    validate_export_record,
    validate_export_records,
)


def _make_pdf(text: str) -> bytes:
    def escape(value: str) -> str:
        return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    content = f"BT /F1 12 Tf 72 720 Td ({escape(text)}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length "
        + str(len(content)).encode()
        + b" >>\nstream\n"
        + content
        + b"\nendstream",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for index, body in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode())
        output.extend(body)
        output.extend(b"\nendobj\n")
    xref_at = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_at}\n%%EOF\n".encode()
    )
    return bytes(output)


def _qualified_result() -> Company:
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
    return assess_catalogue_fit(company, pages)


def _adjacent_result() -> Company:
    company = Company(
        company_name="Target Injection Machines",
        source="pmmai",
        website="https://target-injection.in/",
    )
    pages = [
        (
            "https://target-injection.in/products",
            "Target Injection Machines is a manufacturer of plastic injection moulding "
            "machines. The toggle and tie bars use an automatic centralized lubrication "
            "system. Clamping force 120 ton; screw diameter 40 mm.",
        )
    ]
    return assess_catalogue_fit(company, pages)


def test_text_extraction_repairs_text_cleans_html_and_reads_pdfs() -> None:
    assert repair_text("Acme\u00e2\u20ac\u2122s\u00a0machines \u200bwork") == "Acme's machines work"

    html = """
    <html><head><title>Acme</title><script>track()</script></head>
    <body>
      <nav>Home About Contact</nav>
      <main>
        <h1>Acme Machines</h1>
        <p>Acme Machines Pvt Ltd manufactures injection moulding machines.</p>
        <p>Every model uses an automatic centralised lubrication system.</p>
      </main>
      <footer>Copyright 2026 Acme</footer>
    </body></html>
    """
    text = extract_html_text(html, url="https://acme-machines.in/products")
    assert "Acme Machines Pvt Ltd manufactures injection moulding machines" in text
    assert "automatic centralised lubrication system" in text
    assert "Home About Contact" not in text
    assert "Copyright 2026" not in text

    sparse = "<html><body><p>Contact us: sales@acme-machines.in</p></body></html>"
    assert "sales@acme-machines.in" in extract_html_text(sparse)
    assert extract_html_text("") == ""

    pdf = _make_pdf("Acme Machines brochure: clamping force 120 ton.")
    assert "clamping force 120 ton" in extract_pdf_text(pdf)
    assert extract_pdf_text(b"not a pdf") == ""


def test_technical_specs_are_extracted_but_never_replace_qualification_proof() -> None:
    text = (
        "Model X: clamping force 120 Ton, tie bar spacing 370 x 370 mm, "
        "screw diameter 40 mm, shot weight 250 g, tonnage: 100 T, "
        "injection pressure 1500 bar, servo hydraulic toggle clamping."
    )
    specs = extract_technical_specs(text)
    assert specs["clamping_force"] == ["clamping force 120 Ton"]
    assert specs["tie_bar_spacing"] == ["tie bar spacing 370 x 370 mm"]
    assert specs["screw_diameter"] == ["screw diameter 40 mm"]
    assert specs["shot_weight"] == ["shot weight 250 g"]
    assert specs["tonnage"] == ["tonnage: 100 T"]
    assert specs["injection_pressure"] == ["injection pressure 1500 bar"]
    assert "servo hydraulic" in specs["machine_type"]
    assert "toggle clamping" in specs["machine_type"]
    assert extract_technical_specs("100 Ton Injection Moulding Machine") == {
        "tonnage": ["100 Ton Injection Moulding Machine"]
    }
    assert extract_technical_specs("An ordinary company profile without specs.") == {}

    company = Company(
        company_name="Target Injection Machines",
        source="pmmai",
        website="https://target-injection.in/",
    )
    no_lube = assess_catalogue_fit(
        company,
        [
            (
                "https://target-injection.in/products",
                "Target Injection Machines is a manufacturer of plastic injection moulding "
                "machines. Clamping force 120 ton and tie bar spacing 370 x 370 mm.",
            )
        ],
    )
    assert no_lube.qualification_status == "review_required"
    assert json.loads(no_lube.technical_specs)["clamping_force"] == ["Clamping force 120 ton"]
    assert json.loads(no_lube.verification_report)["technical_specs"]["clamping_force"]

    adjacent = _adjacent_result()
    assert adjacent.qualification_status == "qualified_adjacent"
    assert "clamping_force" in json.loads(adjacent.technical_specs)
    assert "screw_diameter" in json.loads(adjacent.technical_specs)
    assert "clamping_force" in json.loads(adjacent.verification_report)["technical_specs"]


def test_plastivision_csv_parser_filters_indian_machine_names_and_splits_booths() -> None:
    csv_text = (
        "Name Of Exhibitors ,Remark\n"
        '"Acme Injection Moulding Machines Pvt Ltd",INDIA\n'
        '"Bharat Extrusion Technik",INDIA\n'
        '"Shared Booths Machines Pvt Ltd / Alpha Plastic Machinery",INDIA\n'
        '"Shared Booths Machines Pvt Ltd / Acme Machine Spares",INDIA\n'
        '"Acme Injection Moulding Machines Pvt Ltd",India\n'
        '"Global Machinery Inc",USA\n'
        '"Acme Moulding Job Work",INDIA\n'
        '"Acme Machine Spares",INDIA\n'
        '"Polymer Compounds Pvt Ltd",INDIA\n'
    )
    rows = parse_plastivision_csv(csv_text)
    names = [row.company_name for row in rows]
    assert names == [
        "Acme Injection Moulding Machines Pvt Ltd",
        "Bharat Extrusion Technik",
        "Shared Booths Machines Pvt Ltd",
        "Alpha Plastic Machinery",
    ]
    assert all(row.source == "plastivision" for row in rows)
    assert all(row.source_tier == TRADE_SHOW for row in rows)
    assert all(row.qualification_status == "unverified" for row in rows)
    assert all(row.verification_status == "directory_match_review_required" for row in rows)
    assert all("unverified" in row.evidence for row in rows)
    assert all(row.emails == "" and row.phones == "" for row in rows)
    assert parse_plastivision_csv("") == []
    assert parse_plastivision_csv("Name Of Exhibitors ,Remark\n") == []


def test_plastivision_discovery_finds_linked_csv_with_polite_fetcher() -> None:
    page_html = """
    <html><script>
      const csvUrl = 'Name-of-Exhibitors-2027.csv';
      fetch(csvUrl);
    </script></html>
    """
    csv_text = (
        "Name Of Exhibitors ,Remark\n"
        '"Pune Injection Machines Pvt Ltd",INDIA\n'
        '"Unrelated Chemical Works",INDIA\n'
    )
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(404, text="Not Found")
        if request.url.path == "/exhibitorsList.php":
            return httpx.Response(200, headers={"Content-Type": "text/html"}, text=page_html)
        if request.url.path == "/Name-of-Exhibitors-2027.csv":
            return httpx.Response(200, headers={"Content-Type": "text/csv"}, text=csv_text)
        return httpx.Response(404)

    async def run_discovery() -> list[Company]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            fetcher = PoliteFetcher(client, delay_seconds=0.0)
            return await discover_plastivision(fetcher)

    rows = asyncio.run(run_discovery())
    assert [row.company_name for row in rows] == ["Pune Injection Machines Pvt Ltd"]
    assert rows[0].source_url == "https://www.plastivision.org/Name-of-Exhibitors-2027.csv"
    assert rows[0].source_tier == TRADE_SHOW
    assert "/exhibitorsList.php" in requested
    assert "/Name-of-Exhibitors-2027.csv" in requested
    assert parse_csv_url_from_html(page_html) == (
        "https://www.plastivision.org/Name-of-Exhibitors-2027.csv"
    )
    assert parse_csv_url_from_html("<html>no link</html>") == ""
    assert parse_csv_url_from_html("<script>const csvUrl = 'javascript:alert(1)';</script>") == ""


def test_source_tiers_map_variants_and_priority() -> None:
    assert tier_for_source("pmmai") == ASSOCIATION_DIRECTORY
    assert tier_for_source("indiamart_biz10") == B2B_MARKETPLACE
    assert tier_for_source("plastivision") == TRADE_SHOW
    assert tier_for_source("gmaps") == GEO_CLUSTER
    assert tier_for_source("mca") == GOVERNMENT_TRADE_DATA
    assert tier_for_source("direct_search") == DIRECT_SEARCH
    assert tier_for_source("pmmai; gmaps") == ASSOCIATION_DIRECTORY
    assert tier_for_source("gmaps; plastivision") == TRADE_SHOW
    assert tier_for_source("unknown_source") == ""
    assert best_tier("", "geo_cluster", "b2b_marketplace") == B2B_MARKETPLACE
    assert best_tier("", "") == ""
    assert source_record(company_name="Example", source="indiamart_biz10").source_tier == B2B_MARKETPLACE


def test_entity_resolution_is_conservative_and_requires_contact_corroboration() -> None:
    assert normalize_name("Acme Machines Pvt. Ltd.") == "acme machines"
    assert legal_entity_key("Acme Machines Corporation") == "acme machines"

    legal_variants = dedupe_companies(
        [
            Company(company_name="Acme Machines Pvt Ltd", source="pmmai"),
            Company(company_name="Acme Machines Corporation", source="plastivision"),
        ]
    )
    assert len(legal_variants) == 1
    assert legal_variants[0].source == "pmmai; plastivision"
    assert legal_variants[0].source_tier == ASSOCIATION_DIRECTORY

    punctuation = dedupe_companies(
        [
            Company(company_name="A.B. Engineering Works", source="pmmai"),
            Company(company_name="A B Engineering Works", source="gmaps"),
        ]
    )
    assert len(punctuation) == 1

    # Fuzzy names without shared first-party/contact evidence stay separate.
    names_only = dedupe_companies(
        [
            Company(company_name="Alpha Machines", source="pmmai"),
            Company(company_name="Alpha Machine", source="indiamart_biz10"),
        ]
    )
    assert {company.company_name for company in names_only} == {
        "Alpha Machines",
        "Alpha Machine",
    }

    # A shared free email domain is not company corroboration.
    free_mail = dedupe_companies(
        [
            Company(company_name="Alpha Machines", source="pmmai", emails="sales@gmail.com"),
            Company(company_name="Alpha Machine", source="indiamart_biz10", emails="other@gmail.com"),
        ]
    )
    assert len(free_mail) == 2

    # Different businesses sharing a website are not merged unless names are close.
    sibling_brands = dedupe_companies(
        [
            Company(company_name="Alpha Machines", source="pmmai", website="https://alpha.in"),
            Company(company_name="Alpha Automation", source="indiamart_biz10", website="https://alpha.in"),
        ]
    )
    assert len(sibling_brands) == 2

    # Shared corporate domain/website corroborates a close spelling variant.
    website_match = dedupe_companies(
        [
            Company(
                company_name="Acme Machines Pvt Ltd",
                source="pmmai",
                website="https://acme.in",
                technical_specs=json.dumps({"clamping_force": ["clamping force 120 ton"]}),
                source_tier=ASSOCIATION_DIRECTORY,
            ),
            Company(
                company_name="Acme Machine Private Limited",
                source="indiamart_biz10",
                website="https://www.acme.in/contact",
                technical_specs=json.dumps({"shot_weight": ["shot weight 250 g"]}),
            ),
        ]
    )
    assert len(website_match) == 1
    merged = website_match[0]
    assert merged.company_name == "Acme Machines Pvt Ltd"
    assert merged.source == "pmmai; indiamart_biz10"
    assert merged.source_tier == ASSOCIATION_DIRECTORY
    merged_specs = json.loads(merged.technical_specs)
    assert merged_specs["clamping_force"] == ["clamping force 120 ton"]
    assert merged_specs["shot_weight"] == ["shot weight 250 g"]

    # Shared corporate email domain and shared phone are also valid corroboration.
    email_match = dedupe_companies(
        [
            Company(company_name="Alpha Machines", source="pmmai", emails="sales@alpha.in"),
            Company(company_name="Alpha Machine", source="indiamart_biz10", emails="info@alpha.in"),
        ]
    )
    assert len(email_match) == 1
    phone_match = dedupe_companies(
        [
            Company(company_name="Beta Machines", source="pmmai", phones="+91 98765 43210"),
            Company(company_name="Beta Machine", source="indiamart_biz10", phones="+919876543210"),
        ]
    )
    assert len(phone_match) == 1


def test_export_validation_enforces_schema_and_store_fails_closed(tmp_path: Path) -> None:
    qualified = _qualified_result()
    assert validate_export_record(qualified.to_dict()) == []
    adjacent = _adjacent_result()
    assert validate_export_record(adjacent.to_dict()) == []

    base = {
        "company_name": "Acme Machines",
        "source": "pmmai",
        "qualification_status": "unverified",
        "workflow_status": "unverified",
        "emails": "sales@acme.in",
        "phones": "+919876543210",
    }
    assert validate_export_record(base) == []
    assert validate_export_record({**base, "company_name": ""})
    assert validate_export_record({**base, "source": ""})
    assert validate_export_record({**base, "emails": "not-an-email"})
    assert validate_export_record({**base, "phones": "9876543210"})
    assert validate_export_record({**base, "qualification_status": "bogus"})
    assert validate_export_record({**base, "workflow_status": "ready_for_human"})

    missing_claims = qualified.to_dict()
    missing_claims["evidence_claims"] = ""
    assert any("evidence_claims" in error for error in validate_export_record(missing_claims))

    bad_fingerprint = qualified.to_dict()
    bad_fingerprint["evidence_fingerprint"] = "short"
    assert any("evidence_fingerprint" in error for error in validate_export_record(bad_fingerprint))

    bad_workflow = qualified.to_dict()
    bad_workflow["workflow_status"] = "unverified"
    assert any("inconsistent workflow_status" in error for error in validate_export_record(bad_workflow))

    bad_approval = qualified.to_dict()
    bad_approval.update(
        {
            "workflow_status": "approved_for_outreach",
            "human_decision": "approved",
            "reviewed_by": "Asha",
            "reviewed_at": "",
        }
    )
    assert any("reviewed_at" in error for error in validate_export_record(bad_approval))

    missing_focus = adjacent.to_dict()
    missing_focus["focus_evidence"] = ""
    assert any("focus_evidence" in error for error in validate_export_record(missing_focus))

    with pytest.raises(DataValidationError, match="Export validation failed"):
        validate_export_records([base, {**base, "emails": "bad"}])

    store = LeadStore(tmp_path / "leads.sqlite")
    try:
        qualified.phones = "+919876543210"
        store.upsert(qualified)
        target = tmp_path / "all_candidates.csv"
        store.export_csv(target)
        assert target.exists()

        store.connection.execute(
            "UPDATE leads SET emails = 'corrupted-address' WHERE company_name = ?",
            (qualified.company_name,),
        )
        store.connection.commit()
        blocked = tmp_path / "blocked.csv"
        with pytest.raises(DataValidationError):
            store.export_csv(blocked)
        assert not blocked.exists()
    finally:
        store.close()


def test_store_and_web_migrate_legacy_database_and_backfill_source_tier(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE leads (
            company_key TEXT PRIMARY KEY,
            company_name TEXT NOT NULL,
            source TEXT DEFAULT '',
            city TEXT DEFAULT '',
            product TEXT DEFAULT '',
            contact_person TEXT DEFAULT '',
            emails TEXT DEFAULT '',
            phones TEXT DEFAULT '',
            whatsapp TEXT DEFAULT '',
            website TEXT DEFAULT '',
            source_url TEXT DEFAULT '',
            profile_url TEXT DEFAULT '',
            evidence TEXT DEFAULT '',
            verification_status TEXT DEFAULT 'review_required',
            crawled_at TEXT DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        INSERT INTO leads (company_key, company_name, source, emails, phones)
        VALUES (?, ?, ?, ?, ?)
        """,
        ("legacy machines", "Legacy Machines", "indiamart_biz10", "sales@legacy.in", "+919876543210"),
    )
    conn.commit()
    conn.close()

    store = LeadStore(db_path)
    try:
        migrated = store.get_company("Legacy Machines")
        assert migrated is not None
        assert migrated.source_tier == B2B_MARKETPLACE
        assert migrated.technical_specs == ""

        manual = Company(company_name="Manual Machines", source="gmaps")
        store.upsert(manual)
        stored_manual = store.get_company("Manual Machines")
        assert stored_manual is not None
        assert stored_manual.source_tier == GEO_CLUSTER
    finally:
        store.close()

    from oem_lead_engine.web import _load_leads

    leads = _load_leads(db_path)
    by_name = {row["company_name"]: row for row in leads}
    assert by_name["Legacy Machines"]["source_tier"] == B2B_MARKETPLACE
    assert "technical_specs" in by_name["Legacy Machines"]


def test_html_crawler_integrates_clean_extraction_pdf_and_technical_specs() -> None:
    from oem_lead_engine.enrichment.crawler import crawl_company

    html = """
    <html><head><title>Acme Machines</title><script>nav()</script></head>
    <body>
      <nav>Home About Products Contact</nav>
      <main>
        <h1>Acme Machines</h1>
        <p>Acme Machines Pvt Ltd is a manufacturer of plastic injection moulding machines.</p>
        <p>The toggle and tie bars use an automatic centralized lubrication system.</p>
        <p>Clamping force 120 ton; tie bar spacing 370 x 370 mm.</p>
        <a href="/brochure.pdf">Download brochure</a>
      </main>
      <footer>Copyright Acme Machines</footer>
    </body></html>
    """
    pdf = _make_pdf("Acme Machines brochure contact: exports@acme-machines.in")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404, text="Not Found")
        if request.url.path == "/":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text=html,
            )
        if request.url.path == "/brochure.pdf":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/pdf"},
                content=pdf,
            )
        return httpx.Response(404)

    async def run_crawl() -> Company:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            fetcher = PoliteFetcher(client, delay_seconds=0.0)
            return await crawl_company(
                fetcher,
                Company(
                    company_name="Acme Machines Pvt Ltd",
                    source="pmmai",
                    website="https://acme-machines.in/",
                ),
            )

    result = asyncio.run(run_crawl())
    assert result.qualification_status == "qualified_adjacent"
    assert result.application_focus == "injection_moulding"
    assert "centralized lubrication system" in result.fit_evidence
    assert "exports@acme-machines.in" in result.emails
    assert "PDF: https://acme-machines.in/brochure.pdf" in result.evidence
    assert "clamping_force" in json.loads(result.technical_specs)
    assert "tie_bar_spacing" in json.loads(result.technical_specs)
    assert json.loads(result.verification_report)["technical_specs"]["clamping_force"]


def test_cli_defaults_include_plastivision_and_dispatch_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "argv", ["oem_lead_engine.cli"])
    assert "plastivision" in cli.parse_args().sources

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "oem_lead_engine.cli",
            "--sources",
            "not-a-real-source",
            "--db",
            str(tmp_path / "leads.sqlite"),
            "--output-dir",
            str(tmp_path / "out"),
        ],
    )
    with pytest.raises(ValueError, match="Unknown sources"):
        asyncio.run(cli.run(cli.parse_args()))

    called: list[str] = []

    async def fake_discover_plastivision(fetcher: PoliteFetcher) -> list[Company]:
        called.append("plastivision")
        return [
            Company(
                company_name="Plastivision Machines Pvt Ltd",
                source="plastivision",
                source_tier=TRADE_SHOW,
            )
        ]

    async def fake_crawl_many(
        fetcher: PoliteFetcher,
        companies: list[Company],
        *,
        concurrency: int = 2,
    ) -> list[Company]:
        return companies

    monkeypatch.setattr(cli, "discover_plastivision", fake_discover_plastivision)
    monkeypatch.setattr(cli, "crawl_many", fake_crawl_many)
    db_path = tmp_path / "cli.sqlite"
    output_dir = tmp_path / "cli_out"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "oem_lead_engine.cli",
            "--sources",
            "plastivision",
            "--db",
            str(db_path),
            "--output-dir",
            str(output_dir),
        ],
    )
    assert asyncio.run(cli.run(cli.parse_args())) == 0
    assert called == ["plastivision"]
    assert (output_dir / "all_candidates.csv").exists()

    store = LeadStore(db_path)
    try:
        stored = store.get_company("Plastivision Machines Pvt Ltd")
        assert stored is not None
        assert stored.source == "plastivision"
        assert stored.source_tier == TRADE_SHOW
    finally:
        store.close()
