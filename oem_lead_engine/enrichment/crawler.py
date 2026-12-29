from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from ..catalogue import assess_catalogue_fit
from ..config import (
    MAX_CRAWL_PAGES,
    MAX_PDF_BYTES,
    MAX_PDFS_PER_SITE,
    MAX_HTML_BYTES,
)
from ..decision_log import log_decision
from ..fetcher import PoliteFetcher
from ..models import Company
from ..scrapers.common import _IMM_EXPLICIT_RE, _OWN_MFG_RE, DEALER_TRADER_RE, merge_unique
from ..text_processing import extract_html_text, extract_pdf_text
from .contacts import extract_contact_data

PAGE_PRIORITY = (
    "contact",
    "enquiry",
    "inquiry",
    "reach",
    "about",
    "product",
    "machine",
    "series",
    "spec",
    "specification",
    "technical",
    "download",
    "brochure",
    "catalog",
    "catalogue",
)
SKIP_PATH = re.compile(r"/(?:login|cart|checkout|privacy|terms|blog|news|careers)(?:/|$)", re.I)
INTERNAL_SUFFIXES = (".pdf", ".jpg", ".jpeg", ".png", ".webp", ".zip")


def _normalize_url(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path or "/"
    return urlunsplit((parts.scheme, parts.netloc, path.rstrip("/") or "/", "", ""))


def _same_site(left: str, right: str) -> bool:
    left_host = (urlsplit(left).hostname or "").lower().removeprefix("www.")
    right_host = (urlsplit(right).hostname or "").lower().removeprefix("www.")
    return bool(left_host and right_host and left_host == right_host)


def _priority(url: str) -> tuple[int, str]:
    path = urlsplit(url).path.lower()
    for index, keyword in enumerate(PAGE_PRIORITY):
        if keyword in path:
            return index, path
    return len(PAGE_PRIORITY), path


def _extract_page(
    html: str,
    base_url: str,
) -> tuple[BeautifulSoup, str, list[str], list[str]]:
    soup = BeautifulSoup(html, "html.parser")
    text = extract_html_text(html, url=base_url)
    for element in soup(["script", "style", "noscript", "svg"]):
        if element.name == "script" and (element.get("type") or "").lower() == "application/ld+json":
            continue
        element.decompose()
    links: list[str] = []
    pdfs: list[str] = []
    for anchor in soup.select("a[href]"):
        target = urljoin(base_url, anchor.get("href", "").strip())
        parts = urlsplit(target)
        if parts.scheme not in {"http", "https"}:
            continue
        if not _same_site(base_url, target):
            continue
        if parts.path.lower().endswith(".pdf"):
            # Preserve query parameters: some brochure links are signed URLs.
            pdfs.append(urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, "")))
        elif not parts.path.lower().endswith(INTERNAL_SUFFIXES) and not SKIP_PATH.search(parts.path):
            links.append(_normalize_url(target))
    return soup, text, links, pdfs


def _pdf_text(content: bytes) -> str:
    return extract_pdf_text(content)


async def crawl_company(
    fetcher: PoliteFetcher,
    company: Company,
    *,
    max_pages: int = MAX_CRAWL_PAGES,
) -> Company:
    if not company.website:
        return assess_catalogue_fit(company, [])
    raw_site = company.website.strip()
    has_scheme = bool(urlsplit(raw_site).scheme)
    start_url = raw_site if has_scheme else f"https://{raw_site}"
    start_url = _normalize_url(start_url)

    # Fetch the homepage first so we follow real links (e.g. enquiry.html)
    # instead of burning requests on 400/404 guesses before the homepage.
    queue = [start_url]
    visited: set[str] = set()
    pdf_seen: set[str] = set()
    evidence: list[str] = []
    website_pages: list[tuple[str, str]] = []
    all_contacts: dict[str, set[str]] = {
        "emails": set(),
        "phones": set(),
        "whatsapp": set(),
        "contact_persons": set(),
    }
    pages_crawled = 0
    attempts = 0
    max_attempts = max_pages * 3
    tried_http_fallback = False

    while queue and pages_crawled < max_pages and attempts < max_attempts:
        if fetcher.is_rate_limited(start_url):
            break
        queue = sorted(dict.fromkeys(queue), key=_priority)
        current = queue.pop(0)
        if current in visited or not _same_site(start_url, current):
            continue
        visited.add(current)
        attempts += 1
        is_pdf_url = current.lower().endswith(".pdf")
        response = await fetcher.get(
            current,
            max_bytes=MAX_PDF_BYTES if is_pdf_url else MAX_HTML_BYTES,
        )
        if response is None:
            if (
                not has_scheme
                and not tried_http_fallback
                and pages_crawled == 0
                and current == start_url
                and start_url.startswith("https://")
            ):
                tried_http_fallback = True
                start_url = "http://" + start_url[len("https://") :]
                queue = [start_url]
            continue
        content_type = response.headers.get("content-type", "").lower()
        is_pdf_magic = response.content.lstrip()[:5] == b"%PDF-"
        if "pdf" in content_type or current.lower().endswith(".pdf") or is_pdf_magic:
            if len(pdf_seen) < MAX_PDFS_PER_SITE:
                pdf_seen.add(current)
                text = _pdf_text(response.content)
                contacts = extract_contact_data(BeautifulSoup("", "html.parser"), text)
                for key in all_contacts:
                    all_contacts[key].update(contacts[key])
                if text:
                    evidence.append(f"PDF: {current}")
                    website_pages.append((current, text))
            continue
        if content_type and "html" not in content_type and "xhtml" not in content_type:
            continue
        soup, text, links, pdfs = _extract_page(response.text, str(response.url))
        if not _same_site(start_url, str(response.url)):
            # Never treat a redirect to a directory or unrelated domain as
            # first-party company evidence.
            continue
        pages_crawled += 1
        website_pages.append((str(response.url), text))
        contacts = extract_contact_data(soup, text)
        for key in all_contacts:
            all_contacts[key].update(contacts[key])
        evidence.append(str(response.url))
        queue.extend(link for link in links if link not in visited)
        queue.extend(
            pdf for pdf in pdfs
            if pdf not in pdf_seen and len(pdf_seen) < MAX_PDFS_PER_SITE
        )

    company.emails = merge_unique(company.emails, sorted(all_contacts["emails"]))
    company.phones = merge_unique(company.phones, sorted(all_contacts["phones"]))
    company.whatsapp = merge_unique(company.whatsapp, sorted(all_contacts["whatsapp"]))
    company.contact_person = merge_unique(company.contact_person, sorted(all_contacts["contact_persons"]))
    company.evidence = merge_unique(company.evidence, evidence)
    company.crawled_at = datetime.now(UTC).isoformat(timespec="seconds")
    company = assess_catalogue_fit(company, website_pages)
    return verify_imm_manufacturer_on_website(company, website_pages)


_IMM_MACHINE_SPEC_RE = re.compile(
    r"\b(?:horizontal|vertical|servo|toggle|hydraulic|all[- ]electric|"
    r"injection\s+blow|plastic\s+injection)\s+"
    r"(?:injection\s+)?m[ou]lding\s+machines?\b",
    re.IGNORECASE,
)
_EXCLUSION_ONLY_RE = re.compile(
    r"\b(?:used\s+(?:injection|machine)|second\s+hand|refurbished|"
    r"job\s*work|contract\s+m[ou]lding|m[ou]lded\s+parts?\s+only|"
    r"repair(?:ing)?\s+service|machine\s+rental|spare\s+parts\s+only|"
    r"authori[sz]ed\s+(?:dealer|distributor)|sole\s+importer)\b",
    re.IGNORECASE,
)
_SPEC_MFG_SIGNAL_RE = re.compile(
    r"\b(?:manufactur\w*|oem|maker|builder|in-house|we\s+build|"
    r"our\s+(?:factory|plant|machines)|clamping\s+force|shot\s+weight)\b",
    re.IGNORECASE,
)


def verify_imm_manufacturer_on_website(
    company: Company,
    website_pages: list[tuple[str, str]],
) -> Company:
    """Verify first-party website evidence that the company manufactures new IMMs.

    Marks ``verification_status = 'confirmed'`` and saves ``oem_evidence`` +
    ``source_url`` only when clear first-party evidence is found; otherwise
    marks ``verification_status = 'review'``.
    """
    for page_url, page_text in website_pages:
        if not page_text:
            continue
        snippets = re.split(r"[\r\n]+|(?<=[.!?])\s+", page_text)
        page_has_mfg = bool(_OWN_MFG_RE.search(page_text) or _SPEC_MFG_SIGNAL_RE.search(page_text))
        for raw_snippet in snippets:
            snippet = " ".join(raw_snippet.split()).strip()
            if len(snippet) < 12:
                continue
            has_imm = bool(_IMM_EXPLICIT_RE.search(snippet) or _IMM_MACHINE_SPEC_RE.search(snippet))
            if not has_imm:
                continue
            if _EXCLUSION_ONLY_RE.search(snippet):
                continue
            if DEALER_TRADER_RE.search(snippet) and not _OWN_MFG_RE.search(snippet):
                continue
            snippet_has_mfg = bool(
                _OWN_MFG_RE.search(snippet) or _SPEC_MFG_SIGNAL_RE.search(snippet)
            )
            if snippet_has_mfg or page_has_mfg:
                quote = snippet[:260]
                company.verification_status = "confirmed"
                company.oem_evidence = quote
                company.source_url = page_url
                company.evidence = merge_unique(company.evidence, [f"confirmed_imm_oem: {page_url}"])
                log_decision(
                    stage="website_verify",
                    company_name=company.company_name,
                    source=company.source,
                    decision="keep",
                    reason=f"confirmed_imm_manufacturer: {quote[:120]}",
                    evidence_url=page_url,
                )
                return company

    company.verification_status = "review"
    log_decision(
        stage="website_verify",
        company_name=company.company_name,
        source=company.source,
        decision="drop" if company.qualification_status == "rejected" else "keep",
        reason="review_required_no_clear_imm_manufacturing_evidence",
        evidence_url=company.website or company.source_url,
    )
    return company


async def crawl_many(
    fetcher: PoliteFetcher,
    companies: list[Company],
    *,
    concurrency: int = 2,
) -> list[Company]:
    semaphore = asyncio.Semaphore(concurrency)

    async def _crawl(company: Company) -> Company:
        async with semaphore:
            try:
                return await crawl_company(fetcher, company)
            except Exception as error:
                company.evidence = "; ".join(
                    filter(None, [company.evidence, f"crawl error: {type(error).__name__}"])
                )
                company.qualification_status = "unverified"
                company.qualification_reason = f"Crawl failed: {type(error).__name__}"
                return company

    return await asyncio.gather(*(_crawl(company) for company in companies))
