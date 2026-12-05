from collections import deque

import pandas as pd
import pytest

from backend import csv_testing
from backend.delivery_model import save_model, train
from test_delivery_model import dispatch, records
from test_workflows import client


@pytest.fixture(autouse=True)
def reset_rate_window(monkeypatch):
    monkeypatch.setattr(csv_testing, "requests", deque())


def analyze(client, data, kind="feedback"):
    return client.post("/api/test-data?kind=" + kind, content=data, headers={"Content-Type": "text/csv"})


@pytest.mark.parametrize(("filename", "expected"), [
    ("synthetic_feedback.csv", "feedback"),
    ("synthetic_dispatch.csv", "dispatch"),
    ("synthetic_order_analysis.csv", "order_analytics"),
])
def test_auto_detects_supported_csv(client, filename, expected):
    from pathlib import Path

    raw = (Path(__file__).resolve().parents[1] / "examples" / filename).read_bytes()
    response = analyze(client, raw, "auto")
    assert response.status_code == 200, response.text
    assert response.json()["kind"] == expected


def test_auto_explains_unrecognized_headers(client):
    response = analyze(client, "name,amount\nSample,7\n", "auto")
    assert response.status_code == 422
    assert "custom column mappings" in response.json()["detail"]


def test_feedback_validation_preview_and_download(client, monkeypatch):
    monkeypatch.setattr(csv_testing, "configured_model", lambda **kwargs: (None, "Not configured"))
    monkeypatch.setattr("backend.intelligence.configured_model", lambda **kwargs: (None, "Not configured"))
    before = client.get("/api/imports").json()
    response = analyze(client, b'\xef\xbb\xbfReview ID,Comment,customer_email\n=1+1,"I was charged twice",private@example.test\n'
                               b'=1+1,Package delayed,\nF3,,\nF4,"Broken\nitem",\n')
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    report = response.json()
    assert (report["received"], report["analyzed"], report["scored"], report["skipped"]) == (4, 2, 0, 2)
    assert (report["valid"], report["rejected"], report["duplicates"]) == (2, 1, 1)
    assert report["results"][0]["urgency"] == "High"
    assert report["results"][0]["source"] == "Rules"
    assert report["results"][0]["suggested_action"]
    assert report["results"][1]["category"] == "Damaged item"
    assert "duplicate" in report["issues"][0] and "missing" in report["issues"][1]
    assert "'=1+1" in report["csv"]
    assert "private@example.test" not in response.text
    assert client.get("/api/imports").json() == before


@pytest.mark.parametrize(("raw", "message"), [
    (b"", "header"),
    (b"feedback_id,other\nX,Package delayed\n", "Missing required columns"),
    (b"feedback_id,text\nX,\x96\n", "UTF-8"),
    (b"feedback_id,text\nX,\x00\n", "binary"),
    (b"feedback_id,text\nX,\"Unclosed\n", "Invalid CSV"),
    (b"feedback_id,text\nX,Something,Extra\n", "wrong number"),
    (b"feedback_id,text,text\nX,Two,Columns\n", "unique"),
    (b"feedback_id,text\n", "no data"),
])
def test_csv_error_messages(client, raw, message):
    response = analyze(client, raw)
    assert response.status_code == 422 and message in response.json()["detail"]


def test_byte_row_timeout_and_rate_limits(client, monkeypatch):
    assert analyze(client, b"x" * (csv_testing.MAX_BYTES + 1)).status_code == 413
    too_many = "feedback_id,text\n" + "".join(f"{i},Package delayed\n" for i in range(csv_testing.MAX_ROWS + 1))
    assert analyze(client, too_many).status_code == 413
    assert client.post("/api/test-data?kind=feedback", files={"file": ("sample.csv", "feedback_id,text\nF1,Hi")}).status_code == 415
    monkeypatch.setattr(csv_testing, "TIME_LIMIT", 0)
    valid = "feedback_id,text\nXYZ,Package delayed\n"
    assert analyze(client, valid).status_code == 408
    monkeypatch.setattr(csv_testing, "PER_CLIENT", 4)
    response = analyze(client, valid)
    assert response.status_code == 429 and response.headers["Retry-After"] == "60"


def test_upload_at_both_limits_is_analyzed_in_bounded_batches(client, monkeypatch):
    sizes = []

    class Classifier:
        def predict(self, messages):
            sizes.append(len(messages))
            return ["Late delivery"] * len(messages)

    monkeypatch.setattr(csv_testing, "configured_model", lambda **kwargs: (Classifier(), "Configured"))
    header = "feedback_id,text\n"
    base = "F00000,Package delayed\n"
    padding, remainder = divmod(csv_testing.MAX_BYTES - len(header) - csv_testing.MAX_ROWS * len(base),
                                csv_testing.MAX_ROWS)
    csv = header + "".join(f"F{i:05},Package delayed" + " " * (padding + (i < remainder)) + "\n"
                            for i in range(csv_testing.MAX_ROWS))
    assert len(csv.encode("utf-8")) == csv_testing.MAX_BYTES
    response = analyze(client, csv)
    assert response.status_code == 200, response.text[:300]
    report = response.json()
    assert report["received"] == report["analyzed"] == report["scored"] == csv_testing.MAX_ROWS
    assert len(report["preview"]) == 8 and len(report["csv"].splitlines()) == csv_testing.MAX_ROWS + 1
    assert max(sizes) == csv_testing.BATCH_SIZE and sum(sizes) == csv_testing.MAX_ROWS


def test_dispatch_scoring_never_uses_outcomes(client, tmp_path, monkeypatch):
    row = dispatch("D1", "2025-10-01", 1)
    invalid = dispatch("D2", "2025-10-02", 1)
    invalid["lane_load_ratio"] = "invalid"
    frame = pd.DataFrame([row, invalid])
    data = frame.to_csv(index=False)
    unavailable = analyze(client, data, "dispatch").json()
    assert unavailable["analyzed"] == 1 and unavailable["scored"] == 0 and unavailable["skipped"] == 1
    assert unavailable["results"][0]["risk_probability"] is None
    directory = tmp_path / "models"
    save_model(train(records()), directory)
    monkeypatch.setenv("NOVACART_DELIVERY_MODEL_DIR", str(directory))
    good = analyze(client, data, "dispatch").json()
    assert good["scored"] == 1 and good["results"][0]["source"] == "Dispatch model"
    assert 0 <= good["results"][0]["risk_probability"] <= 1
    changed = frame.assign(was_late=0, delivered_date="2030-02-02", outcome_known=0)
    assert analyze(client, changed.to_csv(index=False), "dispatch").json() == good
    high = client.post("/api/test-data?kind=dispatch&threshold=0", content=data, headers={"Content-Type": "text/csv"}).json()
    assert high["high_risk"] == 1 and high["results"][0]["risk_level"] == "High"
    assert high["results"][0]["suggested_action"]
    low = client.post("/api/test-data?kind=dispatch&threshold=1", content=data, headers={"Content-Type": "text/csv"}).json()
    assert low["high_risk"] == 0 and low["results"][0]["risk_probability"] == high["results"][0]["risk_probability"]
    assert client.get("/api/imports").json() == []


def test_dispatch_missing_values_and_all_invalid_rows(client):
    invalid = dispatch("D1", "2025-10-01")
    invalid["carrier"] = ""
    report = analyze(client, pd.DataFrame([invalid]).to_csv(index=False), "dispatch").json()
    assert report["received"] == report["skipped"] == 1
    assert report["analyzed"] == 0 and report["results"] == []


def test_gold_historical_schema_uses_known_outcomes_and_shipping_region(client):
    data = """order_id,order_date,dispatch_date,promised_date,delivered_date,carrier,customer_region,shipping_region,was_late,outcome_known
O1,09/01/2025,09/02/2025,09/03/2025 12:00:00,09/03/2025 13:00:00,Demo Carrier,East,West,,1
O2,2025-09-01,2025-09-02,,,Demo Carrier,East,West,0,1
O2,2025-09-01,2025-09-02,,,Demo Carrier,East,West,1,1
O3,2025-09-01,,,,,East,West,,0
O4,invalid,,,,,East,West,1,1
O4,2025-09-01,,,,,East,West,,0
"""
    response = analyze(client, data, "order_analytics")
    assert response.status_code == 200, response.text
    report = response.json()
    assert (report["received"], report["valid"], report["rejected"], report["duplicates"]) == (6, 4, 1, 1)
    assert report["scored"] == 0
    assert (report["observed"]["late"], report["observed"]["on_time"], report["observed"]["unknown"]) == (1, 1, 2)
    assert report["observed"]["late_rate"] == 50
    assert report["observed"]["region"][0]["name"] == "West"
    assert "observed_outcome" in report["csv"] and "risk_probability" not in report["csv"]
    assert analyze(client, "order_id,carrier\nO1,Demo Carrier\n", "order_analytics").status_code == 422


def test_feedback_optional_dates_and_ratings_are_validated(client):
    data = """feedback_id,text,feedback_date,rating,type
F1,Wrong item,bad date,3,ticket
F1,Wrong item,2025-12-01,3,ticket
F2,Thank you,,6,review
F3,Thank you,,,review
"""
    report = analyze(client, data).json()
    assert (report["valid"], report["rejected"], report["duplicates"], report["finding_count"]) == (3, 1, 0, 2)
    assert report["results"][0]["type"] == "ticket"
    assert report["results"][1]["rating"] is None
    assert "invalid date" in report["issues"][0] and "invalid rating" in report["issues"][1]
