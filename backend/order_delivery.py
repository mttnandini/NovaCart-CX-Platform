"""Order lifecycle and persisted dispatch forecasts for the operational dashboard."""

import json
import re
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
from zoneinfo import ZoneInfo

from .db import Dataset, DeliveryPrediction, DeliverySettings, Extract, Feedback, Import, Order, OrderTracking, SourceRow, WarehouseCutoff
from .delivery import actual_outcome, model_predictions, risk_details, supplied_prediction
from .delivery_model import DEFAULT_THRESHOLD, configured_delivery_model
from .imports import TRUE

STAGES = ("Received", "Processing", "Dispatched", "Delivered", "Delayed")
ORDER_ESTIMATE_REASON = ("Order-stage prediction needs historical snapshots captured at order receipt, "
                         "the original customer promise, and verified delivery outcomes linked by order ID. "
                         "The available dispatch extract does not establish which fields were known at receipt.")
CLOSED_STATUSES = {"cancelled", "canceled", "returned", "refunded"}


def recorded_status(order):
    return re.sub(r"[^a-z0-9]+", " ", order.get("order_status", "").lower()).strip()


def lifecycle(order, now):
    status = recorded_status(order)
    if order.get("delivered_date") or status in {"delivered", "completed", "complete"}:
        return "Delivered", "Delivery date or completed status in the imported record."
    if status in CLOSED_STATUSES:
        stage = "Dispatched" if order.get("dispatch_date") else "Received"
        return stage, f"Last known stage. Imported status is {status}."
    if actual_outcome(order) in {"Late", "On time"}:
        return "Delivered", "A verified delivery outcome is present in the imported record."
    promise = order.get("promised_timestamp")
    deadline = datetime.fromisoformat(promise) if promise else None
    overdue = False
    if deadline and deadline.tzinfo is not None:
        overdue = now > deadline
    elif order.get("promised_date"):
        # Date-only promises are overdue after the full promised day, in the workspace timezone.
        overdue = order["promised_date"] < now.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    if status in {"late", "delayed", "delivery exception", "delivery delayed"} or overdue:
        return "Delayed", "Imported delay status or promised deadline passed without an imported delivery."
    if order.get("dispatch_date") or status in {"dispatched", "shipped", "in transit", "out for delivery"}:
        return "Dispatched", "Dispatch date or shipment status in the imported record."
    if status in {"processing", "packing", "packed", "preparing", "picking", "confirmed", "ready to ship"}:
        return "Processing", "Fulfillment is in progress in the imported record."
    return "Received", "Order is present without an imported fulfillment event."


def threshold_for(db):
    settings = db.get(DeliverySettings, 1)
    return settings.high_threshold if settings else DEFAULT_THRESHOLD


def sync_orders(db, identifiers=None):
    """Re-score only affected orders with changed dispatch inputs or a new model version."""
    db.flush()
    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    threshold = threshold_for(db)
    artifact = configured_delivery_model()
    version = artifact["version"] if artifact else None
    ids = list(identifiers) if identifiers is not None else None
    if ids is None:
        ids = sorted({row.id for row in db.query(Order.id)} | {row.order_id for row in db.query(OrderTracking.order_id)})
    for offset in range(0, len(ids), 500):
        batch = ids[offset:offset + 500]
        orders = {row.id: row.data for row in db.query(Order).filter(Order.id.in_(batch))}
        states = {row.order_id: row for row in db.query(OrderTracking).filter(OrderTracking.order_id.in_(batch))}
        pending = {}
        for ident in batch:
            state = states.get(ident)
            if ident not in orders:
                if state:
                    state.alert_active = False
                    state.feature_digest = ""
                    state.prediction = None
                continue
            if state is None:
                state = OrderTracking(order_id=ident, first_seen=stamp, feature_digest="", alert_active=False)
                db.add(state)
                states[ident] = state
            order = orders[ident]
            digest = sha256(json.dumps([version, order.get("dispatch_date"), order.get("dispatch_features")],
                                       sort_keys=True).encode()).hexdigest()
            if state.feature_digest != digest:
                pending[ident] = order
                state.feature_digest = digest
        forecasts = model_predictions(artifact, pending, "new")
        for ident, order in orders.items():
            state = states[ident]
            if ident in pending:
                forecast = forecasts.get(ident)
                state.prediction = {**forecast, "predicted_at": stamp, "promise_at_scoring": order.get("promised_date"),
                                    "promise_timestamp_at_scoring": order.get("promised_timestamp")} if forecast else None
            prediction = current_forecast(order, state)
            stage, _ = lifecycle(order, now)
            high = prediction is not None and prediction["probability"] >= threshold
            active = high and stage != "Delivered" and recorded_status(order) not in CLOSED_STATUSES
            if active and not state.alert_active:
                state.alert_opened = stamp
            state.alert_active = active
    return len(ids)


def current_forecast(order, state):
    forecast = state.prediction if state else None
    if forecast and (forecast["promise_at_scoring"] != order.get("promised_date") or
                     forecast["promise_timestamp_at_scoring"] != order.get("promised_timestamp")):
        return None
    return forecast


def cutoff_for(order, cutoff):
    if cutoff is None:
        return {"status": "Not configured", "detail": "A verified local cutoff time and IANA time zone are needed for this warehouse."}
    timestamp = order.get("order_timestamp")
    received = datetime.fromisoformat(timestamp) if timestamp else None
    config = {"warehouse_id": cutoff.warehouse_id, "cutoff": cutoff.cutoff, "timezone": cutoff.timezone}
    if received is None or received.tzinfo is None:
        return {**config, "status": "Not available", "detail": "An order receipt timestamp with a UTC offset is needed."}
    local = received.astimezone(ZoneInfo(cutoff.timezone))
    missed = local.strftime("%H:%M:%S") >= cutoff.cutoff + ":00"
    return {**config, "status": "Same-day cutoff missed" if missed else "Before same-day cutoff",
            "detail": "Compares receipt time with the configured daily cutoff. Warehouse processing and carrier schedules still need verification."}


def order_row(ident, order, state, historical, threshold, cutoff, now):
    stage, reason = lifecycle(order, now)
    prediction = current_forecast(order, state) or historical
    risk = ("High" if prediction["probability"] >= threshold else "Below cutoff") if prediction else "Not available"
    simulated = str(order.get("is_simulated", "")).casefold() in TRUE
    terminal = stage == "Delivered" or recorded_status(order) in CLOSED_STATUSES
    action = "Review the recorded delivery outcome." if stage == "Delivered" else "Monitor the next fulfillment update."
    if terminal and stage != "Delivered":
        action = "Verify the imported closed status before taking action."
    elif stage == "Delayed":
        action = "Verify the promised date and latest fulfillment or carrier update."
    elif risk == "High" and prediction["source"] == "New dispatch" and not terminal:
        action = "Check the latest carrier scan and confirm whether the promised date is still achievable."
    elif risk == "High" and prediction["source"] == "Historical holdout" and not terminal:
        action = "Use this score for retrospective analysis."
    return {"order_id": ident, "customer_id": order.get("customer_id"), "order_date": order.get("order_date"),
            "promised_date": order.get("promised_date"), "dispatch_date": order.get("dispatch_date"),
            "carrier": order.get("carrier"), "region": order.get("dispatch_features", {}).get("shipping_region") or order.get("region"),
            "status": stage, "status_reason": reason, "actual_outcome": actual_outcome(order), "risk_level": risk,
            "prediction": prediction, "first_seen": state.first_seen if state else None, "simulated": simulated,
            "prediction_note": ("The promised date changed after scoring. A new prediction for the revised promise is unavailable."
                                if state and state.prediction and not prediction else None),
            "alert_opened": state.alert_opened if state and state.alert_active else None,
            "recommended_action": action, "can_draft": not terminal and (stage == "Delayed" or bool(state and state.alert_active)),
            "warehouse_cutoff": cutoff_for(order, cutoff)}


def dashboard(db, filters, page, size):
    orders = {row.id: row.data for row in db.query(Order)}
    tracking = {row.order_id: row for row in db.query(OrderTracking)}
    warehouse_configs = {row.warehouse_id: row for row in db.query(WarehouseCutoff)}
    artifact = configured_delivery_model()
    historical = model_predictions(artifact, orders, "historical")
    threshold = threshold_for(db)
    now = datetime.now(timezone.utc)
    if artifact:
        for prediction in historical.values():
            prediction["predicted_at"] = artifact["trained_at"]
    items = [order_row(ident, order, tracking.get(ident), historical.get(ident), threshold,
                       warehouse_configs.get(order.get("warehouse_id")), now) for ident, order in orders.items()]
    options = {key: sorted({row[key] for row in items if row[key]}) for key in ("carrier", "region")}

    def included(row):
        if any(filters.get(key) and row[key] != filters[key] for key in ("carrier", "region", "status", "risk_level")):
            return False
        if filters.get("origin") in {"imported", "simulated"} and row["simulated"] != (filters["origin"] == "simulated"):
            return False
        day = row["order_date"]
        if filters.get("start") and (not day or day < filters["start"]):
            return False
        return not filters.get("end") or (day is not None and day <= filters["end"])

    items = [row for row in items if included(row)]
    items.sort(key=lambda row: (bool(row["alert_opened"]), row["order_date"] or "", row["order_id"]), reverse=True)
    trend = Counter((row["order_date"] or "Unknown")[:7] for row in items if row["risk_level"] == "High")
    alerts = [row for row in items if row["alert_opened"] and not row["simulated"]]
    simulated_alerts = sum(bool(row["alert_opened"]) and row["simulated"] for row in items)
    start = (page - 1) * size
    return {"items": items[start:start + size], "total": len(items), "options": options, "threshold": threshold,
            "scored": sum(row["prediction"] is not None for row in items),
            "high_risk": sum(row["risk_level"] == "High" for row in items),
            "active_alerts": len(alerts), "simulated_alerts": simulated_alerts,
            "alerts": [{"order_id": row["order_id"], "opened_at": row["alert_opened"],
                        "recommendation": row["recommended_action"]} for row in alerts[:20]],
            "trend": [{"name": month, "count": count} for month, count in sorted(trend.items())],
            "order_stage": {"status": "Not available", "reason": ORDER_ESTIMATE_REASON},
            "warehouse_cutoffs": [{"warehouse_id": row.warehouse_id, "cutoff": row.cutoff, "timezone": row.timezone}
                                  for row in sorted(warehouse_configs.values(), key=lambda row: row.warehouse_id)]}


def shipment_timeline(order):
    milestones = (("order", "Order placed"), ("dispatch", "Dispatched"), ("delivered", "Delivered"))
    events = []
    for sequence, (field, label) in enumerate(milestones):
        day = order.get(field + "_date")
        stamp = order.get(field + "_timestamp")
        if day:
            events.append((day, datetime.fromisoformat(stamp) if stamp else None, sequence,
                           {"event": label, "date": day, "timestamp": stamp}))
    # Compare instants if every milestone has an offset. Otherwise, use recorded calendar
    # dates and prefer the natural milestone sequence when any time on that date is missing.
    if all(stamp and stamp.utcoffset() is not None for _, stamp, _, _ in events):
        events.sort(key=lambda item: (item[1], item[2]))
    else:
        local_time_days = {day for day, _, _, _ in events
                           if all(stamp is not None and stamp.tzinfo is None
                                  for other_day, stamp, _, _ in events if other_day == day)}
        events.sort(key=lambda item: (item[0], item[1].time().isoformat() if item[0] in local_time_days else "", item[2]))
    return [item[3] for item in events]


def tracking_detail(db, ident):
    # Pin a single published snapshot even when an import commits during the lookup.
    db.connection().exec_driver_sql("BEGIN")
    row = db.get(Order, ident)
    if row is None:
        return None
    now = datetime.now(timezone.utc)
    order = row.data
    tracking = db.get(OrderTracking, row.id)
    forecast = current_forecast(order, tracking)
    supplied = db.get(DeliveryPrediction, row.id)
    if supplied:
        forecast = supplied_prediction(supplied)
    elif forecast is None:
        artifact = configured_delivery_model()
        forecast = model_predictions(artifact, {row.id: order}, "historical").get(row.id)
        if forecast:
            forecast["predicted_at"] = artifact["trained_at"]
    threshold = threshold_for(db)
    item = order_row(row.id, order, tracking, forecast, threshold, None, now)
    risk = risk_details(row.id, order, forecast, threshold) if forecast else None
    sources = db.query(Import.filename, Import.created, Extract.source_date).select_from(SourceRow).join(
        Dataset, Dataset.id == SourceRow.dataset_id
    ).join(Import, Import.id == Dataset.id).outerjoin(Extract, Extract.id == Dataset.id).filter(
        SourceRow.entity == "order", SourceRow.record_id == row.id, Dataset.status == "Active"
    ).order_by(Dataset.sequence.desc()).all()
    timeline = shipment_timeline(order)
    dated_sources = [source.source_date for source in sources if source.source_date]
    latest_date = max(dated_sources, default=None)
    basis = "Declared source date" if latest_date else None
    if latest_date is None and timeline:
        latest_date = max(event["date"] for event in timeline)
        basis = "Latest recorded shipment milestone"
    count = db.query(Feedback.id).filter(Feedback.active.is_(True), Feedback.complaint.is_(True),
                                         Feedback.data["order_id"].as_string() == row.id).count()
    return {
        **{key: item[key] for key in ("order_id", "order_date", "dispatch_date", "promised_date", "region",
                                     "status", "status_reason", "actual_outcome", "simulated")},
        "recorded_status": order.get("order_status"), "carrier": risk["carrier"] if risk else item["carrier"],
        "delivered_date": order.get("delivered_date"), "timeline": timeline, "risk": risk,
        "complaint_count": count, "recommended_action": (risk or {}).get("investigation") or item["recommended_action"],
        "from_csv": True if sources else None, "sources": [dict(source._mapping) for source in sources],
        "latest_source_date": latest_date, "latest_source_date_basis": basis, "refreshed_at": now.isoformat(),
    }


def draft_for_order(ident, order, state, now):
    stage, _ = lifecycle(order, now)
    if stage == "Delivered" or recorded_status(order) in CLOSED_STATUSES:
        return None
    if stage != "Delayed" and not (state and state.alert_active):
        return None
    if str(order.get("is_simulated", "")).casefold() in TRUE:
        return {"simulated": True, "text": f"Simulation only. Draft for sample order {ident}. We are checking its shipment status."}
    return {"simulated": False,
            "text": f"Hello, we are checking the latest status of order {ident} and will share an update when we can verify the delivery timing."}
