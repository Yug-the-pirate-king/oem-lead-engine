from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .cli import write_exports
from .storage import COLUMNS, LeadStore

ROOT_DIR = Path(__file__).resolve().parent.parent
DOCS_DIR = ROOT_DIR / "docs"
DEFAULT_DB = ROOT_DIR / "data" / "leads.sqlite"


def _load_local_env() -> None:
    env_file = ROOT_DIR / ".env"
    if not env_file.is_file():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


def _load_leads(db_path: Path, *, include_no_phone: bool = True) -> list[dict[str, str]]:
    if not db_path.is_file():
        return []
    store = LeadStore(db_path)
    try:
        where_clause = "" if include_no_phone else "WHERE (phones != '' OR whatsapp != '') "
        rows = store.connection.execute(
            f"SELECT {', '.join(COLUMNS)} FROM leads {where_clause}"
            "ORDER BY (phones = '') ASC, (whatsapp = '') ASC, (emails = '') ASC, "
            "company_name COLLATE NOCASE"
        ).fetchall()
        return [{col: str(row[col] or "") for col in COLUMNS} for row in rows]
    finally:
        store.close()


class LeadWebHandler(SimpleHTTPRequestHandler):
    db_path: Path = DEFAULT_DB

    def __init__(self, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        super().__init__(*args, directory=str(DOCS_DIR), **kwargs)

    def _read_json_body(self) -> dict[str, object]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _send_json(self, payload: dict[str, object], status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/leads" or path == "/api/cloud-leads":
            self._send_json({"ok": True, "leads": _load_leads(self.db_path), "updated_at": "local"})
            return
        if path == "/api/health":
            self._send_json({"ok": True, "mode": "local", "db": str(self.db_path)})
            return
        super().do_GET()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        body = self._read_json_body()

        if path == "/api/login":
            user = str(body.get("username") or "").strip()
            pw = str(body.get("password") or "")
            if user == os.getenv("OEM_PORTAL_USER", "admin") and pw == os.getenv("OEM_PORTAL_PASS", "admin"):
                self._send_json({"ok": True, "token": "local-session", "username": user})
            else:
                self._send_json({"ok": False, "message": "Invalid username or password"}, status=HTTPStatus.UNAUTHORIZED)
            return

        if path == "/api/run":
            sources = str(body.get("sources") or "pmmai,plastivision,indiamart,gmaps").strip()
            cities = str(body.get("cities") or "").strip()
            max_companies = str(body.get("max_companies") if body.get("max_companies") is not None else "150").strip()
            gmaps_path = str(body.get("gmaps_path") or "").strip()
            resolve_websites = bool(body.get("resolve_websites", False))
            include_no_phone = bool(body.get("include_no_phone", False))

            cmd = [
                sys.executable,
                "-m",
                "oem_lead_engine.cli",
                "--sources",
                sources,
                "--max-companies",
                max_companies,
                "--db",
                str(self.db_path),
            ]
            if cities:
                cmd.extend(["--cities", cities])
            if gmaps_path:
                cmd.extend(["--gmaps-path", gmaps_path])
            if resolve_websites:
                cmd.append("--resolve-websites")
            if include_no_phone:
                cmd.append("--include-no-phone")

            proc = subprocess.run(
                cmd,
                cwd=str(ROOT_DIR),
                capture_output=True,
                text=True,
                check=False,
            )
            ok = proc.returncode == 0
            msg = (
                proc.stdout.strip().splitlines()[-1]
                if proc.stdout.strip()
                else proc.stderr.strip()
            )
            self._send_json(
                {"ok": ok, "message": msg or f"Exited with code {proc.returncode}"},
                status=HTTPStatus.OK if ok else HTTPStatus.INTERNAL_SERVER_ERROR,
            )
            return

        if path == "/api/review":
            company_name = str(body.get("company_name") or "").strip()
            decision = str(body.get("decision") or "").strip().lower()
            reviewer = str(body.get("reviewer") or "").strip()
            notes = str(body.get("notes") or "").strip()
            include_no_phone = bool(body.get("include_no_phone", False))

            if not company_name or decision not in {"approved", "rejected"}:
                self._send_json(
                    {"ok": False, "message": "company_name and decision (approved/rejected) are required."},
                    status=HTTPStatus.BAD_REQUEST,
                )
                return

            store = LeadStore(self.db_path)
            try:
                if decision == "approved":
                    updated = store.approve_lead(company_name, reviewer=reviewer, notes=notes)
                else:
                    updated = store.reject_lead(company_name, reviewer=reviewer, notes=notes)
                write_exports(store, ROOT_DIR / "output", require_phone=not include_no_phone)
                self._send_json({"ok": True, "lead": updated.to_dict()})
            except Exception as error:
                self._send_json(
                    {"ok": False, "message": str(error)},
                    status=HTTPStatus.BAD_REQUEST,
                )
            finally:
                store.close()
            return

        if path == "/api/mark-done":
            names = body.get("company_names")
            name_list = [str(n) for n in names] if isinstance(names, list) and names else None
            store = LeadStore(self.db_path)
            try:
                count = store.mark_done(name_list)
                write_exports(store, ROOT_DIR / "output", require_phone=True)
                self._send_json({"ok": True, "marked": count})
            finally:
                store.close()
            return

        if path == "/api/import-dialer":
            rows = body.get("rows")
            if not isinstance(rows, list):
                self._send_json({"ok": False, "message": "rows list required."}, status=HTTPStatus.BAD_REQUEST)
                return
            store = LeadStore(self.db_path)
            try:
                stats = store.import_dialer_results(rows)
                write_exports(store, ROOT_DIR / "output", require_phone=True)
                self._send_json({"ok": True, **stats})
            finally:
                store.close()
            return

        if path == "/api/push-neodove":
            neodove_url = os.getenv("NEODOVE_ENDPOINT_URL", "").strip()
            if not neodove_url:
                self._send_json(
                    {"ok": False, "message": "NEODOVE_ENDPOINT_URL is not set in local .env or environment."},
                    status=HTTPStatus.BAD_REQUEST,
                )
                return
            from .integrations.neodove import build_neodove_payloads, push_to_neodove

            leads = _load_leads(self.db_path, include_no_phone=False)
            payloads = build_neodove_payloads(leads)
            limit = int(body.get("limit") or 0)
            res = push_to_neodove(neodove_url, payloads, limit=limit)
            self._send_json({"ok": True, "total_available": len(payloads), **res})
            return

        if path == "/api/teleagent-webhook":
            lead = body.get("lead") if isinstance(body.get("lead"), dict) else {}
            call = body.get("call") if isinstance(body.get("call"), dict) else {}
            name = str(lead.get("company") or lead.get("name") or "").strip()
            if name:
                store = LeadStore(self.db_path)
                try:
                    store.import_dialer_results(
                        [
                            {
                                "Name": name,
                                "Phone": str(lead.get("phone") or ""),
                                "Lead Status": str(lead.get("status") or ""),
                                "Classification": str(call.get("classification") or lead.get("classification") or ""),
                                "Last Call Summary": str(call.get("summary") or ""),
                                "Follow-up Date": str(lead.get("follow_up_date") or ""),
                            }
                        ]
                    )
                finally:
                    store.close()
            self._send_json({"ok": True, "received": bool(body)})
            return

        if path == "/api/neodove-webhook":
            name = str(body.get("name") or body.get("Name") or "").strip()
            if name:
                store = LeadStore(self.db_path)
                try:
                    store.import_dialer_results([body])  # type: ignore[list-item]
                finally:
                    store.close()
            self._send_json({"ok": True, "received": bool(body)})
            return

        if path == "/api/trigger-cloud":
            token = os.getenv("OEM_GITHUB_TOKEN", "").strip()
            repo = str(body.get("repo") or os.getenv("OEM_GITHUB_REPO") or "Yug-the-pirate-king/oem-lead-engine").strip()
            if not token:
                self._send_json(
                    {"ok": False, "message": "OEM_GITHUB_TOKEN is not set in local .env or environment."},
                    status=HTTPStatus.BAD_REQUEST,
                )
                return
            payload = json.dumps(
                {
                    "ref": "main",
                    "inputs": {
                        "sources": str(body.get("sources") or "pmmai,plastivision,indiamart,gmaps"),
                        "gmaps_keywords": str(body.get("gmaps_keywords") or "injection molding machine manufacturer India"),
                        "max_companies": str(body.get("max_companies") if body.get("max_companies") is not None else "150"),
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
                    self._send_json({"ok": 200 <= resp.status < 300, "message": "Cloud workflow triggered on GitHub Actions."})
            except urllib.error.HTTPError as err:
                self._send_json({"ok": False, "message": f"GitHub API {err.code}"}, status=HTTPStatus.BAD_GATEWAY)
            except Exception as err:
                self._send_json({"ok": False, "message": str(err)}, status=HTTPStatus.BAD_GATEWAY)
            return

        self.send_error(HTTPStatus.NOT_FOUND)


def main() -> None:
    _load_local_env()
    parser = argparse.ArgumentParser(description="Run local OEM Lead Engine mobile/web UI.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", default=str(DEFAULT_DB))
    args = parser.parse_args()

    LeadWebHandler.db_path = Path(args.db)
    server = ThreadingHTTPServer((args.host, args.port), LeadWebHandler)
    print(f"OEM Lead Engine UI running at http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
