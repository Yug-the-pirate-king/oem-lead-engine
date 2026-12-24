from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .models import Company
from .storage import LeadStore

TOKEN_RE = re.compile(r"[a-z0-9]{2,}")
DEFAULT_MODEL_PATH = Path("data") / "lead_scorer_model.json"


def _featurize(company: Company | dict[str, str]) -> list[str]:
    get = company.get if isinstance(company, dict) else lambda k, d="": getattr(company, k, d)
    tokens: list[str] = []

    text = " ".join(
        str(get(field, "") or "")
        for field in ("company_name", "product", "oem_evidence", "fit_evidence", "evidence")
    ).lower()
    for tok in TOKEN_RE.findall(text):
        tokens.append(f"txt:{tok}")

    for src in str(get("source", "") or "").split(";"):
        src_clean = src.strip().lower()
        if src_clean:
            tokens.append(f"src:{src_clean}")

    phones = str(get("phones", "") or "")
    if phones:
        tokens.append("has:phone")
        if any(p.strip().startswith("+91") and len(p.strip()) == 13 and p.strip()[3] in "6789" for p in phones.split(";")):
            tokens.append("has:mobile")
    if get("whatsapp", ""):
        tokens.append("has:whatsapp")
    if get("emails", ""):
        tokens.append("has:email")
    if get("website", ""):
        tokens.append("has:website")
    if get("contact_person", ""):
        tokens.append("has:contact_person")
    if any(k in text for k in ("injection", "moulding machine", "molding machine", "machinery")):
        tokens.append("has:oem_keyword")
    return sorted(set(tokens))


def _derive_training_label(row: dict[str, str]) -> int | None:
    """Derive binary training label (1=high-potential OEM, 0=low-fit/rejected)."""
    wf = (row.get("workflow_status") or "").strip()
    qs = (row.get("qualification_status") or "").strip()
    if wf == "approved_for_outreach" or qs in {"qualified", "qualified_adjacent"}:
        return 1
    if qs == "rejected" or wf == "rejected":
        return 0

    has_phone = bool((row.get("phones") or "").strip() or (row.get("whatsapp") or "").strip())
    has_site_or_email = bool((row.get("website") or "").strip() or (row.get("emails") or "").strip())
    text = f"{row.get('product', '')} {row.get('evidence', '')}".lower()
    oem_signal = any(k in text for k in ("injection", "moulding machine", "molding machine", "pmmai", "manufacturer"))

    if has_phone and has_site_or_email and oem_signal:
        return 1
    if not has_phone and not has_site_or_email:
        return 0
    return None


@dataclass
class LeadScorerModel:
    vocab: list[str]
    log_prior_pos: float
    log_prior_neg: float
    log_prob_pos: dict[str, float]
    log_prob_neg: dict[str, float]
    default_pos: float
    default_neg: float
    metrics: dict[str, float]

    def predict_proba(self, company: Company | dict[str, str]) -> float:
        feats = _featurize(company)
        lp = self.log_prior_pos
        ln = self.log_prior_neg
        for f in feats:
            lp += self.log_prob_pos.get(f, self.default_pos)
            ln += self.log_prob_neg.get(f, self.default_neg)
        max_l = max(lp, ln)
        p_pos = math.exp(lp - max_l)
        p_neg = math.exp(ln - max_l)
        return p_pos / (p_pos + p_neg)

    def score(self, company: Company | dict[str, str]) -> tuple[int, str]:
        prob = self.predict_proba(company)
        score_100 = round(prob * 100)
        if score_100 >= 75:
            tier = "Hot"
        elif score_100 >= 45:
            tier = "Warm"
        else:
            tier = "Cold"
        return score_100, tier

    def save(self, path: str | Path) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(
                {
                    "vocab": self.vocab,
                    "log_prior_pos": self.log_prior_pos,
                    "log_prior_neg": self.log_prior_neg,
                    "log_prob_pos": self.log_prob_pos,
                    "log_prob_neg": self.log_prob_neg,
                    "default_pos": self.default_pos,
                    "default_neg": self.default_neg,
                    "metrics": self.metrics,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return out

    @classmethod
    def load(cls, path: str | Path) -> "LeadScorerModel":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(**data)


def _fit_nb(samples: list[tuple[list[str], int]], alpha: float = 1.0) -> LeadScorerModel:
    pos_counts: Counter[str] = Counter()
    neg_counts: Counter[str] = Counter()
    n_pos = 0
    n_neg = 0
    vocab_set: set[str] = set()

    for feats, label in samples:
        vocab_set.update(feats)
        if label == 1:
            n_pos += 1
            pos_counts.update(feats)
        else:
            n_neg += 1
            neg_counts.update(feats)

    vocab = sorted(vocab_set)
    v_size = max(1, len(vocab))
    total_pos_toks = sum(pos_counts.values())
    total_neg_toks = sum(neg_counts.values())
    total_docs = max(1, n_pos + n_neg)

    log_prior_pos = math.log((n_pos + 0.5) / (total_docs + 1.0))
    log_prior_neg = math.log((n_neg + 0.5) / (total_docs + 1.0))
    denom_pos = total_pos_toks + alpha * v_size
    denom_neg = total_neg_toks + alpha * v_size

    log_prob_pos = {tok: math.log((pos_counts[tok] + alpha) / denom_pos) for tok in vocab}
    log_prob_neg = {tok: math.log((neg_counts[tok] + alpha) / denom_neg) for tok in vocab}

    return LeadScorerModel(
        vocab=vocab,
        log_prior_pos=log_prior_pos,
        log_prior_neg=log_prior_neg,
        log_prob_pos=log_prob_pos,
        log_prob_neg=log_prob_neg,
        default_pos=math.log(alpha / denom_pos),
        default_neg=math.log(alpha / denom_neg),
        metrics={},
    )


def _load_rows(db_path: str | Path) -> list[dict[str, str]]:
    store = LeadStore(db_path)
    try:
        return [
            {k: str(v or "") for k, v in dict(r).items()}
            for r in store.connection.execute("SELECT * FROM leads").fetchall()
        ]
    finally:
        store.close()


def train_from_sqlite(
    db_path: str | Path = Path("data") / "leads.sqlite",
    model_path: str | Path = DEFAULT_MODEL_PATH,
) -> LeadScorerModel:
    rows = _load_rows(db_path)

    labeled: list[tuple[list[str], int]] = []
    for row in rows:
        label = _derive_training_label(row)
        if label is not None:
            labeled.append((_featurize(row), label))

    if len(labeled) < 4 or len({lbl for _, lbl in labeled}) < 2:
        raise ValueError("Not enough labeled positive and negative leads in SQLite to train model.")

    # 5-fold cross-validation with recall-optimized threshold (0.20)
    folds = min(5, len(labeled))
    threshold = 0.20
    correct = 0
    tp = fp = fn = 0
    for fold in range(folds):
        train_set = [s for idx, s in enumerate(labeled) if idx % folds != fold]
        val_set = [s for idx, s in enumerate(labeled) if idx % folds == fold]
        cv_model = _fit_nb(train_set, alpha=0.5)
        for feats, true_label in val_set:
            lp = cv_model.log_prior_pos + sum(cv_model.log_prob_pos.get(f, cv_model.default_pos) for f in feats)
            ln = cv_model.log_prior_neg + sum(cv_model.log_prob_neg.get(f, cv_model.default_neg) for f in feats)
            max_l = max(lp, ln)
            prob = math.exp(lp - max_l) / (math.exp(lp - max_l) + math.exp(ln - max_l))
            pred = 1 if prob >= threshold else 0
            if pred == true_label:
                correct += 1
            if pred == 1 and true_label == 1:
                tp += 1
            elif pred == 1 and true_label == 0:
                fp += 1
            elif pred == 0 and true_label == 1:
                fn += 1

    accuracy = correct / len(labeled)
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0

    model = _fit_nb(labeled, alpha=0.5)
    model.metrics = {
        "samples": float(len(labeled)),
        "positives": float(sum(lbl for _, lbl in labeled)),
        "negatives": float(sum(1 - lbl for _, lbl in labeled)),
        "cv_accuracy": round(accuracy, 4),
        "cv_precision": round(precision, 4),
        "cv_recall": round(recall, 4),
        "cv_f1": round(f1, 4),
    }
    model.save(model_path)
    return model


def main() -> None:
    parser = argparse.ArgumentParser(description="Train and run the OEM lead-scoring ML model.")
    parser.add_argument("--db", default=str(Path("data") / "leads.sqlite"))
    parser.add_argument("--model", default=str(DEFAULT_MODEL_PATH))
    parser.add_argument("--train", action="store_true", help="Train model from SQLite leads")
    parser.add_argument("--score", action="store_true", help="Score all leads in SQLite")
    args = parser.parse_args()

    if args.train or not Path(args.model).is_file():
        model = train_from_sqlite(args.db, args.model)
        print(f"Trained model saved to {args.model}")
        print(f"Metrics: {json.dumps(model.metrics)}")
    else:
        model = LeadScorerModel.load(args.model)

    if args.score:
        rows = _load_rows(args.db)
        scored = []
        for row in rows:
            s, tier = model.score(row)
            scored.append((s, tier, row["company_name"], row["phones"], row["city"]))
        scored.sort(key=lambda x: (-x[0], x[2].casefold()))
        tiers = Counter(t for _, t, _, _, _ in scored)
        print(f"Scored {len(scored)} leads -> {dict(tiers)}")
        for s, tier, name, phones, city in scored[:10]:
            print(f"  [{tier} {s:3d}] {name} ({city or 'India'}) | {phones or '-'}")


if __name__ == "__main__":
    main()
