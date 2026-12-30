from __future__ import annotations

import asyncio
import json

import httpx

from oem_lead_engine.scrapers.apify_indiamart import (
    build_pan_india_apify_queries,
    discover_apify_indiamart,
    parse_apify_items,
    parse_apify_tokens,
)


def test_parse_apify_tokens_deduplicates_and_splits() -> None:
    tokens = parse_apify_tokens("apify_api_a, apify_api_b;\napify_api_a\napify_api_c")
    assert tokens == ["apify_api_a", "apify_api_b", "apify_api_c"]


def test_parse_apify_tokens_reads_numbered_env_keys(monkeypatch) -> None:
    monkeypatch.delenv("APIFY_TOKENS", raising=False)
    monkeypatch.delenv("APIFY_TOKEN", raising=False)
    monkeypatch.setenv("APIFY_API_KEY1", "tok_one")
    monkeypatch.setenv("APIFY_API_KEY2", "tok_two")
    monkeypatch.setenv("APIFY_API_KEY3", "tok_three")
    assert parse_apify_tokens() == ["tok_one", "tok_two", "tok_three"]


def test_parse_apify_items_filters_dealers_and_normalizes_phones() -> None:
    items = [
        {
            "companyName": "Swift Auxi Technik Pvt. Ltd.",
            "title": "Vertical Injection Moulding Machine",
            "category": "Industrial Machinery",
            "city": "Ahmedabad",
            "phone": "09876543210",
            "sellerUrl": "https://www.swiftauxi.com/",
            "url": "https://www.indiamart.com/proddetail/vertical-imm-1.html",
        },
        {
            "companyName": "Apex Machinery Traders",
            "title": "Authorized Dealer of Injection Moulding Machine",
            "category": "Industrial Machinery",
            "city": "Pune",
            "phone": "9876543211",
            "url": "https://www.indiamart.com/proddetail/dealer-2.html",
        },
    ]
    companies = parse_apify_items(items)
    assert len(companies) == 1
    assert companies[0].company_name == "Swift Auxi Technik Pvt. Ltd."
    assert companies[0].phones == "+919876543210"
    assert companies[0].website == "https://www.swiftauxi.com/"
    assert companies[0].source == "indiamart_apify"


def test_discover_apify_indiamart_fails_over_between_multiple_keys() -> None:
    seen_tokens: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        tok = request.url.params.get("token", "")
        seen_tokens.append(tok)
        if tok == "tok_1":
            return httpx.Response(402, json={"error": {"message": "Monthly usage hard limit exceeded"}})
        return httpx.Response(
            200,
            content=json.dumps(
                [
                    {
                        "companyName": "Nisarg Engineering Works",
                        "title": "Servo Injection Moulding Machine",
                        "category": "Industrial Machinery",
                        "city": "Ahmedabad",
                        "phone": "+91 9825012345",
                        "url": "https://www.indiamart.com/proddetail/nisarg-1.html",
                    }
                ]
            ).encode("utf-8"),
        )

    async def _run():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await discover_apify_indiamart(
                client,
                tokens=["tok_1", "tok_2"],
                queries=("injection moulding machine manufacturer",),
            )

    companies = asyncio.run(_run())
    assert seen_tokens == ["tok_1", "tok_2"]
    assert len(companies) == 1
    assert companies[0].company_name == "Nisarg Engineering Works"
    assert companies[0].phones == "+919825012345"


def test_build_pan_india_apify_queries_covers_cities_and_both_spellings() -> None:
    queries = build_pan_india_apify_queries()
    assert len(queries) >= 70
    assert "injection moulding machine manufacturer ahmedabad" in queries
    assert "injection molding machine manufacturer ahmedabad" in queries
    assert "injection moulding machine manufacturer coimbatore" in queries
