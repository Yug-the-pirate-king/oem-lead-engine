# Catalogue-Fit Industrial OEM Lead Pipeline

A strict, evidence-first pipeline and human-review workflow focused on Indian injection-moulding machine OEMs that may fit the centralized oil/grease lubrication products in the supplied JainTech/JTHL catalogue. PMMAI, the Plastivision exhibitor CSV, IndiaMART, and local Google Maps CSV exports are discovery sources only; none is treated as proof that a company is an OEM or needs lubrication equipment.

> **100% accuracy cannot be guaranteed from public web pages.** The automated gate is deliberately strict to keep false positives near zero, and the final outreach exports contain only leads a named human reviewer has explicitly approved. See [CATALOGUE_FIT_RULES.md](CATALOGUE_FIT_RULES.md).

## What it does

- Reads PMMAI's public member table, Plastivision's public exhibitor CSV, and IndiaMART's configured `?biz=10` pages as leads to investigate. The Plastivision CSV contains names and a country tag only, so it is filtered to India-tagged machinery-related names and kept as a low-precision discovery source.
- Optionally imports matching row(s) from a local Google Maps CSV export/directory (`--sources gmaps --gmaps-path ...`); this is a discovery input only.
- Optionally looks up an official website using DuckDuckGo HTML search (`--resolve-websites`).
- Resolves duplicates conservatively: exact normalized/legal-suffix matches merge, and fuzzy matches (`rapidfuzz` WRatio >= 85) merge only when corroborated by a shared non-directory website host, shared non-free corporate email domain, or shared phone number. Ambiguous matches stay separate.
- Tags each candidate with a discovery `source_tier` (`association_directory`, `trade_show`, `b2b_marketplace`, `government_trade_data`, `geo_cluster`, or `direct_search`) and keeps the highest-signal tier when sources merge. A tier is prioritization metadata only and never upgrades qualification.
- Crawls up to five same-domain pages, prioritizing contact/about/product/spec pages, plus up to two linked PDFs (first four text-readable pages). Main page text is extracted with `trafilatura` + `ftfy` (with a BeautifulSoup fallback), and PDF text is cleaned before evidence extraction.
- Extracts public email addresses, Indian phone numbers, and WhatsApp links.
- Extracts technical machine-parameter signals (`clamping force`, `tie-bar spacing`, `screw diameter`, `shot weight`, `tonnage`, `injection pressure`, and toggle/servo-hydraulic/all-electric language) into `technical_specs` JSON. These are discovery/review hints only and never qualification proof.
- Converts first-party page evidence into structured JSON claims (`evidence_claims`) with claim type, value, source URL, exact quote, and verification status.
- Runs independent verifier roles before any candidate enters the human loop:
  - **Quote verifier** — each claim's exact quote must occur verbatim on the cited first-party page and host; unverified claims are never used as published OEM/fit evidence.
  - **Identity verifier** — a verified quote must tie the company name to the official website host.
  - **OEM verifier** — a verified manufacturer statement must be present and not negated in context.
  - **Catalogue-fit verifier** — verified application, manufacturer, and explicit/local-lubrication claims must occur within the proximity window on the same page. Injection-moulding machinery is the primary commercial focus and is classified as `application_focus=injection_moulding` only when verified focus evidence is **component-specific** (lubrication tied locally to toggle, tie bars, clamping/injection unit, platens, guideways, bearings, etc.) or **system-level** (explicit centralized/automatic, one-shot, progressive, or similar lubrication-system evidence). It remains `qualified_adjacent` because the catalogue does not explicitly list injection-moulding machines.
  - **Adversarial rejection verifier** — reseller/dealer, moulder/job-work, used-machine, trader, negated-OEM, and catalogue-supplier signals are rejected unless the rejection phrase itself is explicitly negated; conflicting evidence fails closed.
- Stores claims, injection-focus details/evidence, `source_tier`, `technical_specs`, per-agent verification results, qualification status, workflow status, evidence fingerprint, and review events in SQLite. Legacy databases are migrated in place and missing `source_tier` values are backfilled from the stored source.
- Validates every export before writing it: required names/sources, allowed statuses, valid emails and Indian phone numbers, structured evidence/report/fingerprint for qualified records, focus fields for `qualified_adjacent`, and human approval metadata for final outreach. An invalid record raises `DataValidationError` and blocks that CSV export instead of writing corrupt output.
- Exports automated-stage evidence lists, dedicated injection-moulding focus lists, and a separate **human-approved final outreach list**. Only records in `workflow_status=approved_for_outreach` appear in the final lists.
- Runs manually or weekly through GitHub Actions. The workflow caches the SQLite database between runs and uploads CSV/database artifacts.

No Justdial, MCA, LinkedIn, account login, CAPTCHA bypass, SMTP probing, or paid API is used. The optional Google Maps input reads CSV files already present on disk; it does not contact Google.

## Workflow states and exports

| `qualification_status` | Meaning | Initial `workflow_status` |
|---|---|---|
| `qualified` | Verbatim first-party OEM, catalogue-listed machine application, and nearby lubrication evidence passed all verifiers | `ready_for_human` |
| `qualified_adjacent` | Same verified evidence for adjacent injection-moulding machinery not explicitly listed in the catalogue; injection-focused candidates also carry `application_focus=injection_moulding` and `focus_evidence` | `ready_for_human` |
| `review_required` | Missing, unverified, or conflicting evidence; needs manual review | `review_required` |
| `rejected` | Disqualifying or contradictory business-model evidence, or human rejection | `rejected` |
| `unverified` | No verifiable first-party website evidence yet | `unverified` |

Exports written by the CLI:

- `output/injection_moulding_oem_leads.csv` — injection-moulding-focused (`application_focus=injection_moulding`) verified candidates in `ready_for_human` or `approved_for_outreach`.
- `output/injection_moulding_review_queue.csv` — injection-moulding-focused verified candidates awaiting human approval (`ready_for_human`).
- `output/injection_moulding_approved_outreach.csv` — **the focused final sales/outreach list**; only injection-moulding-focused leads explicitly approved by a named human reviewer.
- `output/approved_outreach_leads.csv` — **the general final sales/outreach list**; only leads explicitly approved by a named human reviewer (`approved_for_outreach`).
- `output/human_review_queue.csv` — all verified `ready_for_human` candidates awaiting human approval.
- `output/qualified_leads.csv` — automated strict catalogue-fit evidence stage (not yet final outreach).
- `output/adjacent_injection_oem_candidates.csv` — automated adjacent injection-moulding candidates (not a catalogue-listed application).
- `output/review_candidates.csv` — unverified, review-required, rejected, and not-catalogue-fit records.
- `output/all_candidates.csv` — every discovered/processed candidate.

Do not treat the legacy `output/leads.csv` (if present) or `output/all_candidates.csv` as verified prospects. The existing `output/leads.csv` in this workspace is a legacy discovery export and has not passed the stricter catalogue qualification or human review.

Human approval is a hard gate in the store: approving a record that is not `ready_for_human` with verified evidence raises an error. Approval is bound to an evidence fingerprint; if a later crawl changes the verified evidence, the old approval is invalidated and the candidate returns to `ready_for_human` (or `review_required`). A human rejection also persists for unchanged evidence on later crawls.

## Run locally

Requires Python 3.11+.

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m oem_lead_engine.cli --sources pmmai,plastivision,indiamart --resolve-websites --max-companies 0
```

Optional local Google Maps CSV import:

```powershell
python -m oem_lead_engine.cli --sources pmmai,plastivision,indiamart,gmaps --gmaps-path "$HOME\gmapsdata" --resolve-websites --max-companies 0
```

Website discovery makes one search-engine request for each record missing a website. It is enabled in the example command and Actions workflow so PMMAI records without a site can be checked.

### Human verification loop

The review commands operate offline against the SQLite database (no crawling) and refresh all exports:

```powershell
# 1. Inspect verified evidence quotes for candidates awaiting approval
python -m oem_lead_engine.cli --list-review-queue

# 2. Open each cited first-party page and check the quote/application yourself
# 3. Record the decision under your own name
python -m oem_lead_engine.cli --approve-company "Company Name" --reviewer "Your Name" --review-notes "Checked product page quote"
python -m oem_lead_engine.cli --reject-company "Other Company" --reviewer "Your Name" --review-notes "Not a catalogue fit / duplicate"

# 4. Only approved leads appear in the final outreach lists:
#    output\approved_outreach_leads.csv            (all applications)
#    output\injection_moulding_approved_outreach.csv (injection-moulding focus only)
```

`--list-review-queue` prints each candidate's `application_focus`, OEM/fit evidence, and injection-specific `focus_evidence` alongside the evidence fingerprint so the reviewer can verify the cited quotes before approving.

You can pass multiple `--approve-company` / `--reject-company` flags, use `--db` to point at another SQLite file, set `OEM_LEAD_REVIEWER` instead of `--reviewer`, and use `--include-no-phone` if you also want phone-less candidates in CSV exports. By default, CSV exports require a phone or WhatsApp number, prioritize mobile numbers ahead of landlines and emails, and wrap `phones`/`whatsapp` values as Excel text (`="+"`) so Excel never truncates them to scientific notation (`9.19E+11`). Review events are appended to the `review_events` table for audit.

### Mobile / Web UI

Run the built-in mobile-friendly web UI locally:

```powershell
python -m oem_lead_engine.web --port 8000
```

Then open `http://127.0.0.1:8000` (or the hosted GitHub Pages site in `docs/index.html`) to view leads, filter by phone/city/product, tap to Call/WhatsApp/Email, or trigger the GitHub Actions workflow from your phone.

Useful options:

```text
--sources pmmai,plastivision,indiamart,gmaps  Sources to run (local gmaps CSV import is optional)
--cities ahmedabad,pune          IndiaMART city slugs (defaults are in config.py)
--gmaps-path ~/gmapsdata         Local Google Maps CSV file/directory for the gmaps source
--max-companies 0                Maximum unique candidates to check; 0 means all
--output-dir output              CSV output directory
--db data/leads.sqlite           SQLite database path
--resolve-websites               Try DuckDuckGo for missing official domains
--include-no-phone               Include companies without phone/WhatsApp in CSV exports
--list-review-queue              Print ready_for_human candidates and verified quotes
--approve-company NAME           Human-approve a ready_for_human candidate (repeatable)
--reject-company NAME            Record a human rejection (repeatable)
--reviewer NAME                  Reviewer recorded for approval/rejection
--review-notes TEXT              Notes recorded with approval/rejection
```

## GitHub Actions

Push this repository to GitHub, then use **Actions → Discover and enrich leads → Run workflow**. The workflow can also run every Monday. It checks all candidates by default; set a smaller `max_companies` for a smoke test. Website lookup is enabled by default.

The workflow uses no secrets. It uploads `all_candidates.csv`, `qualified_leads.csv`, `adjacent_injection_oem_candidates.csv`, `injection_moulding_oem_leads.csv`, `injection_moulding_review_queue.csv`, `injection_moulding_approved_outreach.csv`, `review_candidates.csv`, `human_review_queue.csv`, `approved_outreach_leads.csv`, and the SQLite database. Human approval is not automated in Actions: restore the cached/downloaded database locally, run the review commands above, and keep the updated database for the next run so approval/rejection fingerprint state is preserved. GitHub-hosted runner availability, minutes, cache limits, and artifact retention depend on the repository/account plan; verify current GitHub limits rather than assuming unlimited cloud execution.

## Responsible use and limitations

- Check each source's current terms, robots.txt, and permitted use before running. The HTTP client obeys robots.txt and uses a per-host delay; it does not disguise itself, work around blocks, or retry rate-limit responses. Google Maps CSV import relies on files you already have and must comply with the terms that apply to those files. If robots.txt cannot be checked, the fetcher fails closed and skips the request.
- Public directories and websites can return 403/429, change markup, or provide stale/incorrect information. A blocked source is reported and skipped.
- **Plastivision is discovery-only.** Its public exhibitor CSV linked from the exhibitor page lists names and a country/remark column, with no product category, website, or contacts. The parser keeps India-tagged rows whose names match a conservative machine keyword, splits obvious shared-booth slash entries, and excludes job-work/spares/trader names. Those candidates remain unverified until a first-party website and verified evidence exist; a trade-show listing never proves OEM status or catalogue fit.
- **Technical-spec signals are hints, not verified specifications.** Regex matches for clamping force, tie-bar spacing, screw diameter, shot weight, tonnage, injection pressure, and machine type can be incomplete or misread and are stored separately from verified `evidence_claims`. They never upgrade a candidate's qualification status.
- **Exact-quote checks use the cleaned, main-content page text** extracted by `trafilatura`/`ftfy` (or the BeautifulSoup fallback). Footer-only or boilerplate-only claims may be dropped by main-content extraction; that fails closed rather than promoting unverified evidence. Scanned PDFs are not OCR'd, so image-only brochures cannot be qualification proof.
- **Injection moulding is the primary focus, but remains `qualified_adjacent`.** The supplied catalogue does not explicitly name plastic injection-moulding machines in its visible application list, so these candidates are never relabelled as catalogue-listed `qualified` or included in `qualified_leads.csv`. A human may approve an adjacent candidate, but it stays labelled `qualified_adjacent` and appears in the dedicated `injection_moulding_*` exports only when `application_focus=injection_moulding` and the workflow status matches.
- Injection-specific focus evidence is fail-closed: **component-specific** requires a verified lubrication quote within 350 characters of a named injection-machine component (toggle, tie bars, clamping or injection unit, platens, guideways, bearings, etc.); **system-level** requires a verified explicit lubrication-system quote such as centralized/automatic oil/grease lubrication, one-shot lubrication, or progressive lubrication. Injection fallback claims without a locally verified injection component do not qualify.
- Verbatim quote verification proves only that a quote was present on the cited page at crawl time. It does not prove current buying intent, budget, or that the company actually buys lubrication equipment. A website can still be stale or misleading.
- Verified quotes are only published into `oem_evidence` / `fit_evidence` / `focus_evidence` after exact-quote verification. Failed or tampered claims remain in `evidence_claims` with an `unverified`/`contradicted` status for audit and are never promoted as proof.
- Conflicting evidence fails closed: a verified reseller/dealer, trader, moulder/job-work, used-machine, or negated-manufacturer signal rejects the candidate even if another page looked qualified. Explicit disclaimers such as “we do not offer job work” are treated as negated rejection phrases, not disqualifiers.
- A zero-row qualified, adjacent, focused, or approved export is valid: missing public proof is not filled in by guesswork.
- The current discovery sources are focused on injection-moulding machinery. Other catalogue applications need their own compliant discovery sources before they can be assessed; when found on first-party pages they remain in the general strict-fit exports with a blank `application_focus`.
- The crawler makes only a few page requests per domain, does not submit forms, and limits PDF downloads.
- Contact details are only collected when publicly present on the source pages; no inbox deliverability checks are made.
- Configure `OEM_LEAD_USER_AGENT` with a contact URL/email if you run this regularly.

## Project layout

```text
.github/workflows/run_pipeline.yml
oem_lead_engine/
  agents/
    claims.py
    extraction.py
    verification.py
  cli.py
  config.py
  entity_resolution.py
  fetcher.py
  injection_moulding.py
  models.py
  source_tiers.py
  technical_specs.py
  text_processing.py
  validation.py
  scrapers/
    gmaps.py
    tradeshows.py
  enrichment/
  storage.py
tests/
```
