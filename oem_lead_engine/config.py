from __future__ import annotations

import os

PMMAI_DIRECTORY_URL = "https://pmmai.org/member-directory.html"
INDIAMART_URL_TEMPLATE = (
    "https://dir.indiamart.com/{city}/injection-molding-machines.html?biz=10"
)
DEFAULT_CITIES = (
    "impcat",
    "ahmedabad",
    "surat",
    "vadodara",
    "rajkot",
    "vapi",
    "ankleshwar",
    "bharuch",
    "jamnagar",
    "bhavnagar",
    "gandhinagar",
    "mehsana",
    "morbi",
    "mumbai",
    "pune",
    "thane",
    "vasai",
    "navi-mumbai",
    "nashik",
    "aurangabad",
    "nagpur",
    "kolhapur",
    "satara",
    "chakan",
    "bhiwandi",
    "palghar",
    "delhi",
    "noida",
    "greater-noida",
    "ghaziabad",
    "faridabad",
    "gurgaon",
    "manesar",
    "sonipat",
    "panipat",
    "bahadurgarh",
    "bhiwadi",
    "jaipur",
    "jodhpur",
    "udaipur",
    "kota",
    "lucknow",
    "kanpur",
    "agra",
    "meerut",
    "chennai",
    "coimbatore",
    "hosur",
    "madurai",
    "tiruchirappalli",
    "salem",
    "erode",
    "bengaluru",
    "mysuru",
    "hubballi",
    "belagavi",
    "hyderabad",
    "secunderabad",
    "visakhapatnam",
    "vijayawada",
    "kochi",
    "thrissur",
    "indore",
    "bhopal",
    "dewas",
    "pithampur",
    "raipur",
    "kolkata",
    "howrah",
    "bhubaneswar",
    "cuttack",
    "jamshedpur",
    "ranchi",
    "patna",
    "chandigarh",
    "ludhiana",
    "jalandhar",
    "amritsar",
    "mohali",
    "baddi",
    "haridwar",
    "rudrapur",
    "goa",
)
USER_AGENT = os.getenv(
    "OEM_LEAD_USER_AGENT",
    "OEMLeadStarter/0.1 (+https://github.com/; public-directory research)",
)
REQUEST_TIMEOUT = 25.0
PER_HOST_DELAY_SECONDS = 1.25
MAX_HTML_BYTES = 4_000_000
MAX_PDF_BYTES = 8_000_000
MAX_PDF_PAGES = 4
MAX_CSV_BYTES = 2_000_000
MAX_CRAWL_PAGES = 5
MAX_PDFS_PER_SITE = 2
PLASTIVISION_EXHIBITORS_PAGE = "https://www.plastivision.org/exhibitorsList.php"
PLASTIVISION_EXHIBITORS_URL = "https://www.plastivision.org/Name-of-Exhibitors-2027.csv"

