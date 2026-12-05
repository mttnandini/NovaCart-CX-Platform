"""Bounded, in-memory CSV inference for the public workspace."""

import asyncio
import csv
import io
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from threading import BoundedSemaphore, Lock
from time import monotonic
from typing import Literal

import pandas as pd
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from .delivery_model import RAW_FEATURES, configured_delivery_model, prepare_features, score_dispatch
from .imports import ALIASES, NULLS, normalized
from .intelligence import analyze, classify_batch, configured_model
from .operations import csv_text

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


def parse_csv(raw, kind, deadline):
    required = ("feedback_id", "text") if kind == "feedback" else ("order_id", *RAW_FEATURES)
    reader = csv.reader(csv_lines(raw), strict=True)
    seen = set()
    count = 0
    try:
        headers = [normalized(value.strip()) for value in next(reader, [])]
        if not headers or not all(headers) or len(headers) > MAX_FIELDS or len(headers) != len(set(headers)):
            raise HTTPException(422, f"Supply a comma-separated header with unique names and at most {MAX_FIELDS} columns.")
        indices = {}
        for field in required:
            aliases = ALIASES.get(field, ()) if kind == "feedback" or field == "order_id" else ()
            matches = [index for index, header in enumerate(headers) if header in {normalized(field), *aliases}]
            if len(matches) > 1:
                raise HTTPException(422, f"Supply only one column for {field}.")
            if matches:
                indices[field] = matches[0]
        if missing := [field for field in required if field not in indices]:
            raise HTTPException(422, "Missing required columns: " + ", ".join(missing) + ". Use a comma-separated CSV.")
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
            missing = [field for field, value in record.items() if value.casefold() in NULLS]
            if missing:
                yield row_number, None, f"Record {row_number}: missing required values in " + ", ".join(missing) + "."
            elif record[required[0]] in seen:
                yield row_number, None, f"Record {row_number}: duplicate {required[0]}; the first complete row was kept."
            else:
                seen.add(record[required[0]])
                yield row_number, record, None
    except UnicodeDecodeError as exc:
        raise HTTPException(422, "Use a UTF-8 CSV. Re-save the file as CSV UTF-8 and try again.") from exc
    except csv.Error as exc:
        raise HTTPException(422, "Invalid CSV formatting. Check the quotes, separators and cell lengths.") from exc
    if not count:
        raise HTTPException(422, "The CSV contains headers but no data records.")


def analyze_csv(raw, kind, deadline):
    rows = parse_csv(raw, kind, deadline)
    results, preview, issues = [], [], []
    count = scored = 0
    groups = Counter()
    model = artifact = None
    if kind == "feedback":
        fields = ("feedback_id", "category", "urgency", "source", "urgency_source", "suggested_action", "review")
        model, _ = configured_model(isolated_test=True)
    else:
        fields = ("order_id", "risk_probability", "source", "model_version")
        artifact = configured_delivery_model(isolated_test=True)

    while batch := list(islice(rows, BATCH_SIZE)):
        count += len(batch)
        records = {}
        for number, row, issue in batch:
            if issue and len(issues) < 20:
                issues.append(issue)
            if row is not None:
                records[number] = row
        if not records:
            continue
        check_time(deadline)
        if kind == "feedback":
            classifications = classify_batch(model, [row["text"] for row in records.values()])
            for row, classification in zip(records.values(), classifications):
                check_time(deadline)
                result = analyze({"text": row["text"]}, classification=classification)
                results.append({"feedback_id": row["feedback_id"], "category": result["category"], "urgency": result["urgency"],
                                "source": result["source"], "urgency_source": "Rules",
                                "suggested_action": result["suggestion"], "review": "Yes" if result["review"] else "No"})
                if len(preview) < 8:
                    preview.append({"feedback_id": row["feedback_id"], "text": row["text"][:240]})
                groups[result["category"]] += 1
                scored += result["source"] == "Classifier"
            continue

        frame = pd.DataFrame.from_dict(records, orient="index").reindex(columns=list(RAW_FEATURES))
        prepared = prepare_features(frame)
        if len(issues) < 20:
            invalid = sorted(records.keys() - set(prepared.index))
            issues.extend(f"Record {number}: invalid dispatch features. Check dates, finite numbers, lane load and the first-order flag."
                          for number in invalid[:20 - len(issues)])
        check_time(deadline)
        scores = score_dispatch(artifact, prepared) if artifact else {}
        scored += len(scores)
        for number in prepared.index:
            check_time(deadline)
            row = records[number]
            score = scores.get(number)
            results.append({"order_id": row["order_id"], "risk_probability": score,
                            "source": "Dispatch model" if score is not None else "Not available",
                            "model_version": artifact["version"] if score is not None else None})
            if len(preview) < 8:
                preview.append({key: row[key] for key in ("order_id", "dispatch_date", "carrier", "shipping_region")})
            if score is not None:
                bucket = min(int(score * 10), 9)
                groups[f"{bucket * 10}–{(bucket + 1) * 10}%"] += 1
    if kind == "feedback":
        model_status = ("Classifier available. Category source is shown per row; urgency uses rules."
                        if model is not None else "Complaint classifier unavailable. Categories and urgency use rules.")
    else:
        model_status = ("Dispatch model inference on the uploaded features. This is not a held-out evaluation."
                        if scored else "Delivery-risk model unavailable. No probabilities were generated." if results
                        else "No valid dispatch records to score.")
    check_time(deadline)
    return {"kind": kind, "received": count, "analyzed": len(results), "scored": scored, "skipped": count - len(results),
            "model_status": model_status, "issues": issues, "preview": preview, "results": results,
            "chart": [{"name": name, "count": value} for name, value in sorted(groups.items())],
            "csv": csv_text(results, fields)}


class CSVAnalysisResponse(JSONResponse):
    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            slots.release()


def build_response(raw, kind, deadline):
    response = CSVAnalysisResponse(analyze_csv(raw, kind, deadline), headers=HEADERS)
    check_time(deadline)
    return response


@router.post(PATH)
async def test_data(request: Request, kind: Literal["feedback", "dispatch"]):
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
            work = workers.submit(build_response, raw, kind, deadline)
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
