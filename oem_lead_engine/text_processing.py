from __future__ import annotations

import io
import re

import ftfy
import trafilatura
from bs4 import BeautifulSoup
from pypdf import PdfReader

from .config import MAX_PDF_PAGES

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200d\ufeff]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def repair_text(value: str) -> str:
    """Repair mojibake and normalize scraped text without changing wording."""
    if not value:
        return ""
    fixed = ftfy.fix_text(str(value))
    fixed = _ZERO_WIDTH_RE.sub(" ", fixed)
    fixed = _CONTROL_RE.sub(" ", fixed)
    fixed = fixed.replace("\u00a0", " ")
    return " ".join(fixed.split())


def _fallback_html_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "template"]):
        tag.decompose()
    text_parts = [
        text.strip()
        for text in soup.find_all(string=True)
        if text.strip()
    ]
    return repair_text(" ".join(text_parts))


def extract_html_text(html: str, *, url: str = "") -> str:
    """Extract the primary page text using trafilatura, with a safe fallback.

    The extracted text is what the deterministic evidence verifiers receive, so
    exact-quote checks remain anchored to the same cleaned text that was read.
    """
    if not html or not html.strip():
        return ""
    fixed_html = ftfy.fix_text(html)
    main_text = ""
    try:
        extracted = trafilatura.extract(
            fixed_html,
            url=url or None,
            include_comments=False,
            include_tables=True,
            include_formatting=False,
            include_images=False,
            include_links=False,
            favor_recall=True,
            output_format="txt",
        )
        main_text = repair_text(extracted or "")
    except Exception:
        main_text = ""
    if len(main_text) >= 20:
        return main_text
    fallback = _fallback_html_text(fixed_html)
    return fallback or main_text


def extract_pdf_text(content: bytes, *, max_pages: int = MAX_PDF_PAGES) -> str:
    """Extract cleaned text from the first readable PDF pages."""
    if not content:
        return ""
    try:
        reader = PdfReader(io.BytesIO(content), strict=False)
        pages = [
            repair_text(page.extract_text() or "")
            for page in reader.pages[: max(1, max_pages)]
        ]
    except Exception:
        return ""
    return repair_text(" ".join(page for page in pages if page))
