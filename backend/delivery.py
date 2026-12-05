from collections import defaultdict
from datetime import datetime, timezone
from math import isfinite

from fastapi import HTTPException

from .db import DeliveryPrediction, Order
from .delivery_model import DEFAULT_THRESHOLD, RAW_FEATURES, configured_delivery_model, evaluate, predict_new
from .imports import FALSE, TRUE, read_csv

DISPATCH_FEATURES = {
    "order_date", "dispatch_date", "promised_date", "dispatch_month", "order_amount", "discount_amount",
    "items", "main_category", "customer_region", "shipping_region", "is_first_order", "account_age_days",
    "carrier", "service_level", "lane_load_ratio", "dispatch_days", "promised_days", "dispatch_on_the_hour",
}


def actual_outcome(order):
    known = str(order.get("outcome_known", "")).casefold()
    if known in FALSE:
        return "Unknown"
    delivered, promised = order.get("delivered_date"), order.get("promised_date")
    flag = str(order.get("was_late", "")).casefold()
    if (known in TRUE or delivered) and flag in TRUE | FALSE:
        return "Late" if flag in TRUE else "On time"
    if delivered and promised:
        if order.get("delivered_timestamp") and order.get("promised_timestamp"):
            actual, deadline = (datetime.fromisoformat(order[key]) for key in ("delivered_timestamp", "promised_timestamp"))
            if (actual.tzinfo is None) == (deadline.tzinfo is None):
                return "Late" if actual > deadline else "On time"
        return "Late" if delivered > promised else "On time"
    return "Unknown"


def filter_orders(orders, params):
    params = params or {}
    for order in orders:
        if any(params.get(key) and params[key] != order.get(key) for key in ("region", "carrier")):
            continue
        date = order.get("dispatch_date") or order.get("order_date")
        if (params.get("start") and (not date or date < params["start"])) or (
            params.get("end") and (not date or date > params["end"])
        ):
            continue
        yield order


def delivery_summary(orders, params=None):
    totals = {"late": 0, "on_time": 0, "unknown": 0}
    dimensions = {key: defaultdict(lambda: totals.fromkeys(totals, 0)) for key in ("region", "carrier")}
    for order in filter_orders(orders, params):
        key = {"Late": "late", "On time": "on_time", "Unknown": "unknown"}[actual_outcome(order)]
        totals[key] += 1
        for field, counts in dimensions.items():
            counts[order.get(field) or "Unknown"][key] += 1

    def rate(counts):
        known = counts["late"] + counts["on_time"]
        return {**counts, "known": known, "late_rate": round(counts["late"] / known * 100, 2) if known else None}

    return {**rate(totals), **{key: [{"name": name, **rate(counts)} for name, counts in sorted(values.items())]
                               for key, values in dimensions.items()}}


def model_predictions(artifact, orders, cohort):
    predictions = {}
    if artifact is None:
        return predictions
    if cohort in {"all", "historical"}:
        for ident, (day, score, _) in artifact["historical"].items():
            if ident in orders and orders[ident].get("dispatch_date") == day:
                predictions[ident] = (score, "Historical holdout")
    if cohort in {"all", "new"}:
        inputs = {ident: order["dispatch_features"] for ident, order in orders.items()
                  if order.get("dispatch_features", {}).get("dispatch_date") and
                  order["dispatch_features"]["dispatch_date"] == order.get("dispatch_date") and
                  order["dispatch_date"] > artifact["source_last_day"] and ident not in artifact["seen_ids"]}
        predictions.update({ident: (score, "New dispatch") for ident, score in predict_new(artifact, inputs).items()})
    return {ident: {"probability": score, "source": source, "model_version": artifact["version"],
                    "predicted_at": None, "features": list(RAW_FEATURES)}
            for ident, (score, source) in predictions.items()}


def supplied_prediction(row):
    return {"probability": row.probability, "source": "Supplied prediction", "model_version": row.model_version,
            "predicted_at": row.predicted_at, "features": row.features}


def risk_details(ident, order, prediction, threshold):
    dispatch = order.get("dispatch_features", {})
    high = prediction["probability"] >= threshold
    actual = actual_outcome(order)
    investigation = None
    if high:
        if prediction["source"] == "Historical holdout" or actual != "Unknown":
            investigation = "Review shipment scans and the delivery timeline during case analysis."
        else:
            investigation = "Verify the latest carrier scan, promised delivery date and any reported lane delays."
    return {"order_id": ident, **prediction, "carrier": dispatch.get("carrier") or order.get("carrier"),
            "region": dispatch.get("shipping_region") or order.get("region"), "actual": actual,
            "high_risk": high, "investigation": investigation}


def ticket_risk(db, ident, order):
    if not order:
        return None
    supplied = db.get(DeliveryPrediction, ident)
    prediction = supplied_prediction(supplied) if supplied else model_predictions(
        configured_delivery_model(), {ident: order}, "all").get(ident)
    return risk_details(ident, order, prediction, DEFAULT_THRESHOLD) if prediction else None


def prediction_summary(db, threshold=DEFAULT_THRESHOLD, cohort="all"):
    orders = {row.id: row.data for row in db.query(Order)}
    supplied = {row.order_id: supplied_prediction(row) for row in db.query(DeliveryPrediction)}
    artifact = configured_delivery_model()
    predictions = model_predictions(artifact, orders, cohort)
    model_counts = {name: sum(row["source"] == source for row in predictions.values()) for name, source in
                    (("historical", "Historical holdout"), ("new", "New dispatch"))}
    if cohort in {"all", "supplied"}:
        predictions.update({ident: row for ident, row in supplied.items() if ident in orders})
    details = [risk_details(ident, orders[ident], prediction, threshold) for ident, prediction in predictions.items()]
    details.sort(key=lambda row: (-row["probability"], row["order_id"]))
    dimensions = {}
    for dimension in ("carrier", "region"):
        groups = defaultdict(list)
        for row in details:
            groups[row[dimension] or "Unknown"].append(row["probability"])
        dimensions[dimension] = [{"name": name, "scored": len(scores), "high_risk": sum(s >= threshold for s in scores),
                                  "mean_risk": sum(scores) / len(scores)} for name, scores in sorted(groups.items())]
    buckets = {"0–<10%": 0, "10–<20%": 0, "20–<50%": 0, "50–100%": 0}
    for row in details:
        score = row["probability"]
        bucket = "0–<10%" if score < .1 else "10–<20%" if score < .2 else "20–<50%" if score < .5 else "50–100%"
        buckets[bucket] += 1
    supplied_linked = sum(ident in orders for ident in supplied)
    status = "Not configured"
    if details:
        sources = {row["source"] for row in details}
        if "Supplied prediction" in sources:
            status = "Model and supplied predictions" if len(sources) > 1 else "Predictions supplied"
        else:
            status = "Model predictions"
    elif supplied and not supplied_linked and cohort in {"all", "supplied"}:
        status = "No predictions linked to active orders"
    return {"status": status, "linked": len(details), "supplied": len(supplied), "supplied_linked": supplied_linked,
            "threshold": threshold, "cohort": cohort, "model_version": artifact["version"] if artifact else None,
            "model_counts": model_counts, "total_dispatched": sum(bool(row.get("dispatch_date")) for row in orders.values()),
            "high_risk": sum(row["high_risk"] for row in details), "rows": details[:100], **dimensions,
            "distribution": [{"name": key, "count": count} for key, count in buckets.items()],
            "evaluation": evaluate(artifact, threshold) if artifact else None}


def ingest_predictions(db, raw):
    frame = read_csv(raw)
    fields = {"order_id", "risk_probability", "model_version", "predicted_at", "feature_columns"}
    if not fields.issubset(frame.columns) or frame.empty:
        raise HTTPException(422, "Supply a nonempty CSV with order_id, risk_probability, model_version, predicted_at and feature_columns.")
    orders = {row.id: row.data for row in db.query(Order)}
    seen = set()
    for number, row in enumerate(frame.to_dict("records"), start=2):
        ident = row["order_id"].strip()
        version = row["model_version"].strip()
        features = sorted({item.strip().casefold() for item in row["feature_columns"].split("|") if item.strip()})
        if ident not in orders or ident in seen:
            raise HTTPException(422, f"Row {number}: order_id must match one active order and appear once in the file.")
        if not features or set(features) - DISPATCH_FEATURES:
            raise HTTPException(422, f"Row {number}: supply only allowlisted dispatch-time feature names, separated by |.")
        try:
            probability = float(row["risk_probability"])
            prediction_time = datetime.fromisoformat(row["predicted_at"].strip())
            if not (isfinite(probability) and 0 <= probability <= 1 and prediction_time.tzinfo and version and len(version) <= 120):
                raise ValueError()
        except ValueError as exc:
            raise HTTPException(422, f"Row {number}: supply a probability from 0 to 1, model version and ISO timestamp with offset.") from exc
        dispatch = orders[ident].get("dispatch_date")
        current = db.get(DeliveryPrediction, ident)
        predicted_at = prediction_time.astimezone(timezone.utc).isoformat()
        if dispatch and prediction_time.date().isoformat() > dispatch:
            raise HTTPException(422, f"Row {number}: prediction date is after the order’s dispatch date.")
        if current and predicted_at <= current.predicted_at:
            raise HTTPException(409, f"Row {number}: a prediction at the same time or newer already exists.")
        seen.add(ident)
        db.merge(DeliveryPrediction(order_id=ident, probability=probability, predicted_at=predicted_at,
                                    model_version=version, features=features))
    return len(seen)
