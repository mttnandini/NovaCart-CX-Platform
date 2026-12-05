import json
import os
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from hashlib import sha256
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sklearn.metrics import confusion_matrix, precision_recall_fscore_support
from sqlalchemy.exc import IntegrityError

from .access import auth_config, auth_required, local_request, require_admin as admin, verified_publisher
from .assistant import answer_question
from .csv_testing import PATH as CSV_TEST_PATH, router as csv_test_router
from .db import (PUBLIC_DEMO, Activity, DeliverySettings, Feedback, Label, Order, OrderTracking, Session, UrgencyLabel,
                 WarehouseCutoff, begin_read_snapshot, engine, initialize_schema, text_digest)
from .datasets import commit_dataset, dataset_detail, dataset_for, delete_dataset, extract_plan, inventory, lock_sources, source_rows
from .delivery import delivery_summary, filter_orders, ingest_predictions, prediction_summary, ticket_risk
from .delivery_model import DEFAULT_THRESHOLD
from .imports import prepare, read_csv
from .intelligence import analyze, configured_model
from .operations import activity, analytics, ask, csv_response, filter_rows, order_index, outcome_patterns, repeat_context, ticket_for, view
from .order_delivery import dashboard as orders_dashboard, draft_for_order, sync_orders, tracking_detail
from .pdf_reports import make_report
from .public_demo import seed_demo
from .search_index import initialize_index, publication, publish_index

LIMIT = 10 * 1024 * 1024
LIMITATIONS = [
    "Counts reflect imported records and local ticket activity.",
    "Explicit complaint flags take precedence. Uncategorized feedback without a complaint signal stays outside the ticket queue.",
    "Dates and unavailable dimensions are shown as Unknown where applicable.",
    "Evaluation uses only imported human-verified labels. Rule outputs are separate from classifier predictions.",
]


@asynccontextmanager
async def lifespan(app):
    try:
        if os.getenv("RENDER") and not PUBLIC_DEMO and not os.getenv("NOVACART_DATABASE_URL"):
            raise RuntimeError("Set NOVACART_DATABASE_URL for the hosted workspace.")
        if not PUBLIC_DEMO and auth_required():
            auth_config()
        initialize_schema(engine)
        with Session() as db:
            if PUBLIC_DEMO:
                seed_demo(db)
            lock_sources(db)
            initialize_index(db)
            if publication(db) is None:
                publish_index(db, uuid4().hex)
            db.commit()
        async with httpx.AsyncClient(timeout=5.0) as auth_client:
            app.state.auth_client = auth_client
            yield
    finally:
        if PUBLIC_DEMO:
            engine.dispose()


app = FastAPI(title="NovaCart CX Platform", lifespan=lifespan)
app.include_router(csv_test_router)

if PUBLIC_DEMO:
    @app.middleware("http")
    async def restrict_public_demo(request: Request, call_next):
        read_post = request.method == "POST" and request.url.path in {
            "/api/ask", "/api/assistant", "/api/responses/draft", CSV_TEST_PATH}
        if request.method not in {"GET", "HEAD", "OPTIONS"} and not read_post:
            return JSONResponse({"detail": "The public demo is read-only and uses synthetic data."}, status_code=403)
        return await call_next(request)
else:
    @app.middleware("http")
    async def restrict_remote_workspace(request: Request, call_next):
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)
        if path not in {"/api/health", "/api/demo", "/api/auth/config"} and not local_request(request):
            try:
                request.state.publisher = await verified_publisher(request)
            except HTTPException as exc:
                headers = {"Cache-Control": "no-store"}
                if exc.status_code in {401, 403}:
                    headers["WWW-Authenticate"] = "Bearer"
                return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=headers)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response


@app.get("/api/demo")
def demo_status():
    return {"public_demo": PUBLIC_DEMO}


@app.get("/api/auth/config")
def sign_in_config(request: Request):
    if PUBLIC_DEMO:
        return {"mode": "demo"}
    if local_request(request):
        return {"mode": "local"}
    config = auth_config()
    return {"mode": "private", "url": config.url, "publishable_key": config.publishable_key}


@app.get("/api/auth/me")
def signed_in_account(request: Request):
    account = getattr(request.state, "publisher", None)
    if account is None:
        raise HTTPException(401, "Sign in to the private workspace.")
    return account


def session(request: Request):
    with Session() as db:
        if request.method == "GET":
            begin_read_snapshot(db)
        yield db


@app.get("/api/publication")
def data_publication(response: Response, db=Depends(session)):
    response.headers["Cache-Control"] = "no-store"
    active_feedback = db.query(Feedback.id).filter(Feedback.active.is_(True))
    return {"version": publication(db), "orders": db.query(Order.id).count(),
            "feedback": active_feedback.count(),
            "complaints": active_feedback.filter(Feedback.complaint.is_(True)).count()}


def index_publication(db, version=None):
    try:
        publish_index(db, version or uuid4().hex)
    except Exception as exc:
        db.rollback()
        raise HTTPException(503, "Indexing failed. No changes were published. Retry the import.") from exc


def rows(db, complaints=False):
    query = db.query(Feedback).filter(Feedback.active.is_(True))
    if complaints:
        query = query.filter_by(complaint=True)
    orders = order_index(db)
    return repeat_context([view(row, orders) for row in query])


def select(db, request):
    return list(filter_rows(rows(db, True), request.query_params))


def upload(file):
    raw = file.file.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise HTTPException(413, "CSV files must be 10 MiB or smaller.")
    return raw


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.post("/api/imports/{mode}", dependencies=[Depends(admin)])
def import_csv(mode: Literal["preview", "confirm"], file: UploadFile = File(...),
                     kind: str = Form(...), mapping: str = Form("{}"), db=Depends(session)):
    try:
        override = json.loads(mapping)
    except ValueError as exc:
        raise HTTPException(422, "Invalid column mapping JSON.") from exc
    raw = upload(file)
    if mode == "preview":
        begin_read_snapshot(db)
        _, preview, _ = prepare(db, raw, kind, override)
        return preview
    try:
        lock_sources(db)
        count = commit_dataset(db, raw, file.filename or "upload.csv", kind, override)
        index_publication(db)
        db.commit()
    except IntegrityError as exc:
        raise HTTPException(409, "An overlapping import was committed. Refresh the preview and retry.") from exc
    return {"imported": count}


@app.get("/api/imports")
def imports(db=Depends(session)):
    return inventory(db)


class DatasetInput(BaseModel):
    kind: str = "auto"
    mapping: dict[str, str] = Field(default_factory=dict)
    mode: Literal["append", "update", "replace"] | None = None
    source_date: date | None = None


class BatchInput(BaseModel):
    items: list[DatasetInput] = Field(min_length=1, max_length=20)
    replace: str | None = None
    confirmed_replace: bool = False


@app.post("/api/datasets/batch/{mode}", dependencies=[Depends(admin)])
def dataset_batch(mode: Literal["preview", "confirm"], files: list[UploadFile] = File(...),
                        manifest: str = Form(...), db=Depends(session)):
    try:
        batch = BatchInput.model_validate_json(manifest)
    except ValueError as exc:
        raise HTTPException(422, "Supply one valid import configuration per file.") from exc
    if len(files) != len(batch.items) or (batch.replace and len(files) != 1):
        raise HTTPException(422, "Supply one configuration per file and one file per replacement.")
    if any(item.mode == "replace" for item in batch.items) and not batch.replace:
        raise HTTPException(422, "Select the active dataset you want to replace.")
    if batch.replace and any(item.mode in {"append", "update"} for item in batch.items):
        raise HTTPException(422, "Use Replace for the selected source or cancel replacement.")
    if mode == "preview":
        begin_read_snapshot(db)
        allowed = set()
        if batch.replace:
            dataset_for(db, batch.replace)
            allowed = {row.record_id for row in source_rows(db, batch.replace).filter_by(entity="feedback")}
        previews = []
        seen = set()
        for file, item in zip(files, batch.items):
            try:
                raw = upload(file)
                if item.mode:
                    key, preview, _, _ = extract_plan(db, raw, item.kind, item.mapping, item.mode, batch.replace)
                else:
                    key, preview, _ = prepare(db, raw, item.kind, item.mapping, allowed_feedback=allowed,
                                              overlap_feedback=True)
                if key in seen:
                    preview["duplicate_import"] = True
                seen.add(key)
                previews.append(preview)
            except HTTPException as exc:
                previews.append({"error": exc.detail})
        return {"files": previews}
    if batch.replace and not batch.confirmed_replace:
        raise HTTPException(422, "Explicitly confirm replacement before importing.")
    counts = []
    batch_id = uuid4().hex
    try:
        lock_sources(db)
        for file, item in zip(files, batch.items):
            try:
                counts.append(commit_dataset(db, upload(file), file.filename or "upload.csv",
                                             item.kind, item.mapping, batch.replace, overlap_feedback=True,
                                             mode=item.mode, source_date=item.source_date.isoformat() if item.source_date else None,
                                             batch_id=batch_id))
            except HTTPException as exc:
                raise HTTPException(exc.status_code, f"{file.filename}: {exc.detail}") from exc
        index_publication(db, batch_id)
        db.commit()
    except IntegrityError as exc:
        raise HTTPException(409, "The dataset inventory changed. Refresh the preview and retry.") from exc
    return {"imported": sum(counts), "files": counts}


@app.get("/api/datasets/{ident}")
def dataset_preview(ident: str, db=Depends(session)):
    return dataset_detail(db, ident)


@app.delete("/api/datasets/{ident}", dependencies=[Depends(admin)])
def remove_dataset(ident: str, confirmed: bool = False, db=Depends(session)):
    if not confirmed:
        raise HTTPException(422, "Explicitly confirm dataset deletion.")
    delete_dataset(db, ident)
    index_publication(db)
    db.commit()
    return {"status": "Deleted"}


@app.get("/api/overview")
def overview(request: Request, db=Depends(session)):
    all_feedback = rows(db)
    params = dict(request.query_params)
    feedback_params = {k: v for k, v in params.items() if k not in {"category", "urgency", "status"}}
    feedback = list(filter_rows(all_feedback, feedback_params))
    history = inventory(db)
    datasets = [row for row in history if row["status"] in {"Active", "Legacy"}]
    all_complaints = [row for row in all_feedback if not row["archived"]]
    complaints = list(filter_rows(all_complaints, params))
    current_extracts = {}
    for record in datasets:
        if record.get("comparison"):
            current_extracts.setdefault(record["kind"], record)
    all_orders = order_index(db).values()
    orders = list(filter_orders(all_orders, params))
    filter_options = {
        key: {row[key] for row in all_complaints if row.get(key) and row[key] != "Unknown"}
        for key in ("region", "carrier", "category")
    }
    for order in all_orders:
        for key in ("region", "carrier"):
            if order.get(key) and order[key] != "Unknown":
                filter_options[key].add(order[key])
    return {**analytics(feedback, complaints), "datasets": datasets,
            "delivery": delivery_summary(orders), "outcome_patterns": outcome_patterns(feedback, complaints, orders),
            "extracts": list(current_extracts.values()),
            "orders": db.query(Order).count(), "latest_import": history[0]["created"] if history else None,
            "repeat_complaints": sum(row.get("repeat_complaint", False) for row in complaints),
            "urgent_open": sum(row["urgency"] == "High" and row["status"] != "Resolved" for row in complaints),
            "options": {key: sorted(values) for key, values in filter_options.items()}, "limitations": LIMITATIONS}


@app.get("/api/tickets")
def tickets(request: Request, page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100),
            urgent: bool = False, review: bool = False, archived: bool = False, db=Depends(session)):
    if archived:
        orders = order_index(db)
        data = list(filter_rows((view(row, orders) for row in db.query(Feedback).filter(
            Feedback.active.is_(False) | Feedback.complaint.is_(False)) if row.intelligence), request.query_params))
    else:
        data = select(db, request)
    if urgent:
        data = [row for row in data if row["urgency"] == "High" and row["status"] != "Resolved"]
    if review:
        data = [row for row in data if row["review"]]
    data.sort(key=lambda row: (row.get("date", ""), row["id"]), reverse=True)
    data.sort(key=lambda row: {"High": 0, "Medium": 1, "Low": 2}[row["urgency"]])
    start = (page - 1) * size
    return {"items": data[start:start + size], "total": len(data)}


@app.get("/api/tickets/{ident}")
def ticket(ident: str, db=Depends(session)):
    orders = order_index(db)
    row = view(ticket_for(db, ident), orders)
    active = next((item for item in rows(db, True) if item["id"] == ident), None)
    order_id = row.get("order_id")
    return {**(active or row), "activity": activity(db, [ident]),
            "delivery_risk": ticket_risk(db, order_id, orders.get(order_id))}


@app.get("/api/delivery-risk")
def delivery_risk(threshold: float = Query(DEFAULT_THRESHOLD, ge=0, le=1),
                  cohort: Literal["all", "historical", "new", "supplied"] = "all", db=Depends(session)):
    return prediction_summary(db, threshold, cohort)


@app.post("/api/delivery-risk", dependencies=[Depends(admin)])
def upload_risk(file: UploadFile = File(...), db=Depends(session)):
    raw = upload(file)
    lock_sources(db)
    count = ingest_predictions(db, raw)
    db.commit()
    return {"imported": count}


@app.get("/api/orders")
def orders(page: int = Query(1, ge=1), size: int = Query(25, ge=1, le=100), start: date | None = None,
           end: date | None = None, carrier: str = "", region: str = "",
           status: Literal["Received", "Processing", "Dispatched", "Delivered", "Delayed", ""] = "",
           risk_level: Literal["High", "Below cutoff", "Not available", ""] = "",
           origin: Literal["all", "imported", "simulated"] = "all", db=Depends(session)):
    if start and end and start > end:
        raise HTTPException(422, "Start date must be on or before end date.")
    return orders_dashboard(db, {"start": start.isoformat() if start else None, "end": end.isoformat() if end else None,
                                 "carrier": carrier, "region": region, "status": status, "risk_level": risk_level,
                                 "origin": origin}, page, size)


@app.get("/api/order-tracking")
def order_tracking(response: Response, order_id: str = Query(min_length=1, max_length=200), db=Depends(session)):
    detail = tracking_detail(db, order_id.strip())
    if detail is None:
        raise HTTPException(404, "Order not found in the published workspace.")
    response.headers["Cache-Control"] = "no-store"
    return detail


class RiskSettings(BaseModel):
    high_threshold: float = Field(ge=0, le=1)


@app.put("/api/orders/settings", dependencies=[Depends(admin)])
def update_order_risk(body: RiskSettings, db=Depends(session)):
    lock_sources(db)
    db.merge(DeliverySettings(id=1, high_threshold=body.high_threshold))
    sync_orders(db)
    db.commit()
    return body


@app.post("/api/orders/refresh", dependencies=[Depends(admin)])
def refresh_order_risk(db=Depends(session)):
    lock_sources(db)
    checked = sync_orders(db)
    db.commit()
    return {"checked": checked}


class CutoffSettings(BaseModel):
    warehouse_id: str = Field(min_length=1, max_length=100, pattern=r"^\S+$")
    cutoff: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    timezone: str = Field(min_length=1, max_length=100)


@app.put("/api/orders/warehouse-cutoff", dependencies=[Depends(admin)])
def update_warehouse_cutoff(body: CutoffSettings, db=Depends(session)):
    try:
        ZoneInfo(body.timezone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise HTTPException(422, "Supply a valid IANA time zone such as America/New_York.") from exc
    lock_sources(db)
    db.merge(WarehouseCutoff(**body.model_dump()))
    db.commit()
    return body


@app.delete("/api/orders/warehouse-cutoff/{warehouse_id}", dependencies=[Depends(admin)])
def remove_warehouse_cutoff(warehouse_id: str, db=Depends(session)):
    lock_sources(db)
    cutoff = db.get(WarehouseCutoff, warehouse_id)
    if cutoff:
        db.delete(cutoff)
        db.commit()
    return {"status": "Not configured"}


@app.get("/api/orders/{order_id:path}/draft")
def order_communication_draft(order_id: str, db=Depends(session)):
    order = db.get(Order, order_id)
    if not order:
        raise HTTPException(404, "Order not found.")
    draft = draft_for_order(order_id, order.data, db.get(OrderTracking, order_id), datetime.now(timezone.utc))
    if draft is None:
        raise HTTPException(409, "Drafts are available for delayed orders and open high-risk alerts.")
    return draft


class TicketUpdate(BaseModel):
    status: Literal["New", "Pending", "Waiting", "Resolved"] | None = None
    assignee: str | None = Field(None, max_length=100)
    action: Literal["Required", "Approved", "Completed"] | None = None
    review_note: str | None = Field(None, min_length=1, max_length=2000)


@app.patch("/api/tickets/{ident}")
def update_ticket(ident: str, body: TicketUpdate, request: Request, db=Depends(session)):
    row = ticket_for(db, ident)
    if body.review_note is not None and not body.review_note.strip():
        raise HTTPException(422, "Enter a review note.")
    changes = {}
    for key, value in body.model_dump(exclude_none=True, exclude={"review_note"}).items():
        if key == "action" and value == "Approved":
            admin(request)
        old = getattr(row, key)
        if old != value:
            changes[key] = {"from": old, "to": value}
            setattr(row, key, value)
    if changes:
        db.add(Activity(ticket_id=ident, kind="Ticket updated", data=changes))
    if body.review_note is not None:
        db.add(Activity(ticket_id=ident, kind="Agent review",
                        data={"note": body.review_note.strip(), "category": row.intelligence.get("category"),
                              "priority": row.intelligence.get("urgency")}))
    if changes or body.review_note is not None:
        db.commit()
    return ticket(ident, db)


class Selection(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=100)


@app.post("/api/intelligence")
def intelligence(body: Selection, db=Depends(session)):
    lock_sources(db)
    orders = order_index(db)
    result = []
    for ident in dict.fromkeys(body.ids):
        row = ticket_for(db, ident)
        row.intelligence = analyze(row.data)
        db.add(Activity(ticket_id=ident, kind="Intelligence reprocessed", data=row.intelligence))
        result.append(view(row, orders))
    index_publication(db)
    db.commit()
    return result


@app.get("/api/alerts")
def alerts(db=Depends(session)):
    return {"count": sum(row["urgency"] == "High" and row["status"] != "Resolved" for row in rows(db, True))}


@app.post("/api/responses/draft")
def draft(body: Selection, db=Depends(session)):
    if len(body.ids) > 5 or len(set(body.ids)) != len(body.ids):
        raise HTTPException(422, "Select one to five distinct tickets.")
    orders = order_index(db)
    result = []
    for ident in body.ids:
        row = view(ticket_for(db, ident), orders)
        greeting = f"Hello {row['customer_name']}," if row.get("customer_name") else "Hello,"
        reference = f" regarding order {row['order_id']}" if row.get("order_id") else ""
        result.append({"id": ident, "category": row["category"], "text":
                       f"{greeting}\n\nThank you for contacting NovaCart{reference}. We’re reviewing your feedback and will follow up once we’ve verified the details.\n\nNovaCart Support"})
    return sorted(result, key=lambda item: item["category"])


class Draft(BaseModel):
    id: str
    text: str = Field(min_length=1, max_length=8000)


class Approval(BaseModel):
    drafts: list[Draft] = Field(min_length=1, max_length=5)
    approved: Literal[True]


@app.post("/api/responses/simulate", dependencies=[Depends(admin)])
def simulate(body: Approval, db=Depends(session)):
    if len({entry.id for entry in body.drafts}) != len(body.drafts):
        raise HTTPException(422, "Select distinct tickets.")
    for entry in body.drafts:
        if not entry.text.strip():
            raise HTTPException(422, "Response text cannot be blank.")
        ticket_for(db, entry.id)
        for kind in ("Response approved", "Response simulated"):
            db.add(Activity(ticket_id=entry.id, kind=kind, data={"response": entry.text.strip()}))
    db.commit()
    return {"simulated": len(body.drafts)}


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=300)


class AssistantQuestion(Question):
    start: date | None = None
    end: date | None = None
    carrier: str | None = Field(None, max_length=120)
    region: str | None = Field(None, max_length=120)


@app.post("/api/assistant")
def ask_assistant(body: AssistantQuestion, response: Response, db=Depends(session)):
    if not body.question.strip():
        raise HTTPException(422, "Enter a question about the published dataset.")
    if body.start and body.end and body.start > body.end:
        raise HTTPException(422, "The start date must be on or before the end date.")
    response.headers["Cache-Control"] = "no-store"
    return answer_question(db, body.question, body.model_dump(mode="json", exclude={"question"}))


@app.post("/api/ask")
def ask_novacart(body: Question, request: Request, db=Depends(session)):
    return ask(body.question, select(db, request))


@app.get("/api/customers")
def customers(q: str = Query("", max_length=200), db=Depends(session)):
    profiles = {}
    for row in [*order_index(db).values(), *rows(db)]:
        ident = row.get("customer_id")
        if ident:
            profile = profiles.setdefault(ident, {"id": ident})
            if row.get("customer_name"):
                profile["name"] = row["customer_name"]
    term = q.strip().casefold()
    return [profile for _, profile in sorted(profiles.items()) if term in profile["id"].casefold()
            or term in profile.get("name", "").casefold()][:100]


@app.get("/api/customers/{ident}")
def customer(ident: str, db=Depends(session)):
    orders = order_index(db)
    feedback = [row for row in rows(db) if row.get("customer_id") == ident]
    complaints = [row for row in rows(db, True) if row.get("customer_id") == ident]
    linked = {row.get("order_id") for row in feedback}
    matching_orders = [row for key, row in orders.items() if row.get("customer_id") == ident or key in linked]
    if not feedback and not matching_orders:
        raise HTTPException(404, "Customer not found.")
    name = next((row["customer_name"] for row in [*feedback, *matching_orders] if row.get("customer_name")), None)
    return {"id": ident, "name": name, "orders": matching_orders, "feedback": feedback,
            "complaints": complaints, "activity": activity(db, [row["id"] for row in complaints])}


@app.get("/api/evaluation/template")
def labels_template(limit: int = Query(250, ge=1, le=5000), db=Depends(session)):
    active = rows(db, True)
    digests = {row["id"]: text_digest(row.get("text", "")) for row in active}
    labels = {row.ticket_id: row.category for row in db.query(Label) if row.text_digest in (None, digests.get(row.ticket_id))}
    urgency = {row.ticket_id: row.urgency for row in db.query(UrgencyLabel) if row.text_digest in (None, digests.get(row.ticket_id))}
    strata = defaultdict(deque)
    for row in sorted(active, key=lambda row: sha256(row["id"].encode()).hexdigest()):
        strata[row["category"], row["urgency"]].append(row)
    selected = []
    queues = deque(strata.values())
    while queues and len(selected) < limit:
        queue = queues.popleft()
        selected.append(queue.popleft())
        if queue:
            queues.append(queue)
    return csv_response("human-review", (
        {"ticket_id": row["id"], "text": row.get("text", ""), "text_digest": digests[row["id"]], "predicted_category": row["category"],
         "prediction_source": row["source"], "applied_urgency": row["urgency"], "human_category": labels.get(row["id"], ""),
         "human_urgency": urgency.get(row["id"], ""),
         "human_verified": "yes" if row["id"] in labels or row["id"] in urgency else ""} for row in selected
    ), ["ticket_id", "text", "text_digest", "predicted_category", "prediction_source", "applied_urgency",
        "human_category", "human_urgency", "human_verified"])


@app.post("/api/evaluation/labels", dependencies=[Depends(admin)])
def import_labels(file: UploadFile = File(...), db=Depends(session)):
    frame = read_csv(upload(file))
    if not {"ticket_id", "human_verified"}.issubset(frame.columns) or not {"human_category", "human_urgency"}.intersection(frame.columns):
        raise HTTPException(422, "Use the human review template and complete its verification fields.")
    lock_sources(db)
    verified = {}
    for row in frame.to_dict("records"):
        ident = row["ticket_id"].strip()
        label = row.get("human_category", "").strip()
        urgency = row.get("human_urgency", "").strip().title()
        if row["human_verified"].strip().casefold() not in {"true", "yes", "1"}:
            continue
        digest = text_digest(ticket_for(db, ident).data.get("text", ""))
        if row.get("text_digest") and row["text_digest"] != digest:
            raise HTTPException(409, f"Feedback for {ident} changed. Export a fresh review sheet.")
        if (not label and not urgency) or len(label) > 200 or (urgency and urgency not in {"Low", "Medium", "High"}):
            raise HTTPException(422, "Supply a human category up to 200 characters, an urgency of Low, Medium or High, or both.")
        if ident in verified and verified[ident] != (label, urgency, digest):
            raise HTTPException(422, "One ticket has conflicting verified labels.")
        verified[ident] = (label, urgency, digest)
    if not verified:
        raise HTTPException(422, "No human-verified labels found.")
    for ident, (label, urgency, digest) in verified.items():
        if label:
            db.merge(Label(ticket_id=ident, category=label, text_digest=digest))
        if urgency:
            db.merge(UrgencyLabel(ticket_id=ident, urgency=urgency, text_digest=digest))
    db.commit()
    return {"verified": len(verified)}


@app.get("/api/evaluation")
def evaluation(source: Literal["Rules", "Classifier"] = "Rules", db=Depends(session),
               target: Literal["category", "urgency"] = "category"):
    model, state = configured_model()
    labels = {row.ticket_id: row for row in db.query(Label if target == "category" else UrgencyLabel)}
    eligible = [row for row in rows(db, True) if row["id"] in labels and
                labels[row["id"]].text_digest in (None, text_digest(row.get("text", "")))]
    if target == "urgency":
        predicted = [row["urgency"] for row in eligible]
        source = "Applied priority"
    elif source == "Classifier" and model is not None:
        eligible = [row for row in eligible if row.get("text", "").strip()]
        try:
            predicted = [str(value) for value in model.predict([row["text"] for row in eligible])] if eligible else []
        except Exception:
            predicted, eligible = [], []
            state = "Configured classifier could not process the evaluation text"
    elif source == "Rules":
        eligible = [row for row in eligible if row["source"] == "Rules"]
        predicted = [row["category"] for row in eligible]
    else:
        eligible, predicted = [], []
    summary = {"model": state, "verified": len(labels), "evaluated": len(predicted), "source": source, "target": target}
    if not predicted:
        return {**summary, "metrics": None, "errors": []}
    actual = [getattr(labels[row["id"]], target) for row in eligible]
    classes = sorted(set(actual + predicted))
    precision, recall, f1, support = precision_recall_fscore_support(actual, predicted, labels=classes, zero_division=0)
    return {**summary, "classes": classes, "matrix": confusion_matrix(actual, predicted, labels=classes).tolist(),
            "metrics": [{"category": name, "precision": float(precision[i]), "recall": float(recall[i]),
                         "f1": float(f1[i]), "support": int(support[i])} for i, name in enumerate(classes)],
            "errors": [{"ticket_id": row["id"], "actual": a, "predicted": p, "text": row.get("text", "")}
                       for row, a, p in zip(eligible, actual, predicted) if a != p]}


@app.get("/api/reports/pdf")
def report_pdf(request: Request, db=Depends(session)):
    summary = overview(request, db)
    summary["risk"] = prediction_summary(db, cohort="supplied")
    urgent = [row for row in select(db, request) if row["urgency"] == "High" and row["status"] != "Resolved"]
    urgent.sort(key=lambda row: (row.get("date", ""), row["id"]), reverse=True)
    filters = {key: request.query_params[key] for key in ("start", "end", "region", "carrier", "category", "urgency", "status")
               if request.query_params.get(key)}
    content = make_report(summary, urgent[:10], evaluation("Classifier", db), filters, evaluation("Rules", db, "urgency"))
    return Response(content, media_type="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="novacart-cx-report.pdf"'})


@app.get("/api/reports/{kind}")
def reports(kind: Literal["complaints", "analytics"], request: Request, db=Depends(session)):
    if kind == "complaints":
        return csv_response(kind, select(db, request), ["id", "customer_id", "customer_name", "order_id", "date",
                            "text", "category", "urgency", "region", "carrier", "status", "assignee", "action", "source"])
    summary = overview(request, db)
    output = [{"metric": key, "value": summary[key]} for key in ("feedback", "complaints", "rated", "rating_average")]
    for metric in ("date", "region", "carrier", "category", "urgency", "status", "ratings"):
        output.extend({"metric": metric, "group": entry["name"], "value": entry["count"]} for entry in summary[metric])
    output.extend({"metric": "Limitation", "group": value} for value in [*LIMITATIONS, configured_model()[1]])
    return csv_response(kind, output, ["metric", "group", "value"])


if static_directory := os.getenv("NOVACART_STATIC_DIR"):
    app.mount("/", StaticFiles(directory=static_directory, html=True), name="frontend")
