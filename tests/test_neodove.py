import httpx

from oem_lead_engine.integrations.neodove import build_neodove_payloads, push_to_neodove


def test_build_neodove_payloads_dedupes_caps_and_orders() -> None:
    leads = [
        {
            "company_name": "Milacron India",
            "product": "Injection Moulding Machine",
            "phones": "+919825011111",
            "emails": "info@milacron.com",
            "qualification_status": "unverified",
            "workflow_status": "unverified",
        },
        {
            "company_name": "Alpha Machines",
            "product": "Plastic Injection Moulding Machine",
            "phones": "+919825022222; +919825033333; +919825044444",
            "emails": "sales@alpha.in",
            "city": "Ahmedabad",
            "qualification_status": "unverified",
            "workflow_status": "unverified",
        },
        {
            "company_name": "Alpha Duplicate",
            "product": "Injection Moulding Machine",
            "phones": "+919825055555",
            "emails": "sales@alpha.in",
            "qualification_status": "unverified",
            "workflow_status": "unverified",
        },
        {
            "company_name": "CNC VMC Works",
            "product": "CNC VMC Machine Manufacturer",
            "phones": "+919825077777",
            "qualification_status": "unverified",
            "workflow_status": "unverified",
        },
        {
            "company_name": "Done Co",
            "product": "Injection Moulding Machine",
            "phones": "+919825066666",
            "workflow_status": "done",
        },
    ]
    payloads = build_neodove_payloads(leads, max_phones_per_company=2)
    assert len(payloads) == 3
    assert payloads[0]["Name"] == "Alpha Machines"
    assert payloads[0]["Mobile"] == 9825022222
    assert payloads[1]["Name"] == "Alpha Machines"
    assert payloads[2]["Name"] == "Milacron India"


def test_push_to_neodove_posts_raw_json() -> None:
    captured: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.content)
        return httpx.Response(200, json={"status": "ok"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = push_to_neodove(
        "https://api.neodove.com/custom/test-endpoint",
        [{"Name": "Alpha Machines", "Mobile": 9825022222, "Email": "sales@alpha.in"}],
        client=client,
    )
    assert res["pushed"] == 1
    assert res["failed"] == 0
    assert b'"Mobile":9825022222' in captured[0] or b'"Mobile": 9825022222' in captured[0]


def test_normalize_neodove_webhook_event() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("api_index", "api/index.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    event = mod._normalize_webhook_event(
        {
            "Name": "Sumitek Natraj",
            "Mobile": "9727327925",
            "stage": "Technical discussion",
            "assigned_to": "Rahul",
            "follow_up_date": "2026-12-26",
            "summary": "Agreed to receive catalogue",
        }
    )
    assert event["Name"] == "Sumitek Natraj"
    assert event["Phone"] == "+919727327925"
    assert event["Stage"] == "Technical discussion"
    assert event["Assigned To"] == "Rahul"
    assert event["Classification"] == "hot"
    assert "Technical discussion" in event["Last Call Summary"]
    assert "Rahul" in event["Last Call Summary"]

    dispose = mod._normalize_webhook_event(
        {
            "name": "Neodove",
            "mobile": "9509624540",
            "lead_status": "6",
            "call_connected": "false",
            "lead_stage_name": "Open",
            "event_name": "LEAD_DISPOSE",
        }
    )
    assert dispose["Stage"] == "Open"
    assert "Connected: false" in dispose["Last Call Summary"]

    tele = mod._normalize_teleagent_event(
        {
            "event": "call.completed",
            "lead": {
                "name": "Ravi Kumar",
                "phone": "9876543210",
                "email": "ravi@example.com",
                "company": "Acme Corp",
                "status": "interested",
                "classification": "hot",
                "lead_score": 82,
                "follow_up_date": "2026-07-15T14:30:00.000+05:30",
            },
            "call": {
                "status": "completed",
                "classification": "hot",
                "conversion_score": 82,
                "summary": "Lead expressed strong interest in the Pro plan.",
                "recording_url": "https://www.teleagentai.in/api/public/recordings/5678",
                "scoring_breakdown": {
                    "questions": [
                        {"question": "Does the company manufacture Injection Moulding Machines?", "detected_answer": "Yes"}
                    ]
                },
            },
        }
    )
    assert tele["Name"] == "Acme Corp"
    assert tele["Phone"] == "+919876543210"
    assert tele["Classification"] == "hot"
    assert tele["Q1: Does the company manufacture Injection Moulding Machines?"] == "Yes"
    assert "Score: 82" in tele["Last Call Summary"]
    assert "Recording: https://www.teleagentai.in/api/public/recordings/5678" in tele["Last Call Summary"]
