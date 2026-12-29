import asyncio
import gzip
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

from oem_lead_engine.cli import _dedupe
from oem_lead_engine.catalogue import assess_catalogue_fit
from oem_lead_engine.enrichment.contacts import extract_contact_data, normalize_indian_phone
from oem_lead_engine.fetcher import PoliteFetcher
from oem_lead_engine.models import Company
from oem_lead_engine.scrapers.common import is_machine_oem_candidate, valid_email
from oem_lead_engine.scrapers.indiamart import parse_indiamart_page
from oem_lead_engine.scrapers.pmmai import PMMAI_DIRECTORY_URL, parse_pmmai_html
from oem_lead_engine.storage import LeadStore


def test_machine_filter_targets_machine_not_part_moulding() -> None:
    assert is_machine_oem_candidate("Plastic Injection Moulding Machine")
    assert is_machine_oem_candidate("Injection-moulding machines - 84771000")
    assert is_machine_oem_candidate("VERTICAL INJECTION MOLDING MACHINERY")
    assert is_machine_oem_candidate("Vertical injection Moulding, Auxiliaries")
    assert not is_machine_oem_candidate("Custom plastic moulding job work")
    assert not is_machine_oem_candidate("FDM 3D printer and filament")
    assert not is_machine_oem_candidate("Used Injection Molding Machines")


def test_valid_email_rejects_assets_and_placeholders() -> None:
    assert valid_email("sales@target.in")
    assert not valid_email("icon@2x.png")
    assert not valid_email("noreply@example.com")
    assert not valid_email("test@indiamart.com")
    assert not valid_email("porto@domain.com")
    assert not valid_email("info@gmail.com")


def test_phone_normalization() -> None:
    assert normalize_indian_phone("+91 98765-43210") == "+919876543210"
    assert normalize_indian_phone("098765 43210") == "+919876543210"
    assert normalize_indian_phone("1234567890") == ""


def test_contact_extracts_mailto_phone_and_whatsapp() -> None:
    soup = BeautifulSoup(
        '<a href="mailto:sales@example.in">Email</a>'
        '<a href="tel:+91 98765 43210">Call</a>'
        '<a href="https://wa.me/919876543210">WhatsApp</a>'
        '<script type="application/ld+json">{"telephone": "022-28901234", "email": "info@example.in"}</script>',
        "html.parser",
    )
    contacts = extract_contact_data(soup, "Contact +91 98765 43210")
    assert "sales@example.in" in contacts["emails"]
    assert "info@example.in" in contacts["emails"]
    assert "+919876543210" in contacts["phones"]
    assert "+912228901234" in contacts["phones"]
    assert "+919876543210" in contacts["whatsapp"]


def test_contact_extracts_target_person_and_verified_phones() -> None:
    soup = BeautifulSoup(
        '<a href="tel:+91 98250 11223">Call</a>'
        '<script type="application/ld+json">{"founder": {"name": "Rajesh Patel", "jobTitle": "Managing Director"}}</script>',
        "html.parser",
    )
    contacts = extract_contact_data(
        soup,
        "Contact Person: Mr. Suresh Mehta. Fake: +91 9999999999. Office: 022-28901234.",
    )
    assert "+919825011223" in contacts["verified_phones"]
    assert "+919999999999" not in contacts["phones"]
    assert contacts["phones"][0] == "+919825011223"
    assert any("Rajesh Patel" in p for p in contacts["contact_persons"])
    assert any("Suresh Mehta" in p for p in contacts["contact_persons"])


def test_indiamart_card_parser_keeps_machine_listing() -> None:
    html = """
    <div class="ncui-card">
      <h2 class="ncui-product-title"><a>Injection Molding Machine 100 Ton</a></h2>
      <div class="ncui-company-name">Example Machinery Pvt Ltd</div>
    </div>
    <div class="ncui-card">
      <h2 class="ncui-product-title"><a>Custom Plastic Moulding Job Work</a></h2>
      <div class="ncui-company-name">Example Moulders</div>
    </div>
    """
    rows = parse_indiamart_page(
        html,
        "https://dir.indiamart.com/pune/injection-molding-machines.html?biz=10",
        "pune",
    )
    assert len(rows) == 1
    assert rows[0].company_name == "Example Machinery Pvt Ltd"
    assert rows[0].source_url.endswith("?biz=10")


def test_pmmai_parser_filters_product_and_extracts_public_email() -> None:
    html = """
    <table>
      <thead><tr>
        <th>S.No.</th><th>Name Of Member</th><th>Category</th>
        <th>Concerned Person</th><th>Contact Email Id</th><th>Product</th>
      </tr></thead>
      <tbody>
        <tr><td>1</td><td>Target Machines Pvt Ltd</td><td>Ordinary</td>
          <td>Jane Doe</td><td><a href="mailto:sales@target.in">sales@target.in</a></td>
          <td>Plastic Injection Moulding Machine</td></tr>
        <tr><td>2</td><td>Part Moulders</td><td>Ordinary</td>
          <td></td><td><a href="mailto:parts@example.in">parts@example.in</a></td>
          <td>Custom plastic moulding job work</td></tr>
      </tbody>
    </table>
    """
    companies = parse_pmmai_html(html)
    assert len(companies) == 1
    assert companies[0].company_name == "Target Machines Pvt Ltd"
    assert companies[0].emails == "sales@target.in"
    assert companies[0].contact_person == "Jane Doe"


def test_pmmai_source_is_configured() -> None:
    assert PMMAI_DIRECTORY_URL.endswith("/member-directory.html")


def test_catalogue_fit_requires_oem_application_and_lubrication_proof() -> None:
    company = Company(
        company_name="Target Machine Tools Pvt Ltd",
        source="pmmai",
        website="https://target-machine-tools.in/",
    )
    page = (
        "https://target-machine-tools.in/products",
        "Target Machine Tools Pvt Ltd is a manufacturer of CNC machine tools. "
        "Our machining centers use an automatic centralized lubrication system "
        "for bearings and guideways.",
    )
    result = assess_catalogue_fit(company, [page])
    assert result.qualification_status == "qualified"
    assert result.catalogue_application == "Machine tools"
    assert "manufacturer" in result.oem_evidence.casefold()
    assert "lubrication" in result.fit_evidence.casefold()


def test_injection_machine_without_lubrication_evidence_is_not_qualified() -> None:
    company = Company(
        company_name="Target Injection Machines",
        source="pmmai",
        website="https://target-injection.in/",
    )
    result = assess_catalogue_fit(
        company,
        [(
            "https://target-injection.in/products",
            "Target Injection Machines is a manufacturer of plastic injection moulding machines.",
        )],
    )
    assert result.qualification_status == "review_required"


def test_injection_machine_with_direct_lubrication_evidence_is_separate_adjacent_fit() -> None:
    company = Company(
        company_name="Target Injection Machines",
        source="pmmai",
        website="https://target-injection.in/",
    )
    result = assess_catalogue_fit(
        company,
        [(
            "https://target-injection.in/products",
            "Target Injection Machines is a manufacturer of plastic injection moulding "
            "machines. The toggle and tie bars use an automatic centralized lubrication system.",
        )],
    )
    assert result.qualification_status == "qualified_adjacent"
    assert "adjacent" in result.catalogue_application


def test_moulder_and_catalogue_supplier_are_not_prospects() -> None:
    moulder = Company(
        company_name="Target Plastics",
        source="pmmai",
        website="https://targetplastics.in/",
    )
    result = assess_catalogue_fit(
        moulder,
        [("https://targetplastics.in/", "Custom injection moulding services and job work.")],
    )
    assert result.qualification_status == "rejected"

    seller = Company(
        company_name="JainTech Hydrolub",
        source="pmmai",
        website="https://jaintechhydrolub.com/",
    )
    assert assess_catalogue_fit(seller, []).qualification_status == "rejected"


def test_indiamart_template7_card_extracts_city_and_direct_website() -> None:
    html = """
    <article class="template7-product-card">
      <h2>
        <a class="prdtitle template7-product-name"
           href="https://www.indiamart.com/proddetail/insert-123.html">
          Mild Steel Insert Injection Molding Machine, 100 Ton
        </a>
      </h2>
      <div class="template7-seller-info">
        <a class="template7-seller-name" href="https://www.samratengineers.in/">
          Samrat Engineers
        </a>
        <p class="seller-addr"><span itemprop="addressLocality">Ahmedabad</span></p>
      </div>
    </article>
    <article class="template7-product-card">
      <h2>
        <a class="prdtitle template7-product-name"
           href="https://www.indiamart.com/proddetail/cap-456.html">
          Cap Injection Moulding Machine
        </a>
      </h2>
      <div class="template7-seller-info">
        <a class="template7-seller-name" href="https://www.indiamart.com/hydroking-industries/">
          Hydroking Industries
        </a>
        <p class="seller-addr"><span itemprop="addressLocality">Vadodara</span></p>
      </div>
    </article>
    """
    rows = parse_indiamart_page(
        html,
        "https://dir.indiamart.com/ahmedabad/injection-molding-machines.html?biz=10",
        "ahmedabad",
    )
    assert len(rows) == 2
    assert rows[0].company_name == "Samrat Engineers"
    assert rows[0].city == "Ahmedabad"
    assert rows[0].website == "https://www.samratengineers.in/"
    assert rows[0].profile_url == ""

    assert rows[1].company_name == "Hydroking Industries"
    assert rows[1].city == "Vadodara"
    assert rows[1].website == ""
    assert rows[1].profile_url == "https://www.indiamart.com/hydroking-industries/"


def test_pmmai_parser_handles_plain_text_email_without_tbody() -> None:
    html = """
    <table>
      <tr>
        <th>Name Of Member</th><th>Product</th><th>Contact Email Id</th>
      </tr>
      <tr>
        <td>Alpha Machines</td>
        <td>Vertical injection Moulding</td>
        <td>sales@alphamachines.in</td>
      </tr>
    </table>
    """
    companies = parse_pmmai_html(html)
    assert len(companies) == 1
    assert companies[0].emails == "sales@alphamachines.in"


def test_fetcher_allows_404_robots_and_handles_gzip_response() -> None:
    payload = b"<html><body>Hello IndiaMART</body></html>"
    compressed = gzip.compress(payload)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404, text="Not Found")
        if request.url.path == "/page":
            return httpx.Response(
                200,
                headers={"Content-Encoding": "gzip", "Content-Type": "text/html"},
                content=compressed,
            )
        return httpx.Response(500)

    async def run_check() -> tuple[bool, str]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            fetcher = PoliteFetcher(client, delay_seconds=0.0)
            allowed = await fetcher.allowed("https://example.org/page")
            resp = await fetcher.get("https://example.org/page")
            return allowed, (resp.text if resp else "")

    allowed, text = asyncio.run(run_check())
    assert allowed is True
    assert "Hello IndiaMART" in text


def test_dedupe_and_lead_store_roundtrip(tmp_path: Path) -> None:
    c1 = Company(company_name="Acme Machines Pvt Ltd", source="pmmai", emails="a@acme.in")
    c2 = Company(company_name="Acme Machines Private Limited", source="indiamart_biz10", city="Pune")
    deduped = _dedupe([c1, c2])
    assert len(deduped) == 1
    assert deduped[0].source == "pmmai; indiamart_biz10"
    assert deduped[0].city == "Pune"

    store = LeadStore(tmp_path / "leads.sqlite")
    try:
        store.upsert_many(deduped)
        hydrated = store.hydrate_from_existing(
            [Company(company_name="Acme Machines Private Limited", source="pmmai")]
        )
        assert len(hydrated) == 1
        assert hydrated[0].emails == "a@acme.in"
        csv_path = tmp_path / "leads.csv"
        store.export_csv(csv_path)
        content = csv_path.read_text(encoding="utf-8-sig")
        assert "Acme Machines Pvt Ltd" in content
        assert "a@acme.in" in content

        # require_phone=True omits phone-less records from the exported CSV
        no_phone_csv = tmp_path / "leads_with_phone.csv"
        store.export_csv(no_phone_csv, require_phone=True)
        assert "Acme Machines Pvt Ltd" not in no_phone_csv.read_text(encoding="utf-8-sig")

        # export_dialer_csv caps at 2 direct mobiles, dedupes shared emails, and skips 68xx
        store.upsert_many(
            [
                Company(
                    company_name="Kashyap Industries",
                    source="gmaps",
                    product="Injection Moulding Machine",
                    phones="+919879504048; +919879504049; +919638990197",
                    emails="sales@mk5.in",
                ),
                Company(
                    company_name="MK5 Injection Moulding",
                    source="gmaps",
                    product="Injection Moulding Machine",
                    phones="+919879504048; +919879504049",
                    emails="sales@mk5.in",
                ),
                Company(
                    company_name="Paper Cutting Machine Co",
                    source="gmaps",
                    product="Paper Cutting Machine Manufacturer",
                    phones="+919825099887",
                ),
                Company(
                    company_name="Ved Machinery",
                    source="gmaps",
                    product="Injection Moulding Machine",
                    phones="+916877829388",
                ),
            ]
        )
        dialer_csv = tmp_path / "dialer_ready_leads.csv"
        store.export_dialer_csv(dialer_csv, max_phones_per_company=2)
        dialer_text = dialer_csv.read_text(encoding="utf-8-sig")
        assert "Kashyap Industries" in dialer_text
        assert "MK5 Injection Moulding" not in dialer_text
        assert "Paper Cutting Machine Co" not in dialer_text
        assert "+916877829388" not in dialer_text
        assert dialer_text.count("Kashyap Industries") == 2

        # mark_done excludes marked companies from future dialer & standard exports
        marked = store.mark_done(["Kashyap Industries"])
        assert marked == 1
        store.export_dialer_csv(dialer_csv, max_phones_per_company=2)
        assert "Kashyap Industries" not in dialer_csv.read_text(encoding="utf-8-sig")
    finally:
        store.close()


def test_gmaps_csv_parser_filters_oems_and_enriches_known_keys(tmp_path: Path) -> None:
    from oem_lead_engine.scrapers.gmaps import parse_gmaps_csv

    csv_file = tmp_path / "gmaps.csv"
    csv_file.write_text(
        "title,category,address,complete_address,website,phone,emails,owner,link\n"
        '"Swift Auxi Technik Pvt Ltd | Vertical Injection Molding",Manufacturer,"GIDC, Ahmedabad","{""city"": ""Ahmedabad""}",https://www.swiftauxi.com/,070468 57857,sales@swiftauxi.com,"{""name"": ""R. Patel""}",https://maps.google.com/?cid=1\n'
        '"Part Moulders Workshop",Plastic Injection Molding Workshop,"MIDC, Pune","{""city"": ""Pune""}",https://partmoulders.in/,098765 43210,info@partmoulders.in,,https://maps.google.com/?cid=2\n'
        '"Aayushi Machine Industries - Lathe Machine",Manufacturer,"Rajkot","{""city"": ""Rajkot""}",,093746 60438,,,https://maps.google.com/?cid=4\n'
        '"Known PMMAI Member",Mold maker,"Vasai","{""city"": ""Vasai""}",,098250 11223,,,https://maps.google.com/?cid=3\n',
        encoding="utf-8",
    )
    rows = parse_gmaps_csv(csv_file, known_keys={"known pmmai member"})
    names = [r.company_name for r in rows]
    assert "Swift Auxi Technik Pvt Ltd" in names
    assert "Known PMMAI Member" in names
    assert "Part Moulders Workshop" not in names
    assert "Aayushi Machine Industries - Lathe Machine" not in names
    swift = next(r for r in rows if r.company_name == "Swift Auxi Technik Pvt Ltd")
    assert swift.phones == "+917046857857"
    assert swift.city == "Ahmedabad"
    assert swift.contact_person == "R. Patel"
