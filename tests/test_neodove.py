import httpx

from oem_lead_engine.integrations.neodove import build_neodove_payloads, push_to_neodove


def test_build_neodove_payloads_dedupes_caps_and_orders() -> None:
    leads = [
        {
            "company_name": "Milacron India",
            "phones": "+919825011111",
            "emails": "info@milacron.com",
            "qualification_status": "unverified",
            "workflow_status": "unverified",
        },
        {
            "company_name": "Alpha Machines",
            "phones": "+919825022222; +919825033333; +919825044444",
            "emails": "sales@alpha.in",
            "city": "Ahmedabad",
            "qualification_status": "unverified",
            "workflow_status": "unverified",
        },
        {
            "company_name": "Alpha Duplicate",
            "phones": "+919825055555",
            "emails": "sales@alpha.in",
            "qualification_status": "unverified",
            "workflow_status": "unverified",
        },
        {
            "company_name": "Done Co",
            "phones": "+919825066666",
            "workflow_status": "done",
        },
    ]
    payloads = build_neodove_payloads(leads, max_phones_per_company=2)
    assert len(payloads) == 3
    assert payloads[0]["name"] == "Alpha Machines"
    assert payloads[0]["mobile"] == "+919825022222"
    assert payloads[1]["name"] == "Alpha Machines"
    assert payloads[2]["name"] == "Milacron India"


def test_push_to_neodove_posts_raw_json() -> None:
    captured: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.content)
        return httpx.Response(200, json={"status": "ok"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = push_to_neodove(
        "https://api.neodove.com/custom/test-endpoint",
        [{"name": "Alpha Machines", "mobile": "+919825022222", "email": "sales@alpha.in"}],
        client=client,
    )
    assert res["pushed"] == 1
    assert res["failed"] == 0
    assert b'"mobile": "+919825022222"' in captured[0] or b'"mobile":"+919825022222"' in captured[0]
