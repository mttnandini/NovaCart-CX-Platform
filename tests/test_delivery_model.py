import pandas as pd
import pytest

from backend.delivery_model import RAW_FEATURES, evaluate, model_facts, predict_new, prepare_features, save_model, train
from test_workflows import ADMIN, client, extract, upload


def dispatch(ident, date, label=0, **overrides):
    return dict(order_id=ident, order_date=date, dispatch_date=date, order_amount=20, discount_amount=0,
                items=1, is_first_order=0, account_age_days=365, lane_load_ratio=.75 if label == 0 else 1.15,
                main_category="Bedding & Bath", carrier="Atlas Parcel" if label == 0 else "Pinnacle Courier",
                service_level="Standard", shipping_region="Midwest", outcome_known=1, was_late=label, **overrides)


def records():
    return pd.DataFrame([
        dispatch("001", "2025-09-01", 0), dispatch("002", "2025-09-02", 1),
        dispatch("003", "2025-09-03", 0), dispatch("004", "2025-09-04", 1),
        dispatch("005", "2025-10-01", 0), dispatch("006", "2025-10-02", 1),
    ])


def test_features_match_reference_without_outcome_leakage():
    source = records()
    source["dispatch_days"] = 99
    source["dispatch_on_the_hour"] = 1
    source["delivered_date"] = "2025-12-30"
    source["order_status"] = "delivered"
    source.loc[0, "dispatch_date"] = "2025-09-03T02:00:00-04:00"
    source.loc[0, "order_date"] = "2025-09-01T23:59:00-04:00"
    clean = prepare_features(source)
    artifact = train(source)
    facts = model_facts(clean, artifact["categories"], artifact["amount_cutoff"])
    assert clean.loc[0, "dispatch_whole_days"] == 2
    assert set(RAW_FEATURES).isdisjoint({"was_late", "outcome_known", "dispatch_days", "dispatch_on_the_hour", "delivered_date"})
    altered = source.assign(was_late=1 - source.was_late, delivered_date="2001-01-01",
                            dispatch_days=1000, dispatch_on_the_hour=0, order_status="late")
    assert clean.equals(prepare_features(altered))
    assert facts.equals(model_facts(prepare_features(altered), artifact["categories"], artifact["amount_cutoff"]))


def test_training_and_prediction_handle_changed_schema_and_classes(tmp_path):
    source = records()
    artifact = train(source)
    assert artifact["training_count"] == 4 and set(artifact["historical"]) == {"005", "006"}
    assert evaluate(artifact, .10)["auc"] == 1
    revised = source.copy()
    revised.loc[4:, "carrier"] = "Unseen carrier"
    revised.loc[4:, "was_late"] = 0
    single_class = train(revised)
    assert evaluate(single_class, .10)["auc"] is None
    assert evaluate(single_class, .10)["false_alarms"] is not None
    assert evaluate(train(source.iloc[:4]), .10)["missed_late"] is None
    for invalid in (source.drop(columns="lane_load_ratio"), source.iloc[:0],
                    source.assign(order_id="duplicate"), source.assign(was_late=1)):
        with pytest.raises(ValueError):
            train(invalid)
    first = save_model(artifact, tmp_path)
    second = save_model(artifact, tmp_path)
    assert first != second and first.is_file() and second.is_file()
    new = dispatch("007", "2026-01-01", 1)
    new["carrier"] = "Unseen"
    inputs = {"007": new, "004": new, "bad": {"carrier": "Unseen"}, "old": dispatch("old", "2025-09-01")}
    scores = predict_new(artifact, inputs)
    assert scores.keys() == {"007"} and 0 <= scores["007"] <= 1


def test_dashboard_separates_holdout_new_and_ticket_joins(client, monkeypatch, tmp_path):
    artifact = train(records())
    directory = tmp_path / "trained"
    model = save_model(artifact, directory)
    assert client.get("/api/delivery-risk").json()["status"] == "Not configured"
    monkeypatch.setenv("NOVACART_DELIVERY_MODEL_DIR", str(directory))
    assert client.get("/api/delivery-risk").json()["evaluation"]["tested"] == 2
    actual = records()
    actual.loc[len(actual)] = dispatch("007", "2026-01-01", 1)
    actual.loc[len(actual)] = dispatch("008", "2026-01-02")
    actual.loc[6:, ["outcome_known", "was_late"]] = [0, None]
    actual.loc[7, "lane_load_ratio"] = None
    actual.loc[len(actual)] = dispatch("005-mismatch", "2025-10-01")
    assert extract(client, actual.to_csv(index=False), kind="dispatch").status_code == 200
    assert upload(client, "feedback_id,order_id,text\nT1,007,Wrong item\nT2,007,Package delayed\nT3,005-mismatch,Package delayed\n").status_code == 200
    summary = client.get("/api/delivery-risk").json()
    assert summary["model_version"] == model.stem
    assert summary["total_dispatched"] == 9 and summary["linked"] == 3
    assert summary["model_counts"] == {"historical": 2, "new": 1}
    assert sum(item["count"] for item in summary["distribution"]) == 3
    assert summary["region"][0]["name"] == "Midwest"
    only_new = client.get("/api/delivery-risk?cohort=new&threshold=0").json()
    assert only_new["high_risk"] == 1 and only_new["rows"][0]["investigation"]
    assert only_new["evaluation"]["missed_late"] == 0
    assert client.get("/api/delivery-risk?cohort=historical&threshold=1").json()["evaluation"]["false_alarms"] == 0
    assert client.get("/api/delivery-risk?threshold=1.2").status_code == 422
    for ident in ("T1", "T2"):
        ticket = client.get("/api/tickets/" + ident).json()
        assert ticket["delivery_risk"]["order_id"] == "007"
        assert ticket["delivery_risk"]["source"] == "New dispatch"
    assert client.get("/api/tickets/T3").json()["delivery_risk"] is None
    assert client.get("/api/tickets").json()["total"] == 3
    assert client.get("/api/reports/pdf").content.startswith(b"%PDF")
