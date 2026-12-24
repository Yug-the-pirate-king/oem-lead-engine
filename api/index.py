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


def _fetch_shared_leads(repo: str, token: str) -> tuple[list[dict[str, str]], str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "OEMLeadEngine-Portal/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    rel_req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases/tags/latest-leads",
        headers=headers,
    )
    with urllib.request.urlopen(rel_req, timeout=15) as resp:
        release = json.loads(resp.read().decode("utf-8"))

    assets = release.get("assets") or []
    csv_asset = next((a for a in assets if a.get("name") == "all_candidates.csv"), None)
    if not csv_asset:
        return [], ""

    asset_headers = {
        "Accept": "application/octet-stream",
        "User-Agent": "OEMLeadEngine-Portal/1.0",
    }
    if token:
        asset_headers["Authorization"] = f"Bearer {token}"
    asset_req = urllib.request.Request(csv_asset["url"], headers=asset_headers)
    with urllib.request.urlopen(asset_req, timeout=20) as resp:
        raw_csv = resp.read().decode("utf-8-sig", errors="replace")

    reader = csv.DictReader(io.StringIO(raw_csv))
    leads: list[dict[str, str]] = []
    for row in reader:
        item = {k: str(v or "") for k, v in row.items() if k}
        item["phones"] = _clean_excel_phone(item.get("phones", ""))
        item["whatsapp"] = _clean_excel_phone(item.get("whatsapp", ""))
        leads.append(item)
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

        if action == "neodove-webhook" or path == "/api/neodove-webhook":
            # Outbound webhook from NeoDove (receives real-time call outcome JSON).
            self._reply(200, {"ok": True, "received": bool(body)})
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
