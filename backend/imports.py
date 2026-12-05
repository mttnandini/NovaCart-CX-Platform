import csv
import hashlib
import io
import re
from collections import Counter
from datetime import datetime

import pandas as pd
from fastapi import HTTPException

from .db import Feedback, Import, Order
from .delivery_model import RAW_FEATURES
from .intelligence import HIGH, RULES

ORDER_KINDS = {"orders", "order_analytics", "dispatch"}

ALIASES = {
    "feedback_id": ["feedbackid", "ticketid", "reviewid", "complaintid", "feedbackkey"],
    "order_id": ["orderid", "ordernumber", "orderkey"],
    "customer_id": ["customerid", "userid", "customerkey", "customeruniqueid"],
    "customer_name": ["customername", "fullname", "name"],
    "text": ["text", "feedback", "feedbacktext", "complainttext", "comment", "reviewtext", "description", "reviewcommentmessage", "feedbackcomment", "complaintdescription"],
    "date": ["date", "feedbackdate", "reviewdate", "createdat", "reviewcreationdate", "timestamp", "complaintdate"],
    "order_date": ["orderdate", "orderpurchasetimestamp", "purchasedate"],
    "dispatch_date": ["dispatchdate", "shippeddate"],
    "promised_date": ["promiseddate", "estimateddeliverydate"],
    "delivered_date": ["delivereddate", "deliverydate"],
    "order_status": ["orderstatus"],
    "warehouse_id": ["warehouseid", "fulfillmentcenterid"],
    "is_simulated": ["issimulated", "simulated"],
    "was_late": ["waslate", "islate"],
    "outcome_known": ["outcomeknown", "deliveryoutcomeknown"],
    "region": ["region", "shippingregion", "customerregion", "state", "customerstate"],
    "carrier": ["carrier", "shippingcarrier", "carriername", "logisticsprovider"],
    "category": ["complaintcategory", "category", "issuecategory", "predictedcategory", "complainttype"],
    "urgency": ["urgency", "priority", "urgencylevel"],
    "rating": ["rating", "reviewscore", "stars", "customerrating"],
    "complaint": ["iscomplaint", "complaintflag", "complaint", "feedbacktype", "feedbacklabel"],
}
TRUE = {"yes", "true", "1", "1.0", "complaint", "ticket"}
FALSE = {"no", "false", "0", "0.0", "positive", "neutral", "praise", "review", "non-complaint", "non complaint", "not complaint", "not a complaint", "non_complaint"}
NULLS = {"", "null", "nan", "n/a", "none", "<na>"}


def normalized(value):
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def read_csv(raw):
    try:
        try:
            body = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            body = raw.decode("cp1252")
        if "\x00" in body:
            raise ValueError("CSV contains a NUL character")
        frame = pd.read_csv(io.StringIO(body), sep=None, engine="python", dtype=str, keep_default_na=False)
        if len(frame.columns) == 1 or len(str(frame.columns[0])) <= 1:
            comma = pd.read_csv(io.StringIO(body), dtype=str, keep_default_na=False)
            if len(comma.columns) >= len(frame.columns):
                frame = comma
        frame.columns = [str(col).strip() for col in frame.columns]
        if len(set(frame.columns)) != len(frame.columns):
            raise ValueError("Ambiguous headers")
        return frame
    except (ValueError, csv.Error) as exc:
        raise HTTPException(422, "Could not read the CSV. Check its headers, encoding and quoting.") from exc


def detect_kind(mapping):
    if mapping["feedback_id"] or mapping["text"]:
        order_details = ("order_date", "dispatch_date", "promised_date", "delivered_date", "order_status", "carrier", "region")
        return "joined" if mapping["order_id"] and any(mapping[field] for field in order_details) else "feedback"
    if mapping["order_id"]:
        if mapping["delivered_date"]:
            return "order_analytics"
        if mapping["dispatch_date"]:
            return "dispatch"
        if mapping["was_late"] or mapping["order_status"]:
            return "order_analytics"
        return "orders"
    return "feedback"


def prepare(db, raw, kind, override=None, allowed_feedback=(), overlap_feedback=False):
    frame = read_csv(raw)
    if kind not in ORDER_KINDS | {"feedback", "joined", "auto"}:
        raise HTTPException(422, "Choose a supported dataset type.")
    columns = list(frame.columns)
    lookup = {normalized(col): col for col in columns}
    mapping = {}
    for field, aliases in ALIASES.items():
        found = next((lookup[a] for a in [normalized(field), *aliases] if a in lookup), "")
        mapping[field] = found
    detected = detect_kind(mapping)
    kind = detected if kind == "auto" else kind
    if kind in ORDER_KINDS and not mapping["order_date"]:
        mapping["order_date"], mapping["date"] = mapping["date"], ""
    type_column = lookup.get("type")
    if kind not in ORDER_KINDS and not mapping["complaint"] and type_column:
        types = {str(value or "").strip().casefold() for value in frame[type_column]} - NULLS
        if types and types <= {"ticket", "review"}:
            mapping["complaint"] = type_column
    if override is not None:
        if not isinstance(override, dict) or any(
            field not in ALIASES or not isinstance(column, str) or (column and column not in columns)
            for field, column in override.items()
        ):
            raise HTTPException(422, "Mapping contains unknown fields or columns.")
        mapping.update(override)
    required = ["order_id"] if kind in ORDER_KINDS else ["feedback_id", "text"]
    if kind == "joined":
        required.append("order_id")
    errors = [f"Map {field.replace('_', ' ')} to a CSV column." for field in required if not mapping[field]]
    key = hashlib.sha256(kind.encode() + b"\x00" + raw).hexdigest()
    prior = db.get(Import, key) is not None
    if kind in ORDER_KINDS:
        prior = prior or any(db.get(Import, hashlib.sha256(other.encode() + b"\x00" + raw).hexdigest())
                             is not None for other in ORDER_KINDS - {kind})
    existing_feedback = {entry.id for entry in db.query(Feedback.id).filter(Feedback.active.is_(True))}
    existing_feedback.difference_update(allowed_feedback)
    existing_orders = {entry.id for entry in db.query(Order.id)}
    warnings = {"missing": Counter(), "invalid_dates": Counter(), "duplicate_ids": 0,
                "existing_ids": 0, "skipped_rows": 0, "invalid_ratings": 0, "unknown_complaint_flags": 0}
    records, sample, seen = [], [], set()
    for row in frame.to_dict(orient="records") if not errors else []:
        data = {}
        for field, column in mapping.items():
            if not column:
                continue
            value = str(row[column] or "").strip()
            if value.casefold() in NULLS:
                warnings["missing"][field] += 1
                continue
            if field == "date" or field.endswith("_date"):
                try:
                    parsed = datetime.fromisoformat(value)
                except ValueError:
                    try:
                        parsed = datetime.strptime(value, "%m/%d/%Y %H:%M:%S")
                    except ValueError:
                        parsed = pd.to_datetime(value, errors="coerce")
                    if pd.isna(parsed):
                        warnings["invalid_dates"][field] += 1
                        continue
                if field in {"order_date", "dispatch_date", "delivered_date", "promised_date"} and re.search(r"\d{1,2}:\d{2}", value):
                    data[field.replace("_date", "_timestamp")] = parsed.isoformat()
                value = parsed.date().isoformat()
            if field == "rating":
                try:
                    value = float(value)
                    if not 1 <= value <= 5:
                        raise ValueError()
                except ValueError:
                    warnings["invalid_ratings"] += 1
                    continue
            data[field] = value
        if kind == "dispatch":
            dispatch_inputs = {field: str(row[column]).strip() for field in RAW_FEATURES
                               if (column := lookup.get(normalized(field)))}
            for field in ("order_date", "dispatch_date"):
                if field in data and mapping[field] == lookup.get(normalized(field)):
                    dispatch_inputs[field] = data[field]
                else:
                    dispatch_inputs.pop(field, None)
            data["dispatch_features"] = dispatch_inputs
        id_field = required[0]
        ident = data.get(id_field)
        if not ident:
            warnings["skipped_rows"] += 1
            continue
        if ident in seen:
            warnings["duplicate_ids"] += 1
            continue
        seen.add(ident)
        if ident in (existing_orders if kind in ORDER_KINDS else existing_feedback):
            warnings["existing_ids"] += 1
            if kind not in ORDER_KINDS and not overlap_feedback:
                continue
        flag = data.get("complaint", "").casefold()
        if flag and flag not in TRUE | FALSE:
            warnings["unknown_complaint_flags"] += 1
        # Text inference is only used when there is no recognized explicit flag.
        is_complaint = flag in TRUE or (flag not in FALSE and (
            bool(data.get("category")) or any(re.search(rule, data.get("text", ""), re.I) for rule in RULES.values())
            or bool(re.search(HIGH, data.get("text", ""), re.I))
            or bool(re.search(r"\b(complaint|never delivered)\b", data.get("text", ""), re.I))
        ))
        records.append((ident, data, is_complaint))
        if len(sample) < 8:
            sample.append({**{field: value for field, value in data.items() if field != "dispatch_features"},
                           **({"detected_complaint": is_complaint} if kind not in ORDER_KINDS else {})})
    result = dict(kind=kind, detected_kind=detected, columns=columns, mapping=mapping, errors=errors, warnings=warnings, total=len(frame),
                  ready=len(records), duplicate_import=prior, sample=sample, unmapped=sorted(set(columns) - set(mapping.values())))
    return key, result, records


