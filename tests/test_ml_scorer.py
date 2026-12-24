from pathlib import Path

from oem_lead_engine.ml_scorer import LeadScorerModel, train_from_sqlite
from oem_lead_engine.models import Company
from oem_lead_engine.storage import LeadStore


def test_train_and_score_from_sqlite(tmp_path: Path) -> None:
    db_path = tmp_path / "leads.sqlite"
    model_path = tmp_path / "model.json"
    store = LeadStore(db_path)
    try:
        store.upsert_many(
            [
                Company(
                    company_name="Alpha Injection Machines Pvt Ltd",
                    source="pmmai; gmaps",
                    product="Plastic Injection Moulding Machine",
                    phones="+919825011223",
                    emails="sales@alphaimm.in",
                    website="https://alphaimm.in",
                    evidence="PMMAI member-directory product field matched injection-moulding machine",
                ),
                Company(
                    company_name="Beta Machinery Works",
                    source="indiamart_biz10; gmaps",
                    product="Vertical Injection Molding Machine",
                    phones="+919876543210",
                    website="https://betamachinery.in",
                    evidence="IndiaMART biz=10 manufacturer-filtered category listing",
                ),
                Company(
                    company_name="Gamma Job Work Moulders",
                    source="indiamart_biz10",
                    product="Custom plastic moulding job work",
                    qualification_status="rejected",
                ),
                Company(
                    company_name="Delta Empty Lead",
                    source="indiamart_biz10",
                    product="Plastic parts",
                ),
            ]
        )
    finally:
        store.close()

    model = train_from_sqlite(db_path, model_path)
    assert model_path.is_file()
    assert model.metrics["samples"] == 4.0

    reloaded = LeadScorerModel.load(model_path)
    high_score, high_tier = reloaded.score(
        Company(
            company_name="Alpha Injection Machines Pvt Ltd",
            source="pmmai; gmaps",
            product="Plastic Injection Moulding Machine",
            phones="+919825011223",
            emails="sales@alphaimm.in",
            website="https://alphaimm.in",
        )
    )
    low_score, _ = reloaded.score(
        Company(
            company_name="Delta Empty Lead",
            source="indiamart_biz10",
            product="Plastic parts",
        )
    )
    assert high_score > low_score
    assert high_tier in {"Hot", "Warm"}
