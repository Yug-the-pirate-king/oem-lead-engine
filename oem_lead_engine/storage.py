from __future__ import annotations

import csv
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .entity_resolution import normalize_name
from .injection_moulding import INJECTION_MOULDING_FOCUS
from .models import Company, workflow_status_for
from .source_tiers import best_tier, tier_for_source
from .validation import validate_export_records

COLUMNS = tuple(Company.__dataclass_fields__)
MERGE_FIELDS = frozenset({"emails", "phones", "whatsapp", "source", "evidence"})
REVIEW_FIELDS = ("human_decision", "reviewed_by", "review_notes", "reviewed_at")
COLUMN_DEFAULTS = {
    "verification_status": "review_required",
    "qualification_status": "unverified",
    "workflow_status": "unverified",
}
DECIDABLE_STATUSES = {"qualified", "qualified_adjacent"}


class LeadStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path, timeout=30.0)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS leads (
                company_key TEXT PRIMARY KEY,
                company_name TEXT NOT NULL,
                source TEXT DEFAULT '',
                city TEXT DEFAULT '',
                product TEXT DEFAULT '',
                contact_person TEXT DEFAULT '',
                emails TEXT DEFAULT '',
                phones TEXT DEFAULT '',
                whatsapp TEXT DEFAULT '',
                website TEXT DEFAULT '',
                source_url TEXT DEFAULT '',
                profile_url TEXT DEFAULT '',
                evidence TEXT DEFAULT '',
                verification_status TEXT DEFAULT 'review_required',
                crawled_at TEXT DEFAULT ''
            )
            """
        )
        existing_columns = {
            row["name"]
            for row in self.connection.execute("PRAGMA table_info(leads)").fetchall()
        }
        for column in COLUMNS:
            if column in existing_columns or column == "company_name":
                continue
            default = COLUMN_DEFAULTS.get(column, "")
            self.connection.execute(
                f"ALTER TABLE leads ADD COLUMN {column} TEXT NOT NULL DEFAULT '{default}'"
            )
        self.connection.execute(
            """
            UPDATE leads
            SET application_focus = ?
            WHERE qualification_status = 'qualified_adjacent'
              AND (application_focus IS NULL OR TRIM(application_focus) = '')
            """,
            (INJECTION_MOULDING_FOCUS,),
        )
        missing_tiers = self.connection.execute(
            "SELECT company_key, source FROM leads "
            "WHERE source_tier IS NULL OR TRIM(source_tier) = ''"
        ).fetchall()
        for row in missing_tiers:
            tier = tier_for_source(str(row["source"] or ""))
            if tier:
                self.connection.execute(
                    "UPDATE leads SET source_tier = ? WHERE company_key = ?",
                    (tier, row["company_key"]),
                )
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS review_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_key TEXT NOT NULL,
                decision TEXT NOT NULL,
                reviewer TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                evidence_fingerprint TEXT NOT NULL DEFAULT '',
                decided_at TEXT NOT NULL
            )
            """
        )
        self.connection.commit()

    @staticmethod
    def _join(existing: str, new: str) -> str:
        old_values = [part.strip() for part in (existing or "").split(";") if part.strip()]
        new_values = [part.strip() for part in (new or "").split(";") if part.strip()]
        values = list(old_values)
        seen = {part.casefold() for part in values}
        for value in new_values:
            if value.casefold() not in seen:
                values.append(value)
                seen.add(value.casefold())
        return "; ".join(values)

    def _prepare_incoming(
        self,
        existing: dict[str, Any] | None,
        raw_incoming: dict[str, Any],
    ) -> dict[str, Any]:
        incoming = dict(raw_incoming)
        if existing is None:
            incoming["source_tier"] = best_tier(
                str(incoming.get("source_tier") or ""),
                tier_for_source(str(incoming.get("source") or "")),
            )
            if not incoming.get("workflow_status"):
                incoming["workflow_status"] = workflow_status_for(
                    str(incoming.get("qualification_status") or "")
                )
            return incoming

        for field in COLUMNS:
            if field in MERGE_FIELDS:
                incoming[field] = self._join(
                    str(existing.get(field) or ""), str(incoming.get(field) or "")
                )
            elif field in {"application_focus", "focus_evidence", "technical_specs"}:
                # Derived from the latest assessment; a blank value means the
                # fresh crawl/assessment has no such evidence.
                incoming[field] = str(incoming.get(field) or "")
            elif field == "source_tier":
                incoming[field] = best_tier(
                    str(existing.get(field) or ""),
                    str(incoming.get(field) or ""),
                    tier_for_source(str(existing.get("source") or "")),
                    tier_for_source(str(incoming.get("source") or "")),
                )
            elif field in REVIEW_FIELDS or field == "workflow_status":
                continue
            elif not incoming.get(field) and existing.get(field):
                incoming[field] = existing[field]

        if not incoming.get("workflow_status"):
            incoming["workflow_status"] = workflow_status_for(
                str(incoming.get("qualification_status") or "")
            )

        explicit_decision = str(incoming.get("human_decision") or "")
        if explicit_decision:
            return incoming

        old_decision = str(existing.get("human_decision") or "")
        old_fingerprint = str(existing.get("evidence_fingerprint") or "")
        new_fingerprint = str(incoming.get("evidence_fingerprint") or "")
        same_evidence = bool(
            new_fingerprint and old_fingerprint and new_fingerprint == old_fingerprint
        )
        if (
            same_evidence
            and old_decision == "approved"
            and incoming.get("qualification_status") in DECIDABLE_STATUSES
        ):
            incoming["workflow_status"] = "approved_for_outreach"
            incoming["qualification_reason"] = existing.get("qualification_reason") or incoming.get(
                "qualification_reason", ""
            )
            for field in REVIEW_FIELDS:
                incoming[field] = existing.get(field) or ""
        elif same_evidence and old_decision == "rejected":
            incoming["workflow_status"] = "rejected"
            incoming["qualification_status"] = "rejected"
            incoming["qualification_reason"] = existing.get("qualification_reason") or incoming.get(
                "qualification_reason", ""
            )
            for field in REVIEW_FIELDS:
                incoming[field] = existing.get(field) or ""
        else:
            # Evidence changed (or no prior approval): approval is not carried over.
            for field in REVIEW_FIELDS:
                incoming[field] = ""
            if incoming.get("workflow_status") == "approved_for_outreach":
                incoming["workflow_status"] = workflow_status_for(
                    str(incoming.get("qualification_status") or "")
                )
        return incoming

    def upsert(self, company: Company, *, commit: bool = True) -> None:
        key = normalize_name(company.company_name)
        if not key:
            return
        current = self.connection.execute(
            "SELECT * FROM leads WHERE company_key = ?", (key,)
        ).fetchone()
        existing = dict(current) if current is not None else None
        incoming = self._prepare_incoming(existing, company.to_dict())
        values = [key, *(incoming[column] for column in COLUMNS)]
        placeholders = ", ".join("?" for _ in range(len(values)))
        update_fields = ", ".join(f"{column}=excluded.{column}" for column in COLUMNS)
        self.connection.execute(
            f"""
            INSERT INTO leads (company_key, {", ".join(COLUMNS)})
            VALUES ({placeholders})
            ON CONFLICT(company_key) DO UPDATE SET {update_fields}
            """,
            values,
        )
        if commit:
            self.connection.commit()

    def upsert_many(self, companies: list[Company]) -> None:
        with self.connection:
            for company in companies:
                self.upsert(company, commit=False)

    def hydrate_from_existing(self, companies: list[Company]) -> list[Company]:
        """Reuse prior website/contact discoveries, then re-verify them this run."""
        hydrated: list[Company] = []
        reusable_fields = (
            "website",
            "profile_url",
            "city",
            "product",
            "contact_person",
            "emails",
            "phones",
            "whatsapp",
            "source",
            "source_tier",
            "evidence",
        )
        merge_fields = {"emails", "phones", "whatsapp", "source", "evidence"}
        for company in companies:
            key = normalize_name(company.company_name)
            row = self.connection.execute(
                "SELECT * FROM leads WHERE company_key = ?", (key,)
            ).fetchone()
            if row is not None:
                previous = Company.from_dict(dict(row))
                for field in reusable_fields:
                    incoming_value = getattr(company, field)
                    old_value = getattr(previous, field)
                    if field in merge_fields:
                        setattr(company, field, self._join(old_value, incoming_value))
                    elif not incoming_value and old_value:
                        setattr(company, field, old_value)
                company.source_tier = best_tier(
                    company.source_tier,
                    previous.source_tier,
                    tier_for_source(company.source),
                )
            hydrated.append(company)
        return hydrated

    def get_company(self, company_name: str) -> Company | None:
        key = normalize_name(company_name)
        if not key:
            return None
        row = self.connection.execute(
            "SELECT * FROM leads WHERE company_key = ?", (key,)
        ).fetchone()
        return Company.from_dict(dict(row)) if row is not None else None

    def list_review_queue(self) -> list[Company]:
        rows = self.connection.execute(
            """
            SELECT * FROM leads
            WHERE workflow_status = 'ready_for_human'
              AND qualification_status IN ('qualified', 'qualified_adjacent')
            ORDER BY (phones = '') ASC, (whatsapp = '') ASC, (emails = '') ASC,
                     company_name COLLATE NOCASE
            """
        ).fetchall()
        return [Company.from_dict(dict(row)) for row in rows]

    def _record_review_event(
        self,
        company_key: str,
        decision: str,
        reviewer: str,
        notes: str,
        fingerprint: str,
        decided_at: str,
    ) -> None:
        self.connection.execute(
            """
            INSERT INTO review_events
                (company_key, decision, reviewer, notes, evidence_fingerprint, decided_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (company_key, decision, reviewer, notes, fingerprint, decided_at),
        )
        self.connection.commit()

    def review_history(self, company_name: str) -> list[dict[str, Any]]:
        key = normalize_name(company_name)
        rows = self.connection.execute(
            "SELECT * FROM review_events WHERE company_key = ? ORDER BY id ASC", (key,)
        ).fetchall()
        return [dict(row) for row in rows]

    def approve_lead(self, company_name: str, *, reviewer: str, notes: str = "") -> Company:
        reviewer = (reviewer or "").strip()
        if not reviewer:
            raise ValueError("A named reviewer is required to approve a lead.")
        company = self.get_company(company_name)
        if company is None:
            raise ValueError(f"No stored candidate matched {company_name!r}.")
        if (
            company.workflow_status not in {"ready_for_human", "approved_for_outreach"}
            or company.qualification_status not in DECIDABLE_STATUSES
            or not company.evidence_fingerprint
        ):
            raise ValueError(
                f"Cannot approve {company.company_name!r}: qualification_status="
                f"{company.qualification_status!r}, workflow_status={company.workflow_status!r}. "
                "Only verified evidence-backed candidates in ready_for_human can be approved."
            )
        decided_at = datetime.now(UTC).isoformat(timespec="seconds")
        company.human_decision = "approved"
        company.workflow_status = "approved_for_outreach"
        company.reviewed_by = reviewer
        company.review_notes = (notes or "").strip()
        company.reviewed_at = decided_at
        self.upsert(company)
        self._record_review_event(
            normalize_name(company.company_name),
            "approved",
            reviewer,
            company.review_notes,
            company.evidence_fingerprint,
            decided_at,
        )
        return company

    def reject_lead(self, company_name: str, *, reviewer: str, notes: str = "") -> Company:
        reviewer = (reviewer or "").strip()
        if not reviewer:
            raise ValueError("A named reviewer is required to reject a lead.")
        company = self.get_company(company_name)
        if company is None:
            raise ValueError(f"No stored candidate matched {company_name!r}.")
        decided_at = datetime.now(UTC).isoformat(timespec="seconds")
        previous_reason = company.qualification_reason
        previous_decision = company.human_decision
        reason = f"Rejected by human reviewer ({reviewer}): {(notes or '').strip() or 'no notes'}."
        if previous_reason and previous_decision != "rejected":
            reason = f"{reason} Automated assessment: {previous_reason}"
        company.human_decision = "rejected"
        company.workflow_status = "rejected"
        company.qualification_status = "rejected"
        company.qualification_reason = reason
        company.reviewed_by = reviewer
        company.review_notes = (notes or "").strip()
        company.reviewed_at = decided_at
        self.upsert(company)
        self._record_review_event(
            normalize_name(company.company_name),
            "rejected",
            reviewer,
            company.review_notes,
            company.evidence_fingerprint,
            decided_at,
        )
        return company

    def export_csv(
        self,
        path: str | Path,
        *,
        statuses: tuple[str, ...] | None = None,
        workflow_statuses: tuple[str, ...] | None = None,
        application_focus: str | None = None,
        require_phone: bool = False,
    ) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        clauses: list[str] = []
        params: list[str] = []
        if statuses:
            clauses.append(
                f"qualification_status IN ({', '.join('?' for _ in statuses)})"
            )
            params.extend(statuses)
        if workflow_statuses:
            clauses.append(f"workflow_status IN ({', '.join('?' for _ in workflow_statuses)})")
            params.extend(workflow_statuses)
        if application_focus is not None:
            clauses.append("application_focus = ?")
            params.append(application_focus)
        if require_phone:
            clauses.append("(phones != '' OR whatsapp != '')")
        if not workflow_statuses:
            clauses.append("workflow_status != 'done'")
        where_clause = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.connection.execute(
            f"SELECT {', '.join(COLUMNS)} FROM leads{where_clause} "
            "ORDER BY (phones = '') ASC, (whatsapp = '') ASC, (emails = '') ASC, "
            "company_name COLLATE NOCASE",
            tuple(params),
        ).fetchall()
        raw_records = [dict(row) for row in rows]
        validate_export_records(raw_records)
        rows_out: list[dict[str, object]] = []
        for record in raw_records:
            for col in ("phones", "whatsapp"):
                val = str(record.get(col) or "")
                if val and '"' not in val:
                    # Prevent Excel from converting +91xxxxxxxxxx into 9.19E+11 scientific notation.
                    record[col] = f'="{val}"'
            rows_out.append(record)
        try:
            with output.open("w", newline="", encoding="utf-8-sig") as stream:
                writer = csv.DictWriter(stream, fieldnames=COLUMNS)
                writer.writeheader()
                writer.writerows(rows_out)
            return output
        except PermissionError:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            fallback = output.with_name(f"{output.stem}_{stamp}{output.suffix}")
            with fallback.open("w", newline="", encoding="utf-8-sig") as stream:
                writer = csv.DictWriter(stream, fieldnames=COLUMNS)
                writer.writeheader()
                writer.writerows(rows_out)
            return fallback

    @staticmethod
    def _sort_emails_domain_first(emails: list[str]) -> list[str]:
        free = ("gmail.com", "yahoo.com", "yahoo.co.in", "hotmail.com", "outlook.com", "rediffmail.com")
        return sorted(
            set(emails),
            key=lambda e: (1 if e.partition("@")[2] in free else 0, e),
        )

    def export_dialer_csv(
        self,
        path: str | Path,
        *,
        max_phones_per_company: int = 2,
    ) -> Path:
        """Export deduplicated, dialer-ready rows capped to max_phones_per_company direct numbers."""
        from .decision_log import log_decision
        from .enrichment.contacts import is_direct_indian_mobile, is_virtual_pns
        from .scrapers.common import evaluate_product_list, valid_email
        from .scrapers.gmaps import _NON_IMM_MACHINE_RE

        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        rows = self.connection.execute(
            f"SELECT {', '.join(COLUMNS)} FROM leads "
            "WHERE (phones != '' OR whatsapp != '') "
            "AND qualification_status != 'rejected' "
            "AND workflow_status != 'done' "
            "ORDER BY (phones = '') ASC, (whatsapp = '') ASC, (emails = '') ASC, "
            "company_name COLLATE NOCASE"
        ).fetchall()

        seen_phones: set[str] = set()
        seen_emails: set[str] = set()
        dialer_rows: list[tuple[int, int, dict[str, str]]] = []
        fieldnames = ("Name", "Phone", "Email")

        giant_mnc_tokens = (
            "milacron", "shibaura", "toshiba", "windsor", "ferromatik",
            "haitian", "engel", "arburg", "sumitomo", "kraussmaffei",
            "husky", "nissei", "negri bossi", "electronica",
        )

        for row in rows:
            rec = {col: str(row[col] or "") for col in COLUMNS}
            imm_text = f"{rec['company_name']} {rec['product']} {rec['evidence']} {rec.get('oem_evidence', '')}"
            if _NON_IMM_MACHINE_RE.search(imm_text) and "injection" not in imm_text.lower():
                log_decision(
                    stage="export_dialer",
                    company_name=rec["company_name"],
                    source=rec["source"],
                    decision="drop",
                    reason="Non-IMM machinery keyword in dialer export check",
                    evidence_url=rec["source_url"] or rec["website"],
                )
                continue
            if rec.get("crawled_at") and rec.get("verification_status") == "review" and not rec.get("oem_evidence"):
                # Website was crawled and failed IMM manufacturer verification.
                product_ok, _ = evaluate_product_list(rec["product"], company_context=rec["company_name"])
                if not product_ok:
                    log_decision(
                        stage="export_dialer",
                        company_name=rec["company_name"],
                        source=rec["source"],
                        decision="drop",
                        reason="unconfirmed_after_website_crawl",
                        evidence_url=rec["website"] or rec["source_url"],
                    )
                    continue
            kept, reason = evaluate_product_list(
                "; ".join(filter(None, [rec["product"], rec.get("oem_evidence", "")])),
                company_context=f"{rec['company_name']} {rec['evidence']}",
            )
            if not kept:
                log_decision(
                    stage="export_dialer",
                    company_name=rec["company_name"],
                    source=rec["source"],
                    decision="drop",
                    reason=reason,
                    evidence_url=rec["source_url"] or rec["website"],
                )
                continue
            raw_emails = [
                e.strip().lower()
                for e in rec["emails"].split(";")
                if e.strip() and valid_email(e.strip().lower())
            ]
            # Dedupe companies sharing the exact same non-generic email (e.g. Kashyap + MK5).
            if raw_emails and any(e in seen_emails for e in raw_emails):
                continue

            raw_nums = [
                p.strip()
                for p in f"{rec['whatsapp']};{rec['phones']}".split(";")
                if p.strip()
            ]
            unique_nums: list[str] = []
            for n in raw_nums:
                if n not in unique_nums and n not in seen_phones:
                    unique_nums.append(n)

            direct_mobiles = [n for n in unique_nums if is_direct_indian_mobile(n)]
            other_valid = [
                n for n in unique_nums
                if not is_direct_indian_mobile(n)
                and not (len(n) == 13 and n.startswith("+916") and n[4] in "6789")
            ]
            chosen = direct_mobiles[:max_phones_per_company]
            if not chosen and other_valid:
                chosen = other_valid[:1]
            if not chosen:
                continue

            seen_emails.update(raw_emails)
            clean_email_str = "; ".join(self._sort_emails_domain_first(raw_emails))
            is_mnc = 1 if any(tok in rec["company_name"].casefold() for tok in giant_mnc_tokens) else 0
            for num in chosen:
                seen_phones.add(num)
                is_direct = 0 if is_direct_indian_mobile(num) else (1 if is_virtual_pns(num) else 2)
                dialer_rows.append(
                    (
                        is_direct,
                        is_mnc,
                        {
                            "Name": rec["company_name"],
                            "Phone": num,
                            "Email": clean_email_str,
                        },
                    )
                )

        # Rank direct mobiles and mid-sized regional OEMs above giant MNCs/conglomerates.
        dialer_rows.sort(key=lambda item: (item[0], item[1], item[2]["Name"].casefold()))
        final_rows = [item[2] for item in dialer_rows]
        try:
            with output.open("w", newline="", encoding="utf-8-sig") as stream:
                writer = csv.DictWriter(stream, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(final_rows)
            return output
        except PermissionError:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            fallback = output.with_name(f"{output.stem}_{stamp}{output.suffix}")
            with fallback.open("w", newline="", encoding="utf-8-sig") as stream:
                writer = csv.DictWriter(stream, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(final_rows)
            return fallback

    def import_dialer_results(self, rows: list[dict[str, str]]) -> dict[str, int]:
        """Ingest AI dialer outcome rows (Name, Phone, Lead Status, Classification, Q1-Q4, Last Call Summary)."""
        updated = 0
        rejected = 0
        warm = 0
        for row in rows:
            name = str(row.get("Name") or row.get("Company") or "").strip()
            if not name:
                continue
            company = self.get_company(name)
            if company is None:
                continue
            stage = str(row.get("Stage") or row.get("stage") or "").strip().lower()
            lead_status = str(row.get("Lead Status") or "").strip().lower()
            classification = str(row.get("Classification") or "").strip().lower()
            q1 = str(row.get("Q1: Does the company manufacture Injection Moulding Machines?") or "").strip().lower()
            summary = str(row.get("Last Call Summary") or "").strip()
            followup = str(row.get("Follow-up Date") or "").strip()

            hot_stages = {"technical discussion", "quotation sent", "quotation follow up", "payment", "order delivered", "converted"}
            warm_stages = {"right company target", "right person contact number", "right person name"}

            if stage == "lost" or classification == "lost" or q1 == "no" or (lead_status == "not_interested" and classification not in {"warm", "hot"}):
                company.qualification_status = "rejected"
                company.workflow_status = "rejected"
                rejected += 1
            elif stage in hot_stages or classification == "hot":
                company.qualification_status = "qualified_adjacent"
                company.workflow_status = "approved_for_outreach"
                warm += 1
            elif stage in warm_stages or classification == "warm" or q1 == "yes":
                if company.qualification_status in {"unverified", "review_required"}:
                    company.qualification_status = "qualified_adjacent"
                    company.workflow_status = "ready_for_human"
                warm += 1

            note_parts = [p for p in [summary, f"Follow-up: {followup}" if followup else ""] if p]
            if note_parts:
                note = "Dialer outcome: " + " | ".join(note_parts)
                company.evidence = self._join(company.evidence, note)
                company.qualification_reason = note
            self.upsert(company, commit=False)
            updated += 1
        self.connection.commit()
        return {"updated": updated, "warm": warm, "rejected": rejected}

    def mark_done(self, company_names: list[str] | None = None) -> int:
        """Mark specified companies (or all phone-backed active leads) as workflow_status='done'."""
        with self.connection:
            if company_names:
                count = 0
                for name in company_names:
                    key = normalize_name(name)
                    if not key:
                        continue
                    cur = self.connection.execute(
                        "UPDATE leads SET workflow_status = 'done', human_decision = 'done' WHERE company_key = ?",
                        (key,),
                    )
                    count += cur.rowcount
                return count
            cur = self.connection.execute(
                "UPDATE leads SET workflow_status = 'done', human_decision = 'done' "
                "WHERE (phones != '' OR whatsapp != '') AND workflow_status != 'done'"
            )
            return cur.rowcount

    def close(self) -> None:
        self.connection.close()
