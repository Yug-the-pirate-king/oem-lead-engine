from __future__ import annotations

import csv
import logging
from dataclasses import asdict, dataclass
from pathlib import Path

logger = logging.getLogger("oem_lead_engine.decisions")


@dataclass(slots=True)
class DecisionEntry:
    stage: str
    company_name: str
    source: str
    decision: str  # "keep" or "drop"
    reason: str
    evidence_url: str = ""


class DecisionLogger:
    """Collects per-company keep/drop decisions across scraping, crawling, and export."""

    FIELDNAMES = ("stage", "company_name", "source", "decision", "reason", "evidence_url")

    def __init__(self) -> None:
        self.entries: list[DecisionEntry] = []

    def clear(self) -> None:
        self.entries.clear()

    def record(
        self,
        *,
        stage: str,
        company_name: str,
        source: str,
        decision: str,
        reason: str,
        evidence_url: str = "",
    ) -> DecisionEntry:
        entry = DecisionEntry(
            stage=stage,
            company_name=company_name,
            source=source,
            decision=decision,
            reason=reason,
            evidence_url=evidence_url,
        )
        self.entries.append(entry)
        logger.info(
            "[%s] %s (%s) -> %s: %s%s",
            stage,
            company_name,
            source,
            decision.upper(),
            reason,
            f" [{evidence_url}]" if evidence_url else "",
        )
        return entry

    def export_csv(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=self.FIELDNAMES)
            writer.writeheader()
            for entry in self.entries:
                writer.writerow(asdict(entry))
        return output


_DEFAULT_LOGGER = DecisionLogger()


def get_decision_logger() -> DecisionLogger:
    return _DEFAULT_LOGGER


def log_decision(
    *,
    stage: str,
    company_name: str,
    source: str,
    decision: str,
    reason: str,
    evidence_url: str = "",
) -> DecisionEntry:
    return _DEFAULT_LOGGER.record(
        stage=stage,
        company_name=company_name,
        source=source,
        decision=decision,
        reason=reason,
        evidence_url=evidence_url,
    )
