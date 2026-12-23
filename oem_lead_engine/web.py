from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .cli import write_exports
from .storage import COLUMNS, LeadStore

ROOT_DIR = Path(__file__).resolve().parent.parent
DOCS_DIR = ROOT_DIR / "docs"
DEFAULT_DB = ROOT_DIR / "data" / "leads.sqlite"


def _load_leads(db_path: Path, *, include_no_phone: bool = True) -> list[dict[str, str]]:
    if not db_path.is_file():
        return []
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        where_clause = "" if include_no_phone else "WHERE (phones != '' OR whatsapp != '') "
        rows = conn.execute(
            f"SELECT {', '.join(COLUMNS)} FROM leads {where_clause}"
            "ORDER BY (phones = '') ASC, (whatsapp = '') ASC, (emails = '') ASC, "
            "company_name COLLATE NOCASE"
        ).fetchall()
        return [{col: str(row[col] or "") for col in COLUMNS} for row in rows]
    finally:
        conn.close()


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
        if path == "/api/leads":
            self._send_json({"leads": _load_leads(self.db_path)})
            return
        if path == "/api/health":
            self._send_json({"ok": True, "mode": "local", "db": str(self.db_path)})
            return
        super().do_GET()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        body = self._read_json_body()

        if path == "/api/run":
            sources = str(body.get("sources") or "pmmai,indiamart,gmaps").strip()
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

        self.send_error(HTTPStatus.NOT_FOUND)


def main() -> None:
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
