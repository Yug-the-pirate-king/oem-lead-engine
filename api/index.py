from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import os
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

_DOCS_INDEX = Path(__file__).resolve().parent.parent / "docs" / "index.html"


def _portal_secret() -> bytes:
    secret = os.getenv("OEM_PORTAL_SECRET") or os.getenv("OEM_GITHUB_TOKEN") or "oem-lead-engine-local-secret"
    return secret.encode("utf-8")


def _make_token(username: str) -> str:
    exp = int(time.time()) + 30 * 24 * 3600
    payload = f"{username}:{exp}"
    sig = hmac.new(_portal_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"


def _verify_token(token: str) -> bool:
    parts = (token or "").split(":")
    if len(parts) != 3:
        return False
    username, exp_str, sig = parts
    try:
        if int(exp_str) < int(time.time()):
            return False
    except ValueError:
        return False
    expected = hmac.new(_portal_secret(), f"{username}:{exp_str}".encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def _clean_excel_phone(val: str) -> str:
    s = (val or "").strip()
    if s.startswith('="') and s.endswith('"'):
        return s[2:-1]
    return s


_NEODOVE_HOT_STAGES = {
    "technical discussion",
    "quotation sent",
    "quotation follow up",
    "payment",
    "order delivered",
    "converted",
}
_NEODOVE_WARM_STAGES = {
    "right company target",
    "right person contact number",
    "right person name",
}
_NEODOVE_LOST_STAGES = {"lost"}


def _normalize_webhook_event(body: dict[str, object]) -> dict[str, str]:
    """Normalize an inbound NeoDove webhook payload (including NeoDove stages) into a CRM update record."""
    name = str(body.get("name") or body.get("Name") or body.get("company_name") or "").strip()
    mobile = str(body.get("mobile") or body.get("Mobile") or body.get("phone") or body.get("Phone") or "").strip()
    digits = "".join(ch for ch in mobile if ch.isdigit())
    if len(digits) >= 10:
        mobile = f"+91{digits[-10:]}"
    stage = str(
        body.get("lead_stage_name")
        or body.get("stage")
        or body.get("Stage")
        or body.get("stage_name")
        or body.get("lead_stage")
        or body.get("Lead Status")
        or body.get("lead_status")
        or ""
    ).strip()
    status = str(body.get("status") or body.get("Status") or body.get("disposition") or body.get("event_name") or "").strip()
    call_connected = str(body.get("call_connected") or "").strip()
    assigned_to = str(
        body.get("assigned_to")
        or body.get("lead_assigned_to")
        or body.get("agent_name")
        or body.get("owner")
        or ""
    ).strip()
    classification = str(body.get("classification") or body.get("Classification") or "").strip()
    stage_l = stage.lower()
    if not classification:
        if stage_l in _NEODOVE_HOT_STAGES:
            classification = "hot"
        elif stage_l in _NEODOVE_WARM_STAGES:
            classification = "warm"
        elif stage_l in _NEODOVE_LOST_STAGES:
            classification = "lost"

    lead_status = str(body.get("lead_status") or body.get("Lead Status") or "").strip()
    if not lead_status and stage_l in _NEODOVE_LOST_STAGES:
        lead_status = "not_interested"

    summary = str(
        body.get("summary")
        or body.get("Last Call Summary")
        or body.get("notes")
        or body.get("remarks")
        or ""
    ).strip()
    followup = str(
        body.get("follow_up_date")
        or body.get("followup_date")
        or body.get("follow_up")
        or body.get("Follow-up Date")
        or ""
    ).strip()
    q1 = str(body.get("q1") or body.get("Q1: Does the company manufacture Injection Moulding Machines?") or "").strip()
    if not q1 and (stage_l in _NEODOVE_HOT_STAGES or stage_l in _NEODOVE_WARM_STAGES):
        q1 = "Yes"

    parts = [
        p
        for p in [
            f"Stage: {stage}" if stage else "",
            f"Assigned: {assigned_to}" if assigned_to else "",
            f"Connected: {call_connected}" if call_connected else "",
            summary,
        ]
        if p
    ]
    return {
        "Name": name,
        "Phone": mobile,
        "Stage": stage,
        "Assigned To": assigned_to,
        "Status": status,
        "Lead Status": lead_status,
        "Classification": classification,
        "Last Call Summary": " · ".join(parts),
        "Follow-up Date": followup,
        "Q1: Does the company manufacture Injection Moulding Machines?": q1,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def _normalize_teleagent_event(body: dict[str, object]) -> dict[str, str]:
    """Normalize a TeleAgentAI call.completed webhook payload into a CRM update record."""
    lead = body.get("lead") if isinstance(body.get("lead"), dict) else {}
    call = body.get("call") if isinstance(body.get("call"), dict) else {}
    company = str(lead.get("company") or "").strip()
    person = str(lead.get("name") or "").strip()
    name = company or person
    mobile = str(lead.get("phone") or "").strip()
    digits = "".join(ch for ch in mobile if ch.isdigit())
    if len(digits) >= 10:
        mobile = f"+91{digits[-10:]}"
    email = str(lead.get("email") or "").strip().lower()
    lead_status = str(lead.get("status") or lead.get("status_raw") or "").strip()
    call_status = str(call.get("status") or body.get("event") or "").strip()
    classification = str(call.get("classification") or lead.get("classification") or "").strip().lower()
    score = call.get("conversion_score") or lead.get("lead_score") or ""
    summary = str(call.get("summary") or "").strip()
    recording = str(call.get("recording_url") or "").strip()
    followup = str(lead.get("follow_up_date") or "").strip()

    q1_answer = ""
    breakdown = call.get("scoring_breakdown") if isinstance(call.get("scoring_breakdown"), dict) else {}
    for q in breakdown.get("questions") or []:
        if isinstance(q, dict) and "injection" in str(q.get("question") or "").lower():
            q1_answer = str(q.get("detected_answer") or "").strip()
            break

    parts = [
        p
        for p in [
            f"TeleAgentAI [{classification or call_status}]" if (classification or call_status) else "",
            f"Score: {score}" if score != "" else "",
            f"Contact: {person}" if (person and company and person != company) else "",
            summary,
            f"Recording: {recording}" if recording else "",
        ]
        if p
    ]
    return {
        "Name": name,
        "Phone": mobile,
        "Email": email,
        "Status": call_status,
        "Lead Status": lead_status,
        "Classification": classification,
        "Last Call Summary": " · ".join(parts),
        "Follow-up Date": followup,
        "Q1: Does the company manufacture Injection Moulding Machines?": q1_answer,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def _forward_event_to_neodove(neodove_url: str, event: dict[str, str]) -> bool:
    if not neodove_url or not event.get("Phone"):
        return False
    digits = "".join(ch for ch in event["Phone"] if ch.isdigit())
    if len(digits) < 10:
        return False
    sep = "&" if "?" in neodove_url else "?"
    target_url = neodove_url if "update=" in neodove_url else f"{neodove_url}{sep}update=true"
    payload = {
        "Name": event.get("Name") or "Lead",
        "Mobile": int(digits[-10:]),
        "Email": event.get("Email") or "",
        "detail": f"{event.get('Classification', '')} | {event.get('Lead Status', '')}".strip(" |"),
        "detail2": event.get("Last Call Summary") or "",
    }
    req = urllib.request.Request(
        target_url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return 200 <= resp.status < 300


def _github_headers(token: str) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "OEMLeadEngine-Portal/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _get_or_create_release(repo: str, token: str) -> dict[str, object]:
    headers = _github_headers(token)
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases/tags/latest-leads",
        headers=headers,
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        if err.code != 404 or not token:
            raise
        create_req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/releases",
            data=json.dumps({"tag_name": "latest-leads", "name": "Latest Shared Leads"}).encode("utf-8"),
            method="POST",
            headers={**headers, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(create_req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))


def _download_asset(asset_url: str, token: str) -> bytes:
    headers = {
        "Accept": "application/octet-stream",
        "User-Agent": "OEMLeadEngine-Portal/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(asset_url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read()


def _save_crm_update(repo: str, token: str, event: dict[str, str]) -> None:
    if not token or (not event.get("Name") and not event.get("Phone")):
        return
    release = _get_or_create_release(repo, token)
    assets = release.get("assets") or []
    existing_asset = next((a for a in assets if a.get("name") == "crm_updates.json"), None)
    updates: list[dict[str, str]] = []
    if existing_asset:
        try:
            updates = json.loads(_download_asset(str(existing_asset["url"]), token).decode("utf-8"))
            if not isinstance(updates, list):
                updates = []
        except Exception:
            updates = []

    key_phone = event.get("Phone", "")
    key_name = event.get("Name", "").lower()
    updates = [
        u for u in updates
        if not ((key_phone and u.get("Phone") == key_phone) or (key_name and (u.get("Name") or "").lower() == key_name))
    ]
    updates.append(event)
    updates = updates[-500:]

    if existing_asset:
        del_req = urllib.request.Request(
            str(existing_asset["url"]),
            method="DELETE",
            headers=_github_headers(token),
        )
        with urllib.request.urlopen(del_req, timeout=10):
            pass

    upload_url = str(release["upload_url"]).split("{", 1)[0] + "?name=crm_updates.json"
    up_req = urllib.request.Request(
        upload_url,
        data=json.dumps(updates, indent=2).encode("utf-8"),
        method="POST",
        headers={**_github_headers(token), "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(up_req, timeout=15):
        pass


def _fetch_shared_leads(repo: str, token: str) -> tuple[list[dict[str, str]], str]:
    rel_req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases/tags/latest-leads",
        headers=_github_headers(token),
    )
    with urllib.request.urlopen(rel_req, timeout=15) as resp:
        release = json.loads(resp.read().decode("utf-8"))

    assets = release.get("assets") or []
    csv_asset = next((a for a in assets if a.get("name") == "all_candidates.csv"), None)
    if not csv_asset:
        return [], ""

    raw_csv = _download_asset(str(csv_asset["url"]), token).decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(raw_csv))
    leads: list[dict[str, str]] = []
    for row in reader:
        item = {k: str(v or "") for k, v in row.items() if k}
        item["phones"] = _clean_excel_phone(item.get("phones", ""))
        item["whatsapp"] = _clean_excel_phone(item.get("whatsapp", ""))
        leads.append(item)

    crm_asset = next((a for a in assets if a.get("name") == "crm_updates.json"), None)
    if crm_asset:
        try:
            crm_updates = json.loads(_download_asset(str(crm_asset["url"]), token).decode("utf-8"))
            if isinstance(crm_updates, list):
                by_name = {u.get("Name", "").lower(): u for u in crm_updates if u.get("Name")}
                by_phone = {u.get("Phone", ""): u for u in crm_updates if u.get("Phone")}
                for item in leads:
                    match = by_name.get((item.get("company_name") or "").lower())
                    if not match:
                        for p in (item.get("phones") or "").split(";"):
                            if p.strip() in by_phone:
                                match = by_phone[p.strip()]
                                break
                    if match:
                        ls = (match.get("Lead Status") or "").lower()
                        cls = (match.get("Classification") or "").lower()
                        stage_l = (match.get("Stage") or "").lower()
                        q1 = (match.get("Q1: Does the company manufacture Injection Moulding Machines?") or "").lower()
                        if stage_l in _NEODOVE_LOST_STAGES or cls == "lost" or q1 == "no" or (ls == "not_interested" and cls not in {"warm", "hot"}):
                            item["qualification_status"] = "rejected"
                            item["workflow_status"] = "rejected"
                        elif stage_l in _NEODOVE_HOT_STAGES or cls == "hot":
                            item["qualification_status"] = "qualified_adjacent"
                            item["workflow_status"] = "approved_for_outreach"
                        elif stage_l in _NEODOVE_WARM_STAGES or cls == "warm" or q1 == "yes":
                            if item.get("qualification_status") in {"", "unverified", "review_required"}:
                                item["qualification_status"] = "qualified_adjacent"
                                item["workflow_status"] = "ready_for_human"
                        summary = match.get("Last Call Summary") or match.get("Status") or ""
                        if summary:
                            item["qualification_reason"] = f"CRM: {summary}"
        except Exception:
            pass

    return leads, str(csv_asset.get("updated_at") or release.get("published_at") or "")


class handler(BaseHTTPRequestHandler):
    def _read_json(self) -> dict[str, object]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _is_authorized(self) -> bool:
        auth = self.headers.get("Authorization") or ""
        if not auth.startswith("Bearer "):
            return False
        return _verify_token(auth[7:].strip())

    def _route_info(self) -> tuple[str, str]:
        parts = urlsplit(self.path)
        action = parse_qs(parts.query).get("action", [""])[0]
        return parts.path, action

    def do_GET(self) -> None:
        path, action = self._route_info()
        if action == "health" or path == "/api/health":
            self._reply(200, {"ok": True, "service": "oem-lead-engine-cloud-trigger"})
            return

        if action == "cloud-status" or path == "/api/cloud-status":
            if not self._is_authorized():
                self._reply(401, {"ok": False, "message": "Unauthorized"})
                return
            repo = os.getenv("OEM_GITHUB_REPO", "Yug-the-pirate-king/oem-lead-engine").strip()
            token = os.getenv("OEM_GITHUB_TOKEN", "").strip()
            headers = {
                "Accept": "application/vnd.github+json",
                "User-Agent": "OEMLeadEngine-Portal/1.0",
            }
            if token:
                headers["Authorization"] = f"Bearer {token}"
            try:
                req = urllib.request.Request(
                    f"https://api.github.com/repos/{repo}/actions/workflows/run_pipeline.yml/runs?per_page=1",
                    headers=headers,
                )
                with urllib.request.urlopen(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                runs = data.get("workflow_runs") or []
                latest = runs[0] if runs else {}
                self._reply(
                    200,
                    {
                        "ok": True,
                        "status": str(latest.get("status") or ""),
                        "conclusion": str(latest.get("conclusion") or ""),
                        "run_started_at": str(latest.get("run_started_at") or latest.get("created_at") or ""),
                    },
                )
            except Exception as err:
                self._reply(502, {"ok": False, "message": str(err)})
            return

        if action == "cloud-status" or path == "/api/cloud-status":
            if not self._is_authorized():
                self._reply(401, {"ok": False, "message": "Unauthorized"})
                return
            repo = os.getenv("OEM_GITHUB_REPO", "Yug-the-pirate-king/oem-lead-engine").strip()
            token = os.getenv("OEM_GITHUB_TOKEN", "").strip()
            headers = {
                "Accept": "application/vnd.github+json",
                "User-Agent": "OEMLeadEngine-Portal/1.0",
            }
            if token:
                headers["Authorization"] = f"Bearer {token}"
            try:
                req = urllib.request.Request(
                    f"https://api.github.com/repos/{repo}/actions/workflows/run_pipeline.yml/runs?per_page=1",
                    headers=headers,
                )
                with urllib.request.urlopen(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                runs = data.get("workflow_runs") or []
                latest = runs[0] if runs else {}
                self._reply(
                    200,
                    {
                        "ok": True,
                        "status": str(latest.get("status") or ""),
                        "conclusion": str(latest.get("conclusion") or ""),
                    },
                )
            except Exception as err:
                self._reply(502, {"ok": False, "message": str(err)})
            return

        if action == "cloud-leads" or path == "/api/cloud-leads":
            if not self._is_authorized():
                self._reply(401, {"ok": False, "message": "Unauthorized"})
                return
            repo = os.getenv("OEM_GITHUB_REPO", "Yug-the-pirate-king/oem-lead-engine").strip()
            token = os.getenv("OEM_GITHUB_TOKEN", "").strip()
            try:
                leads, updated_at = _fetch_shared_leads(repo, token)
                self._reply(200, {"ok": True, "leads": leads, "updated_at": updated_at})
            except urllib.error.HTTPError as err:
                if err.code == 404:
                    self._reply(200, {"ok": True, "leads": [], "updated_at": ""})
                else:
                    self._reply(502, {"ok": False, "message": f"GitHub API error {err.code}"})
            except Exception as err:
                self._reply(502, {"ok": False, "message": str(err)})
            return

        if path in {"/api/trigger-cloud", "/api/index"} and not action:
            self._reply(200, {"ok": True, "service": "oem-lead-engine-cloud-trigger"})
            return

        if _DOCS_INDEX.is_file():
            html = _DOCS_INDEX.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return
        self._reply(200, {"ok": True, "service": "oem-lead-engine-cloud-trigger"})

    def do_POST(self) -> None:
        path, action = self._route_info()
        body = self._read_json()

        if action == "login" or path == "/api/login":
            expected_user = os.getenv("OEM_PORTAL_USER", "admin")
            expected_pass = os.getenv("OEM_PORTAL_PASS", "admin")
            username = str(body.get("username") or "").strip()
            password = str(body.get("password") or "")
            if hmac.compare_digest(username, expected_user) and hmac.compare_digest(password, expected_pass):
                self._reply(200, {"ok": True, "token": _make_token(username), "username": username})
            else:
                self._reply(401, {"ok": False, "message": "Invalid username or password"})
            return

        if action == "teleagent-webhook" or path == "/api/teleagent-webhook":
            repo = os.getenv("OEM_GITHUB_REPO", "Yug-the-pirate-king/oem-lead-engine").strip()
            gh_token = os.getenv("OEM_GITHUB_TOKEN", "").strip()
            neodove_url = os.getenv("NEODOVE_ENDPOINT_URL", "").strip()
            event = _normalize_teleagent_event(body)
            saved = False
            forwarded = False
            note = ""
            try:
                _save_crm_update(repo, gh_token, event)
                saved = bool(gh_token)
            except Exception as err:
                note = str(err)
            try:
                forwarded = _forward_event_to_neodove(neodove_url, event)
            except Exception as err:
                note = f"{note}; neodove: {err}".strip("; ")
            self._reply(
                200,
                {
                    "ok": True,
                    "received": bool(body),
                    "saved": saved,
                    "forwarded_to_neodove": forwarded,
                    **({"note": note} if note else {}),
                },
            )
            return

        if action == "neodove-webhook" or path == "/api/neodove-webhook":
            # Outbound webhook from NeoDove: persist CRM call outcome to shared cloud state.
            repo = os.getenv("OEM_GITHUB_REPO", "Yug-the-pirate-king/oem-lead-engine").strip()
            gh_token = os.getenv("OEM_GITHUB_TOKEN", "").strip()
            event = _normalize_webhook_event(body)
            try:
                _save_crm_update(repo, gh_token, event)
                self._reply(200, {"ok": True, "received": bool(body), "saved": bool(gh_token)})
            except Exception as err:
                self._reply(200, {"ok": True, "received": bool(body), "saved": False, "note": str(err)})
            return

        if not self._is_authorized():
            self._reply(401, {"ok": False, "message": "Please sign in first."})
            return

        if action == "push-neodove" or path == "/api/push-neodove":
            neodove_url = os.getenv("NEODOVE_ENDPOINT_URL", "").strip()
            if not neodove_url:
                self._reply(400, {"ok": False, "message": "NEODOVE_ENDPOINT_URL is not configured in Vercel Env."})
                return
            repo = os.getenv("OEM_GITHUB_REPO", "Yug-the-pirate-king/oem-lead-engine").strip()
            gh_token = os.getenv("OEM_GITHUB_TOKEN", "").strip()
            leads_input = body.get("leads")
            try:
                if not isinstance(leads_input, list):
                    leads_input, _ = _fetch_shared_leads(repo, gh_token)
                from oem_lead_engine.integrations.neodove import build_neodove_payloads, push_to_neodove

                payloads = build_neodove_payloads(leads_input)
                limit = int(body.get("limit") or 25)
                offset = int(body.get("offset") or 0)
                batch = payloads[offset : offset + limit] if limit > 0 else payloads[offset:]
                res = push_to_neodove(neodove_url, batch)
                self._reply(
                    200,
                    {
                        "ok": True,
                        "pushed": res["pushed"],
                        "failed": res["failed"],
                        "total_available": len(payloads),
                        "offset": offset,
                        "errors": res["errors"],
                    },
                )
            except Exception as err:
                self._reply(502, {"ok": False, "message": str(err)})
            return

        token = os.getenv("OEM_GITHUB_TOKEN", "").strip()
        repo = os.getenv("OEM_GITHUB_REPO", "Yug-the-pirate-king/oem-lead-engine").strip()
        if not token:
            self._reply(500, {"ok": False, "message": "OEM_GITHUB_TOKEN is not configured on the server."})
            return

        payload = json.dumps(
            {
                "ref": "main",
                "inputs": {
                    "sources": str(body.get("sources") or "pmmai,indiamart,gmaps"),
                    "gmaps_keywords": str(
                        body.get("gmaps_keywords") or "injection molding machine manufacturer India"
                    ),
                    "max_companies": str(
                        body.get("max_companies") if body.get("max_companies") is not None else "150"
                    ),
                    "resolve_websites": bool(body.get("resolve_websites", False)),
                },
            }
        ).encode("utf-8")

        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/actions/workflows/run_pipeline.yml/dispatches",
            data=payload,
            method="POST",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                self._reply(
                    200,
                    {"ok": 200 <= resp.status < 300, "message": "Workflow started on GitHub Actions!"},
                )
        except urllib.error.HTTPError as err:
            self._reply(502, {"ok": False, "message": f"GitHub API error {err.code}"})
        except Exception as err:
            self._reply(502, {"ok": False, "message": str(err)})

    def _reply(self, status: int, payload: dict[str, object]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
