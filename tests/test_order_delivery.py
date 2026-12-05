from datetime import datetime, timezone

import pandas as pd

from backend import order_delivery
from backend.delivery_model import save_model, train
from test_delivery_model import dispatch, records
from test_workflows import ADMIN, AGENT, client, extract


def test_order_lifecycle_and_date_filters(client):
    data = """order_id,customer_id,order_date,promised_date,carrier,shipping_region,order_status,dispatch_date,delivered_date
R1,C1,2025-09-01,2099-09-15,A,West,received,,
P1,C1,2025-09-02,2099-09-15,A,West,processing,,
S1,C2,2025-09-03,2099-09-15,B,East,in_transit,2025-09-04,
D1,C2,2025-09-04,2025-09-15,B,East,completed,2025-09-05,2025-09-16
L1,C3,2025-09-05,2025-09-15,A,West,,
"""
    assert extract(client, data, kind="orders", stage="preview").status_code == 200
    assert client.get("/api/orders").json()["total"] == 0
    assert extract(client, data, kind="orders").json()["imported"] == 5
    body = client.get("/api/orders").json()
    assert {row["order_id"]: row["status"] for row in body["items"]} == {
        "R1": "Received", "P1": "Processing", "S1": "Dispatched", "D1": "Delivered", "L1": "Delayed",
    }
    assert all(row["first_seen"] and row["prediction"] is None for row in body["items"])
    assert "snapshots captured at order receipt" in body["order_stage"]["reason"]
    assert body["warehouse_cutoffs"] == [] and body["active_alerts"] == 0
    selected = client.get("/api/orders?status=Processing&carrier=A&region=West&start=2025-09-02&end=2025-09-02").json()
    assert [row["order_id"] for row in selected["items"]] == ["P1"]
    assert client.get("/api/orders?start=2025-09-03&end=2025-01-01").status_code == 422
    assert client.get("/api/orders/R1/draft").status_code == 409
    assert client.get("/api/orders/L1/draft").json()["simulated"] is False


def test_prediction_import_recalculation_and_internal_alerts(client, monkeypatch, tmp_path):
    directory = tmp_path / "order-artifact"
    save_model(train(records()), directory)
    monkeypatch.setenv("NOVACART_DELIVERY_MODEL_DIR", str(directory))
    forecasts = order_delivery.model_predictions
    scored = []

    def observe(artifact, orders, cohort):
        if cohort == "new":
            scored.extend(orders)
        return forecasts(artifact, orders, cohort)

    monkeypatch.setattr(order_delivery, "model_predictions", observe)
    imported = dispatch("LIVE-FIXTURE", "2099-01-01", 1)
    sample = dispatch("SIM-FIXTURE", "2099-01-01", 1)
    fixtures = pd.DataFrame([imported, sample]).assign(
        was_late=None, outcome_known=0, promised_date="2099-01-05", is_simulated=["no", "yes"])
    assert extract(client, fixtures.to_csv(index=False), kind="dispatch").status_code == 200
    response = client.get("/api/orders?risk_level=High").json()
    rows = {row["order_id"]: row for row in response["items"]}
    first = rows["LIVE-FIXTURE"]["prediction"]
    opened = rows["LIVE-FIXTURE"]["alert_opened"]
    assert first["source"] == "New dispatch" and first["predicted_at"] and first["model_version"]
    assert response["active_alerts"] == response["simulated_alerts"] == 1
    assert response["alerts"][0]["order_id"] == "LIVE-FIXTURE"
    assert response["trend"] == [{"name": "2099-01", "count": 2}]
    assert client.get("/api/orders/SIM-FIXTURE/draft").json()["text"].startswith("Simulation only.")
    assert client.get("/api/orders?origin=simulated").json()["total"] == 1
    for _ in range(2):
        assert client.get("/api/orders").json()["active_alerts"] == 1
    assert len(scored) == 2
    # Non-model changes must not alter the score or reopen the alert.
    assert extract(client, "order_id,customer_id\nLIVE-FIXTURE,C100\n", kind="orders").status_code == 200
    row = next(row for row in client.get("/api/orders").json()["items"] if row["order_id"] == "LIVE-FIXTURE")
    assert row["prediction"] == first and row["alert_opened"] == opened and len(scored) == 2
    revised = fixtures.iloc[:1].copy()
    revised["lane_load_ratio"] = .75
    assert extract(client, revised.to_csv(index=False), kind="dispatch").status_code == 200
    row = next(row for row in client.get("/api/orders").json()["items"] if row["order_id"] == "LIVE-FIXTURE")
    assert row["prediction"]["probability"] != first["probability"]
    assert row["prediction"]["predicted_at"] > first["predicted_at"] and len(scored) == 3
    assert extract(client, "order_id,promised_date\nLIVE-FIXTURE,2099-01-09\n", kind="orders").status_code == 200
    stale = next(row for row in client.get("/api/orders").json()["items"] if row["order_id"] == "LIVE-FIXTURE")
    assert stale["prediction"] is None and "changed" in stale["prediction_note"]
    assert stale["alert_opened"] is None
    assert client.put("/api/orders/settings", json={"high_threshold": 1}, headers=AGENT).status_code == 403
    assert client.put("/api/orders/settings", json={"high_threshold": 1}, headers=ADMIN).status_code == 200
    assert client.get("/api/orders").json()["simulated_alerts"] == 0
    assert len(scored) == 3


def test_warehouse_cutoff_uses_explicit_time_zone_and_offset(client):
    sample = """order_id,order_date,warehouse_id,is_simulated
W1,2025-09-01T20:00:00Z,W-EAST,yes
W2,2025-09-01T17:00:00,W-EAST,yes
W3,2025-09-01T19:59:00Z,W-EAST,yes
"""
    assert extract(client, sample, kind="orders").status_code == 200
    assert all(row["warehouse_cutoff"]["status"] == "Not configured" for row in client.get("/api/orders").json()["items"])
    path = "/api/orders/warehouse-cutoff"
    config = {"warehouse_id": "W-EAST", "cutoff": "16:00", "timezone": "America/New_York"}
    assert client.put(path, json=config, headers=AGENT).status_code == 403
    assert client.put(path, json={**config, "timezone": "Fake/Zone"}, headers=ADMIN).status_code == 422
    assert client.put(path, json=config, headers=ADMIN).status_code == 200
    rows = {row["order_id"]: row["warehouse_cutoff"]["status"] for row in client.get("/api/orders").json()["items"]}
    assert rows == {"W1": "Same-day cutoff missed", "W2": "Not available", "W3": "Before same-day cutoff"}
    assert client.delete(path + "/W-EAST", headers=ADMIN).status_code == 200
    assert client.get("/api/orders").json()["warehouse_cutoffs"] == []


def test_offset_aware_promise_and_delivered_precedence():
    event = {"promised_date": "2026-01-10", "promised_timestamp": "2026-01-10T23:00:00-08:00"}
    now = datetime(2026, 1, 11, 5, 15, tzinfo=timezone.utc)
    assert order_delivery.lifecycle(event, now)[0] == "Received"
    assert order_delivery.lifecycle({**event, "order_status": "delivered"}, now)[0] == "Delivered"
