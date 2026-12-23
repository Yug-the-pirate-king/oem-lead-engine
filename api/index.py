from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path

_DOCS_INDEX = Path(__file__).resolve().parent.parent / "docs" / "index.html"


class handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in {"/api/trigger-cloud", "/api/index", "/api/health"}:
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
        token = os.getenv("OEM_GITHUB_TOKEN", "").strip()
        repo = os.getenv("OEM_GITHUB_REPO", "Yug-the-pirate-king/oem-lead-engine").strip()
        if not token:
            self._reply(500, {"ok": False, "message": "OEM_GITHUB_TOKEN is not configured on the server."})
            return

        length = int(self.headers.get("Content-Length") or 0)
        body: dict[str, object] = {}
        if length > 0:
            try:
                parsed = json.loads(self.rfile.read(length).decode("utf-8"))
                if isinstance(parsed, dict):
                    body = parsed
            except Exception:
                body = {}

        payload = json.dumps(
            {
                "ref": "main",
                "inputs": {
                    "sources": str(body.get("sources") or "pmmai,plastivision,indiamart,gmaps"),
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
