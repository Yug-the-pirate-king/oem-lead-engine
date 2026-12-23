from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .storage import COLUMNS

ROOT_DIR = Path(__file__).resolve().parent.parent
DOCS_DIR = ROOT_DIR / "docs"
DEFAULT_DB = ROOT_DIR / "data" / "leads.sqlite"


def _load_leads(db_path: Path) -> list[dict[str, str]]:
    if not db_path.is_file():
        return []
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"SELECT {', '.join(COLUMNS)} FROM leads "
            "WHERE (phones != '' OR whatsapp != '') "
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

    def _send_json(self, payload: dict[str, object], status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] == "/api/leads":
            self._send_json({"leads": _load_leads(self.db_path)})
            return
        super().do_GET()

    def do_POST(self) -> None:
        if self.path.split("?", 1)[0] == "/api/run":
            proc = subprocess.run(
                [sys.executable, "-m", "oem_lead_engine.cli", "--max-companies", "150"],
                cwd=str(ROOT_DIR),
                capture_output=True,
                text=True,
                check=False,
            )
            ok = proc.returncode == 0
            msg = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else proc.stderr.strip()
            self._send_json(
                {"ok": ok, "message": msg or f"Exited with code {proc.returncode}"},
                status=HTTPStatus.OK if ok else HTTPStatus.INTERNAL_SERVER_ERROR,
            )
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
