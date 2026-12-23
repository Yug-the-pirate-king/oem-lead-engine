# Catalogue-based prospect qualification

## Catalogue studied

The supplied JainTech Import & Export / JainTech Hydrolub catalogue presents centralized oil/grease lubrication products, including automatic oil-recirculation units, manual grease and hand-operated oil pumps, progressive distributor blocks, metering injectors, manifolds, hoses, tubes, and fittings. It says the centralized systems are suited to:

- Machine tools; packaging equipment; rubber-mixing machines
- Food-processing, woodworking, paper/pulp-processing, and stone-processing machines
- Presses and hammers; calendaring machines; sheet-metal-working machines
- Pharmaceutical and textile machinery; pouch-packaging and printing machines
- Die-casting machines; kneaders/mixing machines; knitting machines
- Shearing/press brakes; rod mills; steel-rolling mills; galvanizing plants; sugar mills

The catalogue specifically describes supplying grease/oil to bearings and moving parts through lubrication points. It does **not** explicitly name plastic injection-moulding machines in the visible application list. Injection-moulding machinery is therefore the pipeline's primary commercial/evidence focus, but it is honestly classified as `qualified_adjacent` rather than catalogue-listed `qualified`, and is not accepted merely because a company makes injection machines.

## Strict automated acceptance rule

A company reaches `qualification_status = qualified` or `qualified_adjacent` only when crawlable, non-directory, first-party website pages provide all of the following:

1. A match between the company identity and the website.
2. A manufacturer/build statement tied closely to one of its machine products (not just “supplier” or an IndiaMART `biz=10` label).
3. A machine application named in the catalogue. Injection-moulding machinery is an adjacent exception, not a catalogue-listed application.
4. Explicit lubrication evidence on the same first-party page: centralized/automatic oil/grease lubrication, one-shot/progressive lubrication, grease/lubrication points or circuits, a lubrication unit/system, or a local fallback quote near a named lubricated component. For injection-moulding machinery the fallback component vocabulary also includes injection-specific parts such as toggle, tie bars, clamping unit, injection unit, platens, ejector pins, and mould height.

For injection-moulding candidates, a separate injection focus classification is required: **component-specific** (verified lubrication quote within 350 characters of a named injection-machine component) or **system-level** (verified explicit lubrication-system quote, with no component-specific link required). Focus is stored in `application_focus` / `focus_evidence` only after verification; a fresh non-injection assessment clears stale focus.

Part moulders, job-work providers, used-machine dealers, resellers, 3D-printing businesses, unrelated product sellers, and JainTech/JTHL itself are excluded. Records that look plausible but lack one of the proof points are not counted as qualified.

## Structured claims and independent verification

Each assessment converts first-party page text into structured `EvidenceClaim` records serialized in `evidence_claims`: `claim_type` (`identity`, `oem`, `catalogue_application`, `lubrication_evidence`, or `rejection_signal`), `value`, `source_url`, `exact_quote`, `segment`, extraction position, `status` (`extracted`, `verified`, `unverified`, or `contradicted`), `agent`, and `verification_note`.

The baseline rules above act as a safety floor. The evidence-verification agents can reject or downgrade that baseline but never upgrade a baseline non-qualification. Their results are stored as JSON in `verification_report`.

1. **Quote verifier** — normalizes whitespace and requires each claim's `exact_quote` to occur verbatim on the cited `source_url`. The source URL must be one of the crawled first-party pages and must share the company's official website host (not a directory). Claims failing this check are marked `unverified` and are never published into `oem_evidence`, `fit_evidence`, or `focus_evidence`.
2. **Identity verifier** — requires a quote-verified identity claim. The quote must contain the full company name, or distinctive company-name tokens must match the website host, or at least two distinctive tokens must occur together. Directory hosts and missing websites fail.
3. **OEM verifier** — requires a quote-verified manufacturer statement. The quote itself must contain manufacturer language, and the text immediately before the phrase is checked for negation (`not`, `never`, `no longer`, `isn't`, `do not`, etc., excluding “not only”). Negated manufacturer claims are marked `contradicted`.
4. **Catalogue-fit verifier** — requires quote-verified OEM, catalogue application, and lubrication claims on the **same page**, with the application within `PROXIMITY_CHARS = 1400` normalized characters of both a manufacturer claim and a lubrication claim. The application quote must match its labelled catalogue pattern; explicit lubrication quotes must match lubrication evidence (`centralized/automatic oil/grease lubrication`, `lubrication systems/pumps/points/lines/circuits/units`, `one-shot/progressive lubrication`, `grease lubrication/points/systems`, etc.); fallback component-adjacent lubrication must be within 350 characters of a named lubricated component. On injection-moulding pages the fallback component set expands to injection-specific parts (toggle, tie bars, clamping unit, injection unit, platens, ejector pins, etc.). Injection-moulding machinery passes only as `qualified_adjacent`, and only when a verified injection focus can be classified as `component_specific` or `system_level`; the focus details (level, matched components, explicit-system flag, source URL, quotes) are included in `verification_report`.
5. **Adversarial rejection verifier** — scans for disqualifying business-model signals (moulder/job-work/services, 3D printing, used/refurbished machines), reseller/dealer/trader language, the catalogue supplier (JainTech/JTHL domains and name tokens), and negated manufacturer language. A verified disqualifier or conflict rejects the candidate even if another page looks qualified. A rejection phrase that is itself negated in context (for example, “we do not offer job work”) is marked `contradicted` and is not treated as disqualifying.

Conflicts and missing proof fail closed: quote failures, identity/OEM/fit failures, or baseline/verifier disagreement produce `review_required`. Explicit disqualifying or conflicting evidence produces `rejected`.

## Discovery metadata, resolution, and export validation

These layers improve discovery quality and auditability. None of them can substitute for the verified first-party evidence required above.

- **Source tiers.** Every candidate carries a discovery `source_tier`: `association_directory` (e.g. PMMAI), `trade_show` (Plastivision exhibitor CSV), `b2b_marketplace` (IndiaMART `biz=10`), `government_trade_data`, `geo_cluster` (local Google Maps CSV), or `direct_search`. Priority is association directory → trade show → B2B marketplace → government/trade data → geo cluster → direct search. When records merge, the highest-signal tier is kept. Tier affects discovery prioritization only; it never raises `qualification_status`.
- **Plastivision trade-show source.** The public exhibitor CSV linked from the Plastivision exhibitor page has only an exhibitor name and a country/remark column. The parser keeps rows tagged `INDIA`, splits obvious shared-booth names on slashes, applies a conservative machinery-name keyword hint, and excludes job-work/spares/trader names. Results are created as `unverified` with a trade-show evidence note; they still need a non-directory official website, contacts, and full first-party verification.
- **Conservative entity resolution.** Names are normalized for case, punctuation, and common legal suffixes (`Pvt Ltd`, `Private Limited`, `LLP`, `Corporation`, etc.). Exact/legal-suffix matches merge. Fuzzy name matches (`rapidfuzz` WRatio ≥ 85) merge **only** when corroborated by a shared non-directory website host, shared non-free corporate email domain, or shared phone number; shared free-mail domains (`gmail.com`, etc.) and names alone do not corroborate a merge. Ambiguous fuzzy candidates remain separate. Merging unions sources, emails, phones, WhatsApp, evidence, discovered fields, `source_tier`, and `technical_specs`.
- **Technical-spec signals.** `technical_specs` JSON records regex-detected machine-parameter snippets: clamping force/tonnage in ton or kN, tie-bar spacing, screw diameter, shot weight/size/capacity, injection pressure, and toggle/servo-hydraulic/all-electric machine-type language. Snippets are also echoed in `verification_report`. They are discovery/classification hints only and never replace verified OEM, application, or lubrication claims; regex extraction can miss or misread specifications.
- **Clean text extraction.** HTML main-content text is extracted with `trafilatura` after `ftfy` mojibake repair, falling back to cleaned BeautifulSoup text when extraction is too short. PDF text is taken from up to the first four pages and cleaned. Exact-quote verification runs against that same extracted text, so dropped boilerplate or a failed match fails closed rather than being guessed.
- **Schema/output validation.** Before a CSV is written, `validation.py` checks the records included in that export: non-empty company name and source, allowed qualification/workflow statuses, valid email addresses and `+91` phone/WhatsApp numbers, and for `qualified`/`qualified_adjacent` records a usable `evidence_fingerprint`, structured `evidence_claims` JSON, `verification_report` JSON, `oem_evidence`, and `fit_evidence`. `qualified_adjacent` also requires `application_focus` and `focus_evidence`; `approved_for_outreach` requires `human_decision=approved`, a named `reviewed_by`, and `reviewed_at`; decidable qualifications must be `ready_for_human` or `approved_for_outreach`; rejected workflow status requires rejected qualification. Violations raise `DataValidationError` and abort that export instead of emitting invalid rows.
- **Legacy database migration.** Opening a database adds new columns and backfills missing `source_tier` values from stored source strings. Existing rows keep their qualification status; legacy exports are not retroactively treated as verified.

## Human verification boundary

Automated qualification never authorizes outreach. Workflow status is derived as follows:

- `qualified` / `qualified_adjacent` → `workflow_status = ready_for_human`
- `review_required` → `workflow_status = review_required`
- `rejected` → `workflow_status = rejected`
- no verified evidence yet → `workflow_status = unverified`

Only `workflow_status = approved_for_outreach` records are written to `output/approved_outreach_leads.csv`, the general final outreach list. The injection-moulding-focused exports are filtered by `application_focus=injection_moulding`:

- `injection_moulding_oem_leads.csv` — `qualified_adjacent` injection-focus leads in `ready_for_human` or `approved_for_outreach`.
- `injection_moulding_review_queue.csv` — injection-focus leads awaiting human approval (`ready_for_human`).
- `injection_moulding_approved_outreach.csv` — injection-focus leads explicitly approved for outreach (`approved_for_outreach`), the final focused outreach list.

A human approves a candidate by name with `--approve-company NAME --reviewer REPORTER`, and may reject with `--reject-company NAME`. The store refuses approval unless the record is `ready_for_human` with a verified `qualified`/`qualified_adjacent` status, a non-empty evidence fingerprint, and a named reviewer. Focus does not bypass human approval.

The evidence fingerprint hashes the qualification status plus all verified claims' type, segment, value, source URL, and exact quote. Approval is carried across later crawls **only** when the freshly verified fingerprint matches. Changed evidence invalidates the prior approval and returns the record to the human review queue. A human rejection is likewise retained for unchanged evidence and can only be revisited when the evidence changes or a reviewer acts on a fresh assessment. Decisions are appended to the `review_events` audit table.

By default CSV exports omit candidates without a phone or WhatsApp number, including the dedicated injection-moulding exports; use `--include-no-phone` if phone-less leads are desired. This filter can hide an approved lead from the final CSV, so check the CLI counts if an approval does not appear in the exported file.

This is intentionally high precision and can return zero. A website can still be stale or misleading, and exact-quote verification only proves the quote was present on the cited page at crawl time. “Qualified” or “approved” is not a 100% guarantee of purchasing intent or future orders; human reviewers must still judge commercial fit and verify current contact details before outreach.
