import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy.orm import sessionmaker

from backend import main
from backend.db import Feedback, initialize_schema

ADMIN = {"x-workspace-role": "admin"}
AGENT = {"x-workspace-role": "agent"}
FEEDBACK = """Review ID,Order ID,Review Comment Message,Feedback Date,Is Complaint,Rating
T1,O1,I was charged twice,2025-03-01,yes,1
T2,O2,Package delayed,2025-03-02,,2
T3,O1,Thanks for fixing the late delivery,2025-03-03,no,5
T3,O1,Duplicate,bad-date,no,
,O2,Missing ID,2025-03-02,no,8
"""
ORDERS = """Order ID,Customer ID,Customer Name,Region,Carrier,Order Date
O1,C1,,West,Parcel,2025-02-20
O2,C2,,East,Freight,2025-02-21
"""


@pytest.fixture
def client(workspace_engine, tmp_path, monkeypatch):
    monkeypatch.setenv("NOVACART_DELIVERY_MODEL_DIR", str(tmp_path / "delivery-models"))
    monkeypatch.setattr(main, "engine", workspace_engine)
    monkeypatch.setattr(main, "Session", sessionmaker(workspace_engine))
    with TestClient(main.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        yield client


def upload(client, data=FEEDBACK, kind="feedback", mode="confirm", headers=ADMIN, mapping="{}"):
    return client.post("/api/imports/" + mode, headers=headers,
                       files={"file": ("test.csv", data, "text/csv")}, data={"kind": kind, "mapping": mapping})


def extract(client, data, operation="update", stage="confirm", kind="feedback", replace=None, source_date="2025-03-04"):
    manifest = {"items": [{"kind": kind, "mode": operation, "source_date": source_date}],
                "replace": replace, "confirmed_replace": bool(replace)}
    return client.post("/api/datasets/batch/" + stage, headers=ADMIN,
                       files={"files": ("extract.csv", data, "text/csv")}, data={"manifest": json.dumps(manifest)})


def test_extract_modes_and_verified_text_revision(client):
    header = "feedback_id,order_id,customer_id,text,complaint,rating\n"
    first = header + "T1,O1,C1,Charged twice,yes,1\nT2,O1,C1,Wrong item,yes,2\n"
    second = header + "T1,O1,C1,Package delayed,yes,3\nT2,O1,C1,Wrong item,yes,2\nT3,O3,C3,Good service,no,5\nT3,O3,C3,Duplicate,no,4\n"
    assert extract(client, first).json()["imported"] == 2
    first_id = client.get("/api/imports").json()[0]["id"]
    review = client.patch("/api/tickets/T1", headers=AGENT,
                          json={"assignee": "Agent A", "status": "Pending", "review_note": "Checked payment record"}).json()
    assert review["assignee"] == "Agent A"
    assert any(row["kind"] == "Agent review" for row in review["activity"])
    assert review["urgency"] == "High" and review["repeat_complaint"]
    assert client.get("/api/tickets?urgent=true").json()["total"] == 1
    body = "ticket_id,human_category,human_urgency,human_verified\nT1,Billing or refund,High,yes\nT2,Wrong item,Low,no\n"
    assert client.post("/api/evaluation/labels", headers=ADMIN, files={"file": ("labels.csv", body)}).json()["verified"] == 1
    assert client.get("/api/evaluation?target=urgency").json()["matrix"] == [[1]]
    preview = extract(client, second, "append", "preview").json()["files"][0]
    comparison = preview["comparison"]
    assert (comparison["added"], comparison["changed"], comparison["duplicates"]) == (1, 1, 1)
    assert preview["warnings"]["duplicate_ids"] == 1 and preview["ready"] == 1
    assert extract(client, second, "append").json()["imported"] == 1
    assert client.get("/api/tickets/T1").json()["urgency"] == "High"
    assert extract(client, second).status_code == 409
    assert extract(client, second.split("T3,O3,C3,Duplicate")[0]).json()["imported"] == 1
    assert client.get("/api/evaluation?target=urgency").json()["metrics"] is None
    ticket = client.get("/api/tickets/T1").json()
    assert (ticket["category"], ticket["status"], ticket["assignee"]) == ("Late delivery", "Pending", "Agent A")
    assert extract(client, header + "T2,O1,C1,Wrong item,yes,2\n", "replace", replace=first_id).json()["imported"] == 1
    assert extract(client, first + "\n").json()["imported"] == 1
    noop = extract(client, header + "T2,O1,C1,Wrong item,yes,2\n\n")
    assert noop.json()["imported"] == 0
    latest = client.get("/api/imports").json()[0]
    assert latest["batch_id"] and latest["source_date"] == "2025-03-04"


def test_dispatch_predictions_and_observed_cohorts(client):
    dispatch = "order_id,dispatch_date,region,carrier\nO1,2025-03-01,East,A\nO2,2025-03-02,West,B\n"
    assert extract(client, dispatch, kind="dispatch").status_code == 200
    assert client.get("/api/delivery-risk").json()["status"] == "Not configured"
    header = "order_id,risk_probability,model_version,predicted_at,feature_columns\n"

    def risk(data):
        return client.post("/api/delivery-risk", headers=ADMIN, files={"file": ("risk.csv", header + data)})

    valid = "O1,0.2,fixture-v1,2025-03-01T09:00:00-05:00,carrier|promised_date\n"
    for invalid in ("O2,.5,v1,2025-03-02T00:00:00Z,delivered_date\n",
                    "O2,.5,v1,2025-03-02T00:00:00Z,was_late\n",
                    "missing,.5,v1,2025-03-02T00:00:00Z,carrier\n",
                    "O2,.5,v1,2025-03-03T00:00:00Z,carrier\n", valid):
        assert risk(valid + invalid).status_code == 422
    assert client.get("/api/delivery-risk").json()["supplied"] == 0
    assert risk(valid).json() == {"imported": 1}
    assert risk(valid).status_code == 409
    assert client.get("/api/delivery-risk").json()["rows"][0]["actual"] == "Unknown"
    orders = ("order_id,promised_date,delivered_date\nO1,2025-03-02T12:00:00,2025-03-02T14:00:00\n"
              "O2,2025-03-03,2025-03-02\n")
    assert extract(client, orders, kind="order_analytics").status_code == 200
    assert extract(client, FEEDBACK).status_code == 200
    result = client.get("/api/delivery-risk").json()["rows"][0]
    assert (result["order_id"], result["probability"], result["actual"]) == ("O1", .2, "Late")
    overview = client.get("/api/overview").json()
    assert overview["delivery"]["late_rate"] == 50
    late, on_time, unknown = overview["outcome_patterns"]
    assert (late["tickets"], late["rated"], late["average_rating"]) == (1, 2, 3)
    assert (on_time["tickets"], unknown["orders"]) == (1, 0)
    report = client.get("/api/reports/pdf")
    assert report.status_code == 200
    pdf_text = " ".join(page.extract_text() for page in PdfReader(BytesIO(report.content)).pages)
    assert "Ratings and tickets by observed outcome" in pdf_text
    assert "Predictions supplied" in pdf_text
    assert "Supplied late risk" in pdf_text
    assert "Extract comparisons" in pdf_text


def test_overlapping_order_extracts_keep_independent_source_records(client):
    order_data = "order_id,dispatch_date,carrier\nO1,2025-03-01,A\nO2,2025-03-02,B\n"
    assert extract(client, order_data, kind="order_analytics").json()["imported"] == 2
    analysis_id = client.get("/api/imports").json()[0]["id"]
    # Order-only kinds share exact byte deduplication, so this extract uses a different column order.
    dispatch = "order_id,carrier,dispatch_date\nO1,A,2025-03-01\nO2,B,2025-03-02\n"
    assert extract(client, dispatch, kind="dispatch").json()["imported"] == 2
    refresh = "order_id,carrier,dispatch_date\nO1,C,2025-03-01\nO2,B,2025-03-02\n"
    comparison = extract(client, refresh, kind="dispatch", stage="preview").json()["files"][0]["comparison"]
    assert (comparison["changed"], comparison["duplicates"]) == (1, 1)
    assert extract(client, refresh, kind="dispatch").json()["imported"] == 1
    assert client.delete(f"/api/datasets/{analysis_id}?confirmed=true", headers=ADMIN).status_code == 200
    overview = client.get("/api/overview").json()
    assert overview["orders"] == 2
    assert {row["name"] for row in overview["delivery"]["carrier"]} == {"B", "C"}


def test_import_preview_confirmation_and_linked_analytics(client):
    assert client.get("/api/overview").json()["complaints"] == 0
    assert upload(client, headers=AGENT).status_code == 403
    preview = upload(client, mode="preview").json()
    assert preview["ready"] == 3
    assert preview["warnings"]["duplicate_ids"] == 1
    assert preview["warnings"]["invalid_dates"] == {"date": 1}
    assert preview["warnings"]["invalid_ratings"] == 1
    assert preview["warnings"]["skipped_rows"] == 1
    assert client.get("/api/imports").json() == []
    assert upload(client).json() == {"imported": 3}
    assert upload(client).status_code == 409
    assert upload(client, ORDERS, "orders").json() == {"imported": 2}
    summary = client.get("/api/overview").json()
    assert (summary["feedback"], summary["complaints"], summary["rating_average"]) == (3, 2, 2.67)
    assert summary["status"][0] == {"name": "New", "count": 2}
    assert client.get("/api/overview?region=West").json()["complaints"] == 1
    assert len(client.get("/api/imports").json()) == 2
    profile = client.get("/api/customers/C1").json()
    assert profile["name"] is None
    assert len(profile["orders"]) == 1
    assert len(profile["feedback"]) == 2
    assert len(profile["complaints"]) == 1


def test_schema_mapping_and_joined_id_deduplication(client):
    csv = "ref;message;Order ID;Region\n1;damaged item;O1;West\n2;wrong item;O1;West\n"
    assert upload(client, csv, "joined", "preview").json()["errors"]
    mapping = '{"feedback_id":"ref","text":"message"}'
    assert upload(client, csv, "joined", mapping=mapping).json() == {"imported": 2}
    assert client.get("/api/overview").json()["region"] == [{"name": "West", "count": 2}]
    assert upload(client, csv.replace("wrong item", "broken item"), "joined", mapping=mapping).status_code == 422


def test_feedback_with_orders_preview_requires_order_mapping_and_confirmation(client):
    name = "feedback_with_orders.csv"
    malformed = client.post("/api/imports/preview", headers=ADMIN,
                            files={"file": (name, '"unterminated')}, data={"kind": "joined"})
    assert malformed.status_code == 422
    assert "Could not read the CSV" in malformed.json()["detail"]
    missing_order = "Feedback ID,Feedback Text\nF1,Package delayed\n"
    invalid = client.post("/api/imports/preview", headers=ADMIN,
                          files={"file": (name, missing_order)}, data={"kind": "joined"})
    assert invalid.json()["errors"] == ["Map order id to a CSV column."]
    assert invalid.json()["ready"] == 0

    joined = ("Feedback ID,Feedback Text,Order ID,Customer ID,Carrier,shipping_region,type\n"
              "F1,Please help,O1,C1,Parcel,West,ticket\n"
              "F2,The package was delayed,O1,C1,Parcel,West,review\n")
    form = {"files": {"file": (name, joined)}, "data": {"kind": "joined"}, "headers": ADMIN}
    preview = client.post("/api/imports/preview", **form)
    assert preview.json()["errors"] == []
    assert preview.json()["ready"] == 2
    assert preview.json()["mapping"]["complaint"] == "type"
    assert client.get("/api/imports").json() == []
    assert client.get("/api/customers/C1").status_code == 404
    assert client.post("/api/imports/confirm", **form).json() == {"imported": 2}
    customer = client.get("/api/customers/C1").json()
    assert customer["orders"][0]["order_id"] == "O1"
    assert customer["orders"][0]["region"] == "West"
    assert [row["id"] for row in customer["complaints"]] == ["F1"]


def test_ticket_lifecycle_and_response_audit(client):
    assert upload(client).is_success
    queue = client.get("/api/tickets?urgent=true").json()
    assert queue["total"] == 1 and queue["items"][0]["id"] == "T1"
    assert "charged twice" in queue["items"][0]["reason"]
    assert client.get("/api/tickets?q=delayed&size=1").json()["total"] == 1
    change = client.patch("/api/tickets/T1", headers=AGENT, json={"status": "Pending", "assignee": "Agent A"})
    assert change.json()["activity"][0]["data"]["status"]["from"] == "New"
    assert client.patch("/api/tickets/T1", headers=AGENT, json={"action": "Approved"}).status_code == 403
    draft = client.post("/api/responses/draft", json={"ids": ["T1"]}).json()[0]
    assert "order O1" in draft["text"]
    body = {"drafts": [draft], "approved": True}
    assert client.post("/api/responses/simulate", headers=AGENT, json=body).status_code == 403
    assert client.post("/api/responses/simulate", headers=ADMIN, json={**body, "approved": False}).status_code == 422
    assert client.post("/api/responses/simulate", headers=ADMIN, json=body).json() == {"simulated": 1}
    saved = client.get("/api/tickets/T1").json()
    assert saved["status"] == "Pending" and saved["assignee"] == "Agent A"
    assert [event["kind"] for event in saved["activity"]] == ["Response simulated", "Response approved", "Ticket updated"]
    assert client.get("/api/alerts").json()["count"] == 1
    assert client.patch("/api/tickets/T1", json={"status": "Resolved"}).is_success
    assert client.get("/api/alerts").json()["count"] == 0


def test_intelligence_ask_evaluation_and_reports(client, monkeypatch):
    monkeypatch.delenv("NOVACART_MODEL_PATH", raising=False)
    main.configured_model.cache_clear()
    assert upload(client).is_success
    processed = client.post("/api/intelligence", json={"ids": ["T1", "T2"]}).json()
    assert [item["category"] for item in processed] == ["Billing or refund", "Late delivery"]
    response = client.post("/api/ask", json={"question": "How many late deliveries?"})
    assert response.json()["values"] == [{"name": "Complaints", "count": 1}]
    assert client.post("/api/ask", json={"question": "Predict complaint volume next month"}).status_code == 422
    assert client.get("/api/evaluation").json()["metrics"] is None
    assert "human_verified" in client.get("/api/evaluation/template").text
    labels = "ticket_id,human_category,human_verified\nT1,Billing or refund,yes\nT2,Weak guess,no\n"
    response = client.post("/api/evaluation/labels", headers=ADMIN, files={"file": ("labels.csv", labels)})
    assert response.json() == {"verified": 1}
    result = client.get("/api/evaluation").json()
    assert result["metrics"][0]["f1"] == 1 and result["matrix"] == [[1]]
    assert client.get("/api/evaluation?source=Classifier").json()["metrics"] is None
    report = client.get("/api/reports/complaints?urgency=High")
    assert "T1" in report.text and "T2" not in report.text and "T3" not in report.text
    assert "Limitation" in client.get("/api/reports/analytics").text


def test_classifier_adapter_with_test_pipeline(client, tmp_path, monkeypatch):
    import joblib
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline

    path = tmp_path / "pipeline.joblib"
    pipeline = make_pipeline(TfidfVectorizer(), LogisticRegression())
    pipeline.fit(["charged twice", "duplicate charge", "package delayed", "shipment delayed"],
                 ["Billing or refund", "Billing or refund", "Late delivery", "Late delivery"])
    joblib.dump(pipeline, path)
    monkeypatch.setenv("NOVACART_MODEL_PATH", str(path))
    main.configured_model.cache_clear()
    try:
        assert upload(client).is_success
        assert client.get("/api/tickets/T1").json()["source"] == "Classifier"
        labels = "ticket_id,human_category,human_verified\nT1,Billing or refund,yes\n"
        assert client.post("/api/evaluation/labels", headers=ADMIN, files={"file": ("labels.csv", labels)}).is_success
        result = client.get("/api/evaluation?source=Classifier").json()
        assert result["evaluated"] == 1 and result["matrix"] == [[1]]
        assert client.get("/api/evaluation?source=Rules").json()["evaluated"] == 0
    finally:
        main.configured_model.cache_clear()


def batch(client, files, mode="confirm", *, replacement=None, approved=False):
    manifest = {"items": [{"kind": kind} for _, _, kind in files],
                "replace": replacement, "confirmed_replace": approved}
    return client.post("/api/datasets/batch/" + mode, headers=ADMIN,
                       files=[("files", (name, body, "text/csv")) for name, body, _ in files],
                       data={"manifest": json.dumps(manifest)})


def test_batch_detection_deduplication_and_shared_data(client):
    joined = "feedback_id,order_id,customer_id,text,carrier,date\nF1,O1,C1,Charged twice,Joined,2025-05-01\n"
    feedback = "feedback_id,order_id,customer_id,text\nF1,O1,C1,Charged twice\n"
    analysis = "order_id,customer_id,carrier,delivered_date\nO1,C1,Analytics,2025-05-02\n"
    dispatch = "order_id,dispatch_date,was_late\nO1,2025-04-30,yes\n"
    files = [("joined.csv", joined, "auto"), ("feedback.csv", feedback, "auto"),
             ("analysis.csv", analysis, "auto"), ("dispatch.csv", dispatch, "auto")]
    preview = batch(client, files, "preview").json()["files"]
    assert [row["kind"] for row in preview] == ["joined", "feedback", "order_analytics", "dispatch"]
    assert [row["ready"] for row in preview] == [1, 1, 1, 1]
    assert client.get("/api/overview").json()["feedback"] == 0
    assert batch(client, files).json() == {"imported": 4, "files": [1, 1, 1, 1]}
    summary = client.get("/api/overview").json()
    assert (summary["feedback"], summary["orders"], summary["urgent_open"]) == (1, 1, 1)
    assert summary["carrier"] == [{"name": "Analytics", "count": 1}]
    assert client.get("/api/alerts").json()["count"] == 1
    profile = client.get("/api/customers/C1").json()
    assert len(profile["orders"]) == 1 and profile["orders"][0]["dispatch_date"] == "2025-04-30"
    assert batch(client, files).status_code == 409
    assert batch(client, [("alias.csv", analysis, "dispatch")]).status_code == 409
    assert len(client.get("/api/imports").json()) == 4
    analysis_id = next(row["id"] for row in client.get("/api/imports").json() if row["kind"] == "order_analytics")
    assert client.delete("/api/datasets/" + analysis_id + "?confirmed=true", headers=ADMIN).is_success
    assert client.get("/api/overview").json()["carrier"] == [{"name": "Joined", "count": 1}]


def test_batch_failure_is_atomic(client):
    valid = ("valid.csv", "order_id,carrier\nO1,Parcel\n", "orders")
    invalid = ("bad.csv", '"unterminated', "auto")
    preview = batch(client, [valid, invalid], "preview").json()["files"]
    assert preview[0]["ready"] == 1 and "Could not read" in preview[1]["error"]
    initial_publication = client.get("/api/publication").json()
    assert batch(client, [valid, invalid]).status_code == 422
    assert client.get("/api/publication").json() == initial_publication
    assert client.get("/api/imports").json() == []
    assert client.get("/api/overview").json()["orders"] == 0
    assert batch(client, [valid]).json() == {"imported": 1, "files": [1]}


def test_concurrent_batches_publish_each_source_once(client):
    files = [("orders.csv", ORDERS, "orders"), ("feedback.csv", FEEDBACK, "feedback")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(batch, client, files) for _ in range(2)]
        assert sorted(request.result().status_code for request in requests) == [200, 409]
    assert len(client.get("/api/imports").json()) == 2
    assert client.get("/api/publication").json()["feedback"] == 3


def test_replace_delete_and_archive_preserves_ticket_work(client):
    initial = [("first.csv", "feedback_id,order_id,text,carrier\nF1,O1,Damaged item,Parcel\n", "joined")]
    assert batch(client, initial).is_success
    ident = client.get("/api/imports").json()[0]["id"]
    assert client.get("/api/datasets/" + ident).json()["feedback"] == 1
    assert client.patch("/api/tickets/F1", headers=ADMIN, json={
        "status": "Waiting", "assignee": "Agent A", "action": "Approved"}).is_success
    approval = {"approved": True, "drafts": [{"id": "F1", "text": "We are reviewing your order."}]}
    assert client.post("/api/responses/simulate", headers=ADMIN, json=approval).is_success
    revised = [("revised.csv", "feedback_id,order_id,text,carrier\nF1,O1,Wrong item,DeliveryCo\n", "joined")]
    assert batch(client, revised, "preview", replacement=ident).json()["files"][0]["ready"] == 1
    assert batch(client, revised, replacement=ident).status_code == 422
    assert batch(client, revised, replacement=ident, approved=True).is_success
    revised_id = next(row["id"] for row in client.get("/api/imports").json() if row["status"] == "Active")
    ticket = client.get("/api/tickets/F1").json()
    assert (ticket["category"], ticket["status"], ticket["assignee"], ticket["action"]) == (
        "Wrong item", "Waiting", "Agent A", "Approved")
    assert ticket["activity"][0]["kind"] == "Response simulated"
    assert client.delete("/api/datasets/" + revised_id, headers=ADMIN).status_code == 422
    assert client.delete("/api/datasets/" + revised_id + "?confirmed=true", headers=ADMIN).is_success
    result = client.get("/api/overview").json()
    assert (result["feedback"], result["complaints"], result["orders"]) == (0, 0, 0)
    archived = client.get("/api/tickets?archived=true").json()["items"]
    assert archived[0]["id"] == "F1" and archived[0]["archived"]
    assert client.get("/api/tickets/F1").json()["activity"] == ticket["activity"]
    assert {row["status"] for row in client.get("/api/imports").json()} == {"Deleted", "Replaced"}


def test_pdf_download_with_and_without_records(client):
    empty = client.get("/api/reports/pdf")
    assert empty.headers["content-type"] == "application/pdf"
    assert empty.headers["content-disposition"] == 'attachment; filename="novacart-cx-report.pdf"'
    pdf = PdfReader(BytesIO(empty.content))
    assert len(pdf.pages) >= 4
    assert "No active datasets" in pdf.pages[0].extract_text()
    assert upload(client).is_success
    loaded = client.get("/api/reports/pdf?urgency=High")
    pdf = PdfReader(BytesIO(loaded.content))
    content = "\n".join(page.extract_text() for page in pdf.pages)
    for label in ("Executive summary", "Billing or refund", "High-priority unresolved complaints",
                  "Operational recommendations", "T1", "Page 4"):
        assert label in content
    assert any(op == b"re" for page in pdf.pages for _, op in page.get_contents().operations)


def test_existing_schema_migrates_without_changing_ticket_data(workspace_engine):
    engine = workspace_engine
    initialize_schema(engine)
    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            assert connection.exec_driver_sql("SELECT current_schema()").scalar_one() == "novacart"
            assert connection.exec_driver_sql("SELECT to_regclass('public.feedback')").scalar_one() is None
        connection.execute(Feedback.__table__.insert().values(
            id="old", data={"text": "Existing complaint"}, complaint=True,
            status="Pending", assignee="Agent A", action="Approved", intelligence={"urgency": "High"}))
        connection.exec_driver_sql("ALTER TABLE feedback DROP COLUMN active")
        for table in ("labels", "urgency_labels"):
            connection.exec_driver_sql(f"ALTER TABLE {table} DROP COLUMN text_digest")
    initialize_schema(engine)
    initialize_schema(engine)
    with sessionmaker(engine)() as db:
        feedback = db.get(Feedback, "old")
        assert feedback.active
        assert (feedback.status, feedback.assignee, feedback.action) == ("Pending", "Agent A", "Approved")


def test_publication_persists_across_restart(client, workspace_engine):
    files = [("orders.csv", ORDERS, "orders"), ("feedback.csv", FEEDBACK, "feedback")]
    assert batch(client, files).json() == {"imported": 5, "files": [2, 3]}
    before = client.get("/api/publication").json()
    workspace_engine.dispose()
    with TestClient(main.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as restarted:
        assert restarted.get("/api/publication").json() == before
        assert len(restarted.get("/api/imports").json()) == 2
        assert restarted.get("/api/order-tracking", params={"order_id": "O1"}).json()["from_csv"]
