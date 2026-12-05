from test_workflows import ADMIN, client, extract, upload


def lookup(client, order_id):
    return client.get("/api/order-tracking", params={"order_id": order_id})


def test_tracking_reads_real_dates_and_linked_active_complaints(client):
    csv = (
        "order_id,order_date,dispatch_date,promised_date,delivered_date,carrier,shipping_region,order_status\n"
        "S-1,2025-03-01T09:00:00-05:00,2025-03-02T14:00:00-05:00,2025-03-05,2025-03-04T10:00:00-05:00,A,West,completed\n"
    )
    assert extract(client, csv, kind="order_analytics").status_code == 200
    feedback = "feedback_id,order_id,text,complaint\nF1,S-1,Wrong item,yes\nF2,S-1,Thanks,no\nF3,S-2,Wrong item,yes\n"
    assert upload(client, feedback).status_code == 200
    response = lookup(client, "S-1")
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    row = response.json()
    assert row["recorded_status"] == "completed" and row["status"] == "Delivered"
    assert (row["carrier"], row["region"], row["complaint_count"]) == ("A", "West", 1)
    assert row["from_csv"] is True and row["sources"][0]["filename"] == "extract.csv"
    assert row["latest_source_date"] == "2025-03-04"
    assert row["latest_source_date_basis"] == "Declared source date"
    assert row["promised_date"] == "2025-03-05"
    assert [event["event"] for event in row["timeline"]] == ["Order placed", "Dispatched", "Delivered"]
    assert row["timeline"][1]["timestamp"] == "2025-03-02T14:00:00-05:00"
    assert row["refreshed_at"]
    assert lookup(client, "missing").status_code == 404


def test_tracking_reflects_import_updates_without_fabricated_events(client):
    header = "order_id,order_date,dispatch_date,promised_date,delivered_date,order_status\n"
    original = header + "S-2,2025-03-01,,2025-03-05,,in transit\n"
    assert upload(client, original, kind="orders").status_code == 200
    row = lookup(client, "S-2").json()
    assert row["recorded_status"] == "in transit" and row["risk"] is None
    assert row["dispatch_date"] is None and row["delivered_date"] is None
    assert row["latest_source_date"] == "2025-03-01"
    assert row["timeline"] == [{"event": "Order placed", "date": "2025-03-01", "timestamp": None}]
    updated = header + "S-2,2025-03-01,2025-03-02,2025-03-05,2025-03-03,delivered\n"
    assert extract(client, updated, kind="orders").status_code == 200
    row = lookup(client, "S-2").json()
    assert row["recorded_status"] == "delivered" and row["delivered_date"] == "2025-03-03"
    assert row["timeline"][-1] == {"event": "Delivered", "date": "2025-03-03", "timestamp": None}
    order_only = "order_id,order_status,promised_date\nS-3,processing,2099-01-05\n"
    assert extract(client, order_only, kind="orders").status_code == 200
    assert lookup(client, "S-3").json()["timeline"] == []


def test_tracking_risk_and_timeline_order_use_the_available_data(client):
    data = (
        "order_id,order_date,dispatch_date,delivered_date\n"
        "S-4,2025-03-02T03:00:00+05:00,2025-03-01T23:30:00Z,2025-03-02T13:00:00Z\n"
    )
    assert extract(client, data, kind="orders").status_code == 200
    response = client.post("/api/delivery-risk", headers=ADMIN, files={"file": ("risk.csv",
        "order_id,risk_probability,model_version,predicted_at,feature_columns\n"
        "S-4,0.24,fixture-v1,2025-03-01T00:00:00Z,carrier\n")})
    assert response.status_code == 200, response.text
    row = lookup(client, "S-4").json()
    assert row["risk"]["probability"] == .24 and row["risk"]["source"] == "Supplied prediction"
    assert [event["event"] for event in row["timeline"]] == ["Order placed", "Dispatched", "Delivered"]
