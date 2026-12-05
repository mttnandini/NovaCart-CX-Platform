"""Bounded, in-memory CSV inference for the public workspace."""

import asyncio
import csv
import io
import os
from datetime import datetime
from zoneinfo import ZoneInfo
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from math import isfinite
from threading import BoundedSemaphore, Lock
from time import monotonic
from typing import Literal

import pandas as pd
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from .delivery import actual_outcome, delivery_summary
from .delivery_model import DEFAULT_THRESHOLD, RAW_FEATURES, calendar_days, configured_delivery_model, prepare_features, score_dispatch
from .imports import ALIASES, FALSE, NULLS, TRUE, normalized
from .intelligence import analyze, classify_batch, configured_model
from .operations import csv_text
from . import squad_b_dispatch

PATH = "/api/test-data"
MAX_BYTES = 5_000_000
MAX_ROWS = 15_000
MAX_FIELDS = 64
MAX_CELL = 4096
MAX_LINE = MAX_FIELDS * (2 * MAX_CELL + 4)
BATCH_SIZE = 256
TIME_LIMIT = 30
RATE_WINDOW = 60
PER_CLIENT = 6
GLOBAL_RATE = 20
HISTORICAL_FIELDS = ("order_date", "dispatch_date", "promised_date", "delivered_date", "was_late",
                     "outcome_known", "carrier", "region")
SCHEMAS = {
    "feedback": (("feedback_id", "text"), ("date", "rating", "type")),
    "dispatch": (("order_id", *RAW_FEATURES), ()),
    "order_analytics": (("order_id",), HISTORICAL_FIELDS),
}
SLOTS = 1
HEADERS = {"Cache-Control": "no-store"}
router = APIRouter()
workers = ThreadPoolExecutor(max_workers=SLOTS, thread_name_prefix="csv-test")
slots = BoundedSemaphore(SLOTS)
rate_lock = Lock()
requests = deque()


def admit(client):
    now = monotonic()
    with rate_lock:
        while requests and requests[0][0] <= now - RATE_WINDOW:
            requests.popleft()
        if len(requests) >= GLOBAL_RATE or sum(ip == client for _, ip in requests) >= PER_CLIENT:
            raise HTTPException(429, "Too many CSV tests. Try again in one minute.",
                                headers={**HEADERS, "Retry-After": str(RATE_WINDOW)})
        requests.append((now, client))


def check_time(deadline):
    if monotonic() >= deadline:
        raise TimeoutError()


def csv_lines(raw):
    with io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8-sig", newline="") as text:
        while line := text.readline(MAX_LINE + 1):
            if len(line) > MAX_LINE:
                raise HTTPException(422, "A CSV line is too long. Check the column count and cell lengths.")
            if "\0" in line:
                raise HTTPException(422, "The upload contains binary data. Choose a plain UTF-8 CSV.")
            yield line


def read_header(reader):
    try:
        headers = [normalized(value.strip()) for value in next(reader, [])]
    except UnicodeDecodeError as exc:
        raise HTTPException(422, "Use a UTF-8 CSV. Re-save the file as CSV UTF-8 and try again.") from exc
    except csv.Error as exc:
        raise HTTPException(422, "Invalid CSV formatting. Check the header quotes and separators.") from exc
    if not headers or not all(headers) or len(headers) > MAX_FIELDS or len(headers) != len(set(headers)):
        raise HTTPException(422, f"Supply a comma-separated header with unique names and at most {MAX_FIELDS} columns.")
    return headers


def dispatch_schema():
    if os.getenv("NOVACART_SQUAD_B_CSV_MODEL") == "1":
        return ("order_id", *squad_b_dispatch.FEATURES), ("dispatch_date",)
    return SCHEMAS["dispatch"]


def detect_test_kind(headers):
    columns = set(headers)

    def has(field):
        return bool(columns.intersection((normalized(field), *ALIASES.get(field, ()))))

    if has("feedback_id") and has("text"):
        return "feedback"
    if has("order_id"):
        outcomes = (has("outcome_known") and has("was_late")) or (has("promised_date") and has("delivered_date"))
        dispatch = all(normalized(field) in columns for field in dispatch_schema()[0])
        if dispatch and not (outcomes and has("delivered_date")):
            return "dispatch"
        if outcomes:
            return "order_analytics"
    raise HTTPException(422, "Couldn't identify a supported dataset from the headers. "
                        "Feedback needs a feedback ID and message. Orders need an order ID and dispatch features "
                        "or historical outcomes. For custom column mappings, use Data Hub in the editable workspace.")


def parse_csv(reader, headers, kind, deadline):
    required, optional = dispatch_schema() if kind == "dispatch" else SCHEMAS[kind]
    count = 0
    try:
        indices = {}
        for field in (*required, *optional):
            if field == "region" and kind == "order_analytics" and "shippingregion" in headers:
                indices[field] = headers.index("shippingregion")
                continue
            aliases = ALIASES.get(field, ()) if kind != "dispatch" or field == "order_id" else ()
            matches = [index for index, header in enumerate(headers) if header in {normalized(field), *aliases}]
            if len(matches) > 1:
                raise HTTPException(422, f"Supply only one column for {field}.")
            if matches:
                indices[field] = matches[0]
        if missing := [field for field in required if field not in indices]:
            raise HTTPException(422, "Missing required columns: " + ", ".join(missing) + ". Use a comma-separated CSV.")
        if kind == "order_analytics" and not (
            {"outcome_known", "was_late"} <= indices.keys() or {"promised_date", "delivered_date"} <= indices.keys()
        ):
            raise HTTPException(422, "Historical order analysis needs outcome_known and was_late, or promised_date and delivered_date.")
        for row in reader:
            check_time(deadline)
            if not row:
                continue
            count += 1
            if count > MAX_ROWS:
                raise HTTPException(413, f"CSV testing supports at most {MAX_ROWS:,} data records.")
            row_number = count + 1
            if len(row) != len(headers):
                raise HTTPException(422, f"CSV record {row_number} has the wrong number of columns.")
            if any(len(cell) > MAX_CELL for cell in row):
                raise HTTPException(422, f"CSV record {row_number} has a cell longer than {MAX_CELL} characters.")
            record = {field: row[index].strip() for field, index in indices.items()}
            record = {field: value for field, value in record.items() if value.casefold() not in NULLS}
            missing = [field for field in required if field not in record]
            if missing:
                yield row_number, None, f"Record {row_number}: missing required values in " + ", ".join(missing) + "."
            else:
                yield row_number, record, None
    except UnicodeDecodeError as exc:
        raise HTTPException(422, "Use a UTF-8 CSV. Re-save the file as CSV UTF-8 and try again.") from exc
    except csv.Error as exc:
        raise HTTPException(422, "Invalid CSV formatting. Check the quotes, separators and cell lengths.") from exc
    if not count:
        raise HTTPException(422, "The CSV contains headers but no data records.")


def invalid_fields(records, kind):
    dates = ("date",) if kind == "feedback" else ("order_date", "dispatch_date", "promised_date", "delivered_date")
    invalid = {}
    for field in dates:
        values = pd.Series({number: row[field] for number, row in records.items() if field in row}, dtype="string")
        if values.empty:
            continue
        # Keep the supplied calendar day and use full timestamps when both are comparable.
        parsed = pd.to_datetime(values, format="mixed", errors="coerce", utc=True)
        days = calendar_days(values)
        valid = parsed.notna() & days.notna()
        for number in values.index[~valid]:
            invalid.setdefault(number, []).append(field)
        if kind == "order_analytics":
            for number, day in days[valid].dt.strftime("%Y-%m-%d").items():
                records[number][field] = day
            if field in {"promised_date", "delivered_date"}:
                stamp_field = field.replace("_date", "_timestamp")
                for number, stamp in parsed[valid].items():
                    value = values[number]
                    if ":" in value:
                        offset = value.endswith("Z") or "+" in value[10:] or "-" in value[10:]
                        records[number][stamp_field] = (stamp if offset else stamp.tz_localize(None)).isoformat()
    for number, row in records.items():
        if kind == "order_analytics":
            for field in ("was_late", "outcome_known"):
                if field in row and row[field].casefold() not in TRUE | FALSE:
                    invalid.setdefault(number, []).append(field + " (0 or 1)")
    return invalid


def feedback_rating(row):
    if "rating" not in row:
        return None, None
    try:
        rating = float(row["rating"])
    except ValueError:
        rating = None
    if rating is not None and isfinite(rating) and 1 <= rating <= 5:
        return rating, None
    return None, "invalid rating (1 to 5) omitted; feedback text was still analyzed."


def analyze_csv(raw, kind, deadline, threshold=DEFAULT_THRESHOLD):
    reader = csv.reader(csv_lines(raw), strict=True)
    headers = read_header(reader)
    kind = detect_test_kind(headers) if kind == "auto" else kind
    rows = parse_csv(reader, headers, kind, deadline)
    results, preview, issues = [], [], []
    count = scored = duplicates = high_risk = finding_count = 0
    observed, seen = [], set()
    id_field = SCHEMAS[kind][0][0]
    groups = Counter()
    model = artifact = None
    squad_b = kind == "dispatch" and bool(dispatch_schema()[1])
    assumed_dispatch = pd.Timestamp(datetime.now(ZoneInfo("America/New_York")).date()) if squad_b else None
    if kind == "feedback":
        fields = ("feedback_id", "type", "rating", "category", "urgency", "source", "urgency_source", "suggested_action", "review")
        model, _ = configured_model(isolated_test=True)
    elif kind == "dispatch":
        fields = ("order_id", "risk_probability", "risk_level", "risk_threshold", "source", "model_version", "suggested_action")
        if not squad_b:
            artifact = configured_delivery_model(isolated_test=True)
    else:
        fields = ("order_id", "carrier", "region", "observed_outcome", "dispatch_date", "promised_date", "delivered_date")

    while batch := list(islice(rows, BATCH_SIZE)):
        count += len(batch)
        records = {number: row for number, row, _ in batch if row is not None}
        check_time(deadline)
        if not records:
            invalid = {}
        elif squad_b:
            squad_scores, problems = squad_b_dispatch.score_batch(records, assumed_dispatch)
            invalid = {number: [problem] for number, problem in problems.items()}
        elif kind == "dispatch":
            frame = pd.DataFrame.from_dict(records, orient="index").reindex(columns=list(RAW_FEATURES))
            prepared = prepare_features(frame)
            invalid = {number: ["dispatch features (check dates, finite numbers, lane load and first-order flag)"]
                       for number in records.keys() - set(prepared.index)}
        else:
            invalid = invalid_fields(records, kind)
        valid = {}
        for number, row, issue in batch:
            if row is not None:
                if number in invalid:
                    issue = f"Record {number}: invalid " + ", ".join(invalid[number]) + "."
                elif row[id_field] in seen:
                    duplicates += 1
                    issue = f"Record {number}: duplicate {id_field}; the first valid row was kept."
                else:
                    seen.add(row[id_field])
                    valid[number] = row
                    if kind == "feedback":
                        row["rating"], warning = feedback_rating(row)
                        if warning:
                            issue = f"Record {number}: {warning}"
            if issue:
                finding_count += 1
                if len(issues) < 20:
                    issues.append(issue)
        records = valid
        if not records:
            continue
        if kind == "feedback":
            classifications = classify_batch(model, [row["text"] for row in records.values()])
            for row, classification in zip(records.values(), classifications):
                check_time(deadline)
                result = analyze({"text": row["text"]}, classification=classification)
                results.append({"feedback_id": row["feedback_id"], "type": row.get("type"), "rating": row["rating"],
                                "category": result["category"], "urgency": result["urgency"],
                                "source": result["source"], "urgency_source": "Rules",
                                "suggested_action": result["suggestion"], "review": "Yes" if result["review"] else "No"})
                if len(preview) < 8:
                    preview.append({"feedback_id": row["feedback_id"], "text": row["text"][:240]})
                groups[result["category"]] += 1
                scored += result["source"] == "Classifier"
            continue

        if kind == "order_analytics":
            for row in records.values():
                outcome = actual_outcome(row)
                observed.append(row)
                results.append({**{field: row.get(field) for field in fields}, "observed_outcome": outcome})
                if len(preview) < 8:
                    preview.append({key: row.get(key, "") for key in ("order_id", "dispatch_date", "carrier", "region")})
                groups[outcome] += 1
            continue

        scores = ({number: squad_scores[number] for number in records}
                  if squad_b else score_dispatch(artifact, prepared.loc[list(records)]) if artifact else {})
        scored += len(scores)
        for number, row in records.items():
            check_time(deadline)
            score = scores.get(number)
            high = score is not None and score >= threshold
            high_risk += high
            results.append({"order_id": row["order_id"], "risk_probability": score,
                            "risk_level": ("High" if high else "Below cutoff") if score is not None else "Not available",
                            "risk_threshold": threshold if score is not None else None,
                            "suggested_action": "Verify carrier scans and dispatch conditions." if high else None,
                            "source": "Dispatch model" if score is not None else "Not available",
                            "model_version": (squad_b_dispatch.VERSION if squad_b else artifact["version"]) if score is not None else None})
            if len(preview) < 8:
                preview.append({key: row.get(key) for key in ("order_id", "dispatch_date", "carrier", "shipping_region")})
            if score is not None:
                bucket = min(int(score * 10), 9)
                groups[f"{bucket * 10}–{(bucket + 1) * 10}%"] += 1
    if kind == "feedback":
        model_status = ("Classifier available. Category source is shown per row; urgency uses rules."
                        if model is not None else "Complaint classifier unavailable. Categories and urgency use rules.")
    elif kind == "dispatch":
        model_status = ("Dispatch model inference on the uploaded features. This is not a held-out evaluation."
                        if scored else "Model not configured. No delivery-risk probabilities were generated." if results
                        else "No valid dispatch records to score.")
        if squad_b and scored:
            model_status = ("Squad B dispatch model. If dispatch date is blank, the model assumes today "
                            "in America/New_York. Uploaded outcomes are ignored.")
    else:
        model_status = "Historical delivery performance from observed outcomes. Unknown outcomes are excluded from the late rate."
    check_time(deadline)
    return {"kind": kind, "received": count, "analyzed": len(results), "scored": scored, "skipped": count - len(results),
            "valid": len(results), "duplicates": duplicates, "rejected": count - len(results) - duplicates,
            "high_risk": high_risk, "threshold": threshold, "observed": delivery_summary(observed) if kind == "order_analytics" else None,
            "model_status": model_status, "issues": issues, "finding_count": finding_count, "preview": preview, "results": results,
            "chart": [{"name": name, "count": value} for name, value in sorted(groups.items())],
            "csv": csv_text(results, fields)}


class CSVAnalysisResponse(JSONResponse):
    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            slots.release()


def build_response(raw, kind, deadline, threshold):
    response = CSVAnalysisResponse(analyze_csv(raw, kind, deadline, threshold), headers=HEADERS)
    check_time(deadline)
    return response


@router.post(PATH)
async def test_data(request: Request, kind: Literal["auto", "feedback", "dispatch", "order_analytics"] = "auto",
                    threshold: float = Query(DEFAULT_THRESHOLD, ge=0, le=1)):
    client = request.client.host if request.client else "unknown"
    admit(client)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "text/csv":
        raise HTTPException(415, "Send the file as a UTF-8 CSV with Content-Type: text/csv.", headers=HEADERS)
    content_length = request.headers.get("content-length", "")
    if content_length.isdecimal() and int(content_length) > MAX_BYTES:
        raise HTTPException(413, "CSV testing supports files up to 5 MB.", headers=HEADERS)
    if not slots.acquire(blocking=False):
        raise HTTPException(429, "CSV testing is busy. Try again shortly.", headers={**HEADERS, "Retry-After": "2"})
    work = None
    handed_off = False
    deadline = monotonic() + TIME_LIMIT
    try:
        async with asyncio.timeout(TIME_LIMIT):
            raw = bytearray()
            async for chunk in request.stream():
                check_time(deadline)
                if len(raw) + len(chunk) > MAX_BYTES:
                    raise HTTPException(413, "CSV testing supports files up to 5 MB.")
                raw.extend(chunk)
            work = workers.submit(build_response, raw, kind, deadline, threshold)
            response = await asyncio.wrap_future(work)
        handed_off = True
        return response
    except TimeoutError as exc:
        raise HTTPException(408, "CSV testing exceeded the processing time limit. Try a smaller file.", headers=HEADERS) from exc
    except ClientDisconnect as exc:
        raise HTTPException(400, "The upload was interrupted.", headers=HEADERS) from exc
    except HTTPException as exc:
        raise HTTPException(exc.status_code, exc.detail, headers={**HEADERS, **(exc.headers or {})}) from exc
    except Exception as exc:
        raise HTTPException(422, "The CSV could not be analyzed. Check the format and try again.", headers=HEADERS) from exc
    finally:
        if not handed_off:
            if work is None:
                slots.release()
            else:
                work.add_done_callback(lambda _: slots.release())
