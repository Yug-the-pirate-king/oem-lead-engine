from __future__ import annotations

import argparse
import asyncio
import getpass
import os
from pathlib import Path

import httpx

from .config import DEFAULT_CITIES, REQUEST_TIMEOUT, USER_AGENT
from .decision_log import get_decision_logger
from .enrichment.crawler import crawl_many
from .enrichment.website_search import find_official_website
from .entity_resolution import dedupe_companies
from .fetcher import PoliteFetcher
from .injection_moulding import INJECTION_MOULDING_FOCUS
from .models import Company
from .scrapers.apify_indiamart import discover_apify_indiamart, parse_apify_tokens
from .scrapers.gmaps import discover_gmaps
from .scrapers.indiamart import discover_indiamart
from .scrapers.pmmai import discover_pmmai
from .scrapers.tradeshows import discover_plastivision
from .storage import LeadStore, normalize_name

EXPORTS: tuple[
    tuple[str, tuple[str, ...] | None, tuple[str, ...] | None, str | None], ...
] = (
    ("all_candidates.csv", None, None, None),
    ("qualified_leads.csv", ("qualified",), None, None),
    ("adjacent_injection_oem_candidates.csv", ("qualified_adjacent",), None, None),
    (
        "review_candidates.csv",
        ("unverified", "review_required", "rejected", "not_catalogue_fit"),
        None,
        None,
    ),
    ("human_review_queue.csv", None, ("ready_for_human",), None),
    ("approved_outreach_leads.csv", None, ("approved_for_outreach",), None),
    (
        "injection_moulding_oem_leads.csv",
        None,
        ("ready_for_human", "approved_for_outreach"),
        INJECTION_MOULDING_FOCUS,
    ),
    (
        "injection_moulding_review_queue.csv",
        None,
        ("ready_for_human",),
        INJECTION_MOULDING_FOCUS,
    ),
    (
        "injection_moulding_approved_outreach.csv",
        None,
        ("approved_for_outreach",),
        INJECTION_MOULDING_FOCUS,
    ),
)


def _default_reviewer() -> str:
    configured = os.getenv("OEM_LEAD_REVIEWER", "").strip()
    if configured:
        return configured
    try:
        return getpass.getuser()
    except Exception:
        return "human-reviewer"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Discover catalogue-fit machine OEM prospects and verify public contact details."
    )
    parser.add_argument(
        "--sources",
        default="pmmai,plastivision,indiamart,gmaps",
        help="Comma-separated discovery sources: pmmai,plastivision,indiamart,gmaps",
    )
    parser.add_argument("--cities", default=",".join(DEFAULT_CITIES))
    parser.add_argument("--max-companies", type=int, default=0, help="0 means no limit")
    parser.add_argument("--output-dir", default="output")
    parser.add_argument(
        "--db",
        default=str(Path("data") / "leads.sqlite"),
        help="SQLite database path (default: data/leads.sqlite)",
    )
    parser.add_argument(
        "--gmaps-path",
        default=str(Path.home() / "gmapsdata"),
        help="Path to Google Maps scraper CSV file or directory (default: ~/gmapsdata)",
    )
    parser.add_argument(
        "--include-no-phone",
        action="store_true",
        help="Include companies without a phone or WhatsApp number in exported CSVs",
    )
    parser.add_argument(
        "--resolve-websites",
        action="store_true",
        help="Search DuckDuckGo HTML for an official website when missing",
    )
    parser.add_argument(
        "--publish-cloud",
        action="store_true",
        help="Upload output/all_candidates.csv to the latest-leads GitHub Release (uses OEM_GITHUB_TOKEN)",
    )
    parser.add_argument(
        "--push-neodove",
        action="store_true",
        help="Push active dialer-ready leads directly to NeoDove (uses NEODOVE_ENDPOINT_URL)",
    )
    parser.add_argument(
        "--neodove-limit",
        type=int,
        default=0,
        help="Optional max leads to push to NeoDove (0 = all)",
    )
    parser.add_argument(
        "--list-review-queue",
        action="store_true",
        help="Print candidates in ready_for_human with their verified evidence (no crawling)",
    )
    parser.add_argument(
        "--approve-company",
        action="append",
        default=[],
        metavar="NAME",
        help="Human-approve a ready_for_human candidate for final outreach (repeatable; no crawling)",
    )
    parser.add_argument(
        "--reject-company",
        action="append",
        default=[],
        metavar="NAME",
        help="Record a human rejection for a candidate (repeatable; no crawling)",
    )
    parser.add_argument(
        "--reviewer",
        default=_default_reviewer(),
        help="Named reviewer recorded for approvals/rejections (or OEM_LEAD_REVIEWER)",
    )
    parser.add_argument(
        "--review-notes",
        default="",
        help="Notes recorded with --approve-company / --reject-company decisions",
    )
    return parser.parse_args()


def _dedupe(companies: list[Company]) -> list[Company]:
    return dedupe_companies(companies)


def write_exports(store: LeadStore, output_dir: Path, *, require_phone: bool = True) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    for filename, statuses, workflow_statuses, application_focus in EXPORTS:
        target_path = output_dir / filename
        written = store.export_csv(
            target_path,
            statuses=statuses,
            workflow_statuses=workflow_statuses,
            application_focus=application_focus,
            require_phone=require_phone,
        )
        if written != target_path:
            print(
                f"Note: {target_path} is locked (e.g. open in Excel); "
                f"exported to {written} instead."
            )
    dialer_path = output_dir / "dialer_ready_leads.csv"
    dialer_written = store.export_dialer_csv(dialer_path)
    if dialer_written != dialer_path:
        print(
            f"Note: {dialer_path} is locked (e.g. open in Excel); "
            f"exported to {dialer_written} instead."
        )
    get_decision_logger().export_csv(output_dir / "pipeline_decisions.csv")


def print_review_queue(store: LeadStore) -> None:
    queue = store.list_review_queue()
    if not queue:
        print("Human review queue is empty: no candidates are currently ready_for_human.")
        return
    print(
        f"Human review queue: {len(queue)} candidate(s) ready_for_human "
        "(not approved for final outreach until explicitly approved):"
    )
    for company in queue:
        print(
            f"\n- {company.company_name} "
            f"[{company.qualification_status} | "
            f"{company.catalogue_application or 'application not recorded'}]"
        )
        print(
            f"  Website: {company.website or '(none)'} | "
            f"Emails: {company.emails or '-'} | Phones: {company.phones or '-'}"
        )
        if company.application_focus:
            print(f"  Application focus: {company.application_focus}")
        if company.oem_evidence:
            print(f"  OEM evidence: {company.oem_evidence}")
        if company.fit_evidence:
            print(f"  Fit evidence: {company.fit_evidence}")
        if company.focus_evidence:
            print(f"  Focus evidence: {company.focus_evidence}")
        print(f"  Evidence fingerprint: {company.evidence_fingerprint}")


def handle_review(args: argparse.Namespace, output_dir: Path, db_path: Path) -> int:
    approvals = list(getattr(args, "approve_company", None) or [])
    rejections = list(getattr(args, "reject_company", None) or [])
    overlap = {normalize_name(name) for name in approvals} & {
        normalize_name(name) for name in rejections
    }
    if overlap:
        print(
            "Error: the same company was requested for both approval and rejection: "
            + ", ".join(sorted(overlap))
        )
        return 2

    reviewer = getattr(args, "reviewer", "") or ""
    notes = getattr(args, "review_notes", "") or ""
    errors: list[str] = []
    store = LeadStore(db_path)
    try:
        for name in rejections:
            try:
                company = store.reject_lead(name, reviewer=reviewer, notes=notes)
                print(
                    f"Rejected: {company.company_name} "
                    f"(reviewed by {company.reviewed_by} at {company.reviewed_at}); "
                    "excluded from final outreach."
                )
            except ValueError as error:
                errors.append(str(error))
                print(f"Error: {error}")
        for name in approvals:
            try:
                company = store.approve_lead(name, reviewer=reviewer, notes=notes)
                print(
                    f"Approved for outreach: {company.company_name} "
                    f"(reviewed by {company.reviewed_by} at {company.reviewed_at})."
                )
            except ValueError as error:
                errors.append(str(error))
                print(f"Error: {error}")
        if getattr(args, "list_review_queue", False) or (not approvals and not rejections):
            print_review_queue(store)
        write_exports(
            store,
            output_dir,
            require_phone=not getattr(args, "include_no_phone", False),
        )
        approved_count = len(
            store.connection.execute(
                "SELECT 1 FROM leads WHERE workflow_status = 'approved_for_outreach'"
            ).fetchall()
        )
        injection_ready_count = len(
            store.connection.execute(
                "SELECT 1 FROM leads WHERE workflow_status = 'ready_for_human' "
                "AND qualification_status = 'qualified_adjacent' AND application_focus = ?",
                (INJECTION_MOULDING_FOCUS,),
            ).fetchall()
        )
        injection_approved_count = len(
            store.connection.execute(
                "SELECT 1 FROM leads WHERE workflow_status = 'approved_for_outreach' "
                "AND application_focus = ?",
                (INJECTION_MOULDING_FOCUS,),
            ).fetchall()
        )
        print(f"Final human-approved outreach export: {output_dir / 'approved_outreach_leads.csv'}")
        print(f"Approved outreach rows: {approved_count}")
        print(
            "Injection-moulding review queue export: "
            f"{output_dir / 'injection_moulding_review_queue.csv'}"
        )
        print(
            "Final human-approved injection-moulding outreach export: "
            f"{output_dir / 'injection_moulding_approved_outreach.csv'}"
        )
        print(
            f"Injection-moulding review rows: {injection_ready_count}; "
            f"approved outreach rows: {injection_approved_count}"
        )
    finally:
        store.close()
    return 2 if errors else 0


async def run(args: argparse.Namespace) -> int:
    _load_dotenv()
    if args.max_companies < 0:
        raise ValueError("--max-companies must be >= 0")

    output_dir = Path(getattr(args, "output_dir", "output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    get_decision_logger().clear()
    db_path = Path(getattr(args, "db", Path("data") / "leads.sqlite"))

    review_requested = bool(
        getattr(args, "list_review_queue", False)
        or getattr(args, "approve_company", None)
        or getattr(args, "reject_company", None)
    )
    if review_requested:
        return handle_review(args, output_dir, db_path)

    sources = {source.strip().lower() for source in args.sources.split(",") if source.strip()}
    unknown = sources - {"pmmai", "plastivision", "indiamart", "apify_indiamart", "gmaps"}
    if unknown:
        raise ValueError(f"Unknown sources: {', '.join(sorted(unknown))}")

    store = LeadStore(db_path)
    try:
        timeout = httpx.Timeout(REQUEST_TIMEOUT)
        limits = httpx.Limits(max_connections=16, max_keepalive_connections=8)
        headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/pdf,*/*"}
        async with httpx.AsyncClient(timeout=timeout, limits=limits, headers=headers) as client:
            fetcher = PoliteFetcher(client)
            discovered: list[Company] = []
            if "pmmai" in sources:
                try:
                    discovered.extend(await discover_pmmai(fetcher))
                except Exception as error:
                    print(f"PMMAI discovery failed: {type(error).__name__}: {error}")
            if "plastivision" in sources:
                try:
                    discovered.extend(await discover_plastivision(fetcher))
                except Exception as error:
                    print(f"Plastivision discovery failed: {type(error).__name__}: {error}")
            if "indiamart" in sources:
                cities = tuple(city.strip().lower() for city in args.cities.split(",") if city.strip())
                try:
                    discovered.extend(await discover_indiamart(fetcher, cities))
                except Exception as error:
                    print(f"IndiaMART discovery failed: {type(error).__name__}: {error}")
            if ("apify_indiamart" in sources or "indiamart" in sources) and parse_apify_tokens():
                try:
                    apify_results = await discover_apify_indiamart(client)
                    discovered.extend(apify_results)
                    print(f"Apify IndiaMART discovered {len(apify_results)} candidates.")
                except Exception as error:
                    print(f"Apify IndiaMART discovery failed: {type(error).__name__}: {error}")
            if "gmaps" in sources:
                try:
                    known_keys = {
                        normalize_name(item.company_name)
                        for item in discovered
                        if normalize_name(item.company_name)
                    }
                    gmaps_path = getattr(args, "gmaps_path", str(Path.home() / "gmapsdata"))
                    discovered.extend(discover_gmaps(gmaps_path, known_keys=known_keys))
                except Exception as error:
                    print(f"Google Maps import failed: {type(error).__name__}: {error}")

            companies = _dedupe(discovered)
            companies = store.hydrate_from_existing(companies)
            companies.sort(
                key=lambda item: (
                    not bool(item.phones),
                    not bool(item.whatsapp),
                    not bool(item.emails),
                    item.company_name.casefold(),
                )
            )
            if args.max_companies > 0:
                companies = companies[: args.max_companies]
            print(f"Discovered {len(companies)} unique candidate companies.")

            if args.resolve_websites:
                semaphore = asyncio.Semaphore(4)

                async def resolve(company: Company) -> Company:
                    if company.website:
                        return company
                    async with semaphore:
                        try:
                            company.website = await find_official_website(fetcher, company)
                            if company.website:
                                company.evidence = LeadStore._join(
                                    company.evidence,
                                    "website candidate found via DuckDuckGo; verify ownership",
                                )
                                company.verification_status = "website_candidate_review_required"
                        except Exception as error:
                            company.evidence = LeadStore._join(
                                company.evidence, f"website lookup error: {type(error).__name__}"
                            )
                        return company

                companies = await asyncio.gather(*(resolve(company) for company in companies))

            companies = await crawl_many(fetcher, companies, concurrency=6)
    finally:
        store.close()

    store = LeadStore(db_path)
    try:
        store.upsert_many(companies)
        write_exports(store, output_dir, require_phone=not getattr(args, "include_no_phone", False))
        injection_ready_count = len(
            store.connection.execute(
                "SELECT 1 FROM leads WHERE workflow_status = 'ready_for_human' "
                "AND qualification_status = 'qualified_adjacent' AND application_focus = ?",
                (INJECTION_MOULDING_FOCUS,),
            ).fetchall()
        )
        injection_approved_count = len(
            store.connection.execute(
                "SELECT 1 FROM leads WHERE workflow_status = 'approved_for_outreach' "
                "AND application_focus = ?",
                (INJECTION_MOULDING_FOCUS,),
            ).fetchall()
        )
    finally:
        store.close()
    qualified_count = sum(item.qualification_status == "qualified" for item in companies)
    adjacent_count = sum(item.qualification_status == "qualified_adjacent" for item in companies)
    ready_count = sum(item.workflow_status == "ready_for_human" for item in companies)
    approved_count = sum(item.workflow_status == "approved_for_outreach" for item in companies)
    print(
        f"Processed {len(companies)} candidates: {qualified_count} catalogue-listed "
        f"strict-fit, {adjacent_count} adjacent injection-machine candidates; "
        f"{ready_count} awaiting human review, {approved_count} human-approved for outreach."
    )
    print(f"Strict-fit export (not yet final outreach): {output_dir / 'qualified_leads.csv'}")
    print(f"Human review queue export: {output_dir / 'human_review_queue.csv'}")
    print(f"Final human-approved outreach export: {output_dir / 'approved_outreach_leads.csv'}")
    print(f"Injection-moulding focus leads export: {output_dir / 'injection_moulding_oem_leads.csv'}")
    print(
        "Injection-moulding review queue export: "
        f"{output_dir / 'injection_moulding_review_queue.csv'}"
    )
    print(
        "Final human-approved injection-moulding outreach export: "
        f"{output_dir / 'injection_moulding_approved_outreach.csv'}"
    )
    print(
        f"Injection-moulding review rows: {injection_ready_count}; "
        f"approved outreach rows: {injection_approved_count}"
    )
    if getattr(args, "publish_cloud", False):
        _publish_to_cloud(output_dir / "all_candidates.csv")
    if getattr(args, "push_neodove", False):
        _load_dotenv()
        neodove_url = os.getenv("NEODOVE_ENDPOINT_URL", "").strip()
        if not neodove_url:
            print("NeoDove push skipped: NEODOVE_ENDPOINT_URL is not set in .env or environment.")
        else:
            from .integrations.neodove import build_neodove_payloads, push_to_neodove

            payloads = build_neodove_payloads([c.to_dict() for c in companies])
            res = push_to_neodove(
                neodove_url,
                payloads,
                limit=max(0, int(getattr(args, "neodove_limit", 0) or 0)),
            )
            print(f"NeoDove push: {res['pushed']} pushed, {res['failed']} failed (queued {res['total_queued']}).")
    return 0


def _load_dotenv() -> None:
    env_file = Path(".env")
    if not env_file.is_file():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


def _publish_to_cloud(csv_path: Path) -> None:
    _load_dotenv()
    token = os.getenv("OEM_GITHUB_TOKEN", "").strip()
    repo = os.getenv("OEM_GITHUB_REPO", "Yug-the-pirate-king/oem-lead-engine").strip()
    if not token:
        print("Cloud publish skipped: OEM_GITHUB_TOKEN is not set in .env or environment.")
        return
    if not csv_path.is_file():
        print(f"Cloud publish skipped: {csv_path} not found.")
        return
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "OEMLeadEngine-Publisher/1.0",
    }
    with httpx.Client(timeout=30.0) as client:
        rel = client.get(f"https://api.github.com/repos/{repo}/releases/tags/latest-leads", headers=headers)
        if rel.status_code == 404:
            rel = client.post(
                f"https://api.github.com/repos/{repo}/releases",
                headers=headers,
                json={"tag_name": "latest-leads", "name": "Latest Shared Leads"},
            )
        rel.raise_for_status()
        release = rel.json()
        for asset in release.get("assets") or []:
            if asset.get("name") == csv_path.name:
                client.delete(asset["url"], headers=headers)
        upload_url = release["upload_url"].split("{", 1)[0] + f"?name={csv_path.name}"
        up = client.post(
            upload_url,
            headers={**headers, "Content-Type": "text/csv; charset=utf-8"},
            content=csv_path.read_bytes(),
        )
        up.raise_for_status()
    print(f"Published {csv_path} to {repo} (latest-leads release) for shared Vercel dashboard.")


def main() -> None:
    args = parse_args()
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
