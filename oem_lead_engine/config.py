from __future__ import annotations

import os

PMMAI_DIRECTORY_URL = "https://pmmai.org/member-directory.html"
INDIAMART_URL_TEMPLATE = (
    "https://dir.indiamart.com/{city}/injection-molding-machines.html?biz=10"
)
DEFAULT_CITIES = (
    "ahmedabad",
    "vasai",
    "thane",
    "pune",
    "vadodara",
    "faridabad",
    "noida",
    "chennai",
    "coimbatore",
    "bengaluru",
)
USER_AGENT = os.getenv(
    "OEM_LEAD_USER_AGENT",
    "OEMLeadStarter/0.1 (+https://github.com/; public-directory research)",
)
REQUEST_TIMEOUT = 25.0
PER_HOST_DELAY_SECONDS = 1.25
MAX_HTML_BYTES = 4_000_000
MAX_PDF_BYTES = 8_000_000
MAX_CRAWL_PAGES = 5
MAX_PDFS_PER_SITE = 2

