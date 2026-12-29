from __future__ import annotations

from bs4 import BeautifulSoup

from ..config import PMMAI_DIRECTORY_URL
from ..decision_log import log_decision
from ..fetcher import PoliteFetcher
from ..models import Company
from .common import clean_text, evaluate_product_list, extract_emails, source_record


async def discover_pmmai(fetcher: PoliteFetcher) -> list[Company]:
    response = await fetcher.get(PMMAI_DIRECTORY_URL)
    if response is None:
        return []
    return parse_pmmai_html(response.text)


def parse_pmmai_html(html: str) -> list[Company]:
    soup = BeautifulSoup(html, "html.parser")
    companies: list[Company] = []

    for table in soup.select("table"):
        headers = [clean_text(cell.get_text(" ", strip=True)).casefold() for cell in table.select("thead th")]
        if not headers:
            headers = [
                clean_text(cell.get_text(" ", strip=True)).casefold()
                for cell in table.select("tr:first-child th, tr:first-child td")
            ]
        if not any("name of member" in header or header == "name" for header in headers):
            continue
        if not any("product" in header for header in headers):
            continue
        name_idx = next(
            i for i, header in enumerate(headers) if "name of member" in header or header == "name"
        )
        person_idx = next((i for i, header in enumerate(headers) if "concerned person" in header), -1)
        email_idx = next((i for i, header in enumerate(headers) if "email" in header), -1)
        product_idx = next(i for i, header in enumerate(headers) if "product" in header)

        rows = table.select("tbody tr")
        if not rows:
            all_rows = table.select("tr")
            rows = all_rows[1:] if len(all_rows) > 1 else []

        for row in rows:
            cells = row.find_all("td", recursive=False)
            if len(cells) <= max(name_idx, product_idx):
                continue
            name = clean_text(cells[name_idx].get_text(" ", strip=True))
            product = clean_text(cells[product_idx].get_text(" ", strip=True))
            if not name:
                continue
            kept, reason = evaluate_product_list(product, company_context=name)
            log_decision(
                stage="pmmai_parse",
                company_name=name,
                source="pmmai",
                decision="keep" if kept else "drop",
                reason=reason,
                evidence_url=PMMAI_DIRECTORY_URL,
            )
            if not kept:
                continue
            email_cell = cells[email_idx] if 0 <= email_idx < len(cells) else row
            person = (
                clean_text(cells[person_idx].get_text(" ", strip=True))
                if 0 <= person_idx < len(cells)
                else ""
            )
            companies.append(
                source_record(
                    company_name=name,
                    source="pmmai",
                    product=product,
                    contact_person=person,
                    emails=extract_emails(email_cell),
                    source_url=PMMAI_DIRECTORY_URL,
                    evidence="PMMAI member-directory product field matched injection-moulding machine",
                )
            )
    return companies
