import csv
import io
import re
from collections import Counter

from fastapi import HTTPException, Response

from .db import Activity, Feedback, Order
from .delivery import actual_outcome

STATUSES = ("New", "Pending", "Waiting", "Resolved")
URGENCIES = ("High", "Medium", "Low")
ACTIONS = ("Required", "Approved", "Completed")


def view(ticket, orders):
    order = orders.get(ticket.data.get("order_id"), {})
    data = {**order, **ticket.data}
    for field in ("region", "carrier"):
        if order.get(field):
            data[field] = order[field]
    return {**data, **ticket.intelligence, "delivery_outcome": actual_outcome(order),
            "id": ticket.id, "status": ticket.status,
            "archived": not (ticket.active and ticket.complaint),
            "assignee": ticket.assignee, "action": ticket.action}


def repeat_context(rows):
    complaints = [row for row in rows if not row["archived"]]
    customers = Counter(row["customer_id"] for row in complaints if row.get("customer_id"))
    orders = Counter(row["order_id"] for row in complaints if row.get("order_id"))
    for row in complaints:
        row["customer_complaints"] = customers[row.get("customer_id")]
        row["order_complaints"] = orders[row.get("order_id")]
        row["repeat_complaint"] = max(row["customer_complaints"], row["order_complaints"]) > 1
    return rows


def order_index(db):
    return {row.id: row.data for row in db.query(Order)}


def activity(db, ids):
    return [{"ticket_id": row.ticket_id, "kind": row.kind, "data": row.data, "created": row.created}
            for row in db.query(Activity).filter(Activity.ticket_id.in_(ids)).order_by(Activity.id.desc())]


def ticket_for(db, ident):
    row = db.get(Feedback, ident)
    if row is None or not (row.complaint or row.intelligence):
        raise HTTPException(404, "Complaint ticket not found.")
    return row


def filter_rows(rows, params):
    query = params.get("q", "").strip().casefold()
    search_fields = ("id", "customer_id", "customer_name", "order_id", "text")
    for row in rows:
        if query and not any(query in row.get(field, "").casefold() for field in search_fields):
            continue
        if any(params.get(k) and row.get(k) != params[k] for k in ("category", "urgency", "region", "carrier", "status")):
            continue
        date = row.get("date")
        if params.get("start") and (not date or date < params["start"]):
            continue
        if params.get("end") and (not date or date > params["end"]):
            continue
        yield row


def group(rows, key, values=()):
    counts = Counter(row.get(key) or "Unknown" for row in rows)
    names = list(values) or sorted(counts, key=lambda name: (-counts[name], name))
    if key == "date":
        names = sorted(counts, key=lambda name: (name == "Unknown", name))
    return [{"name": name, "count": counts[name]} for name in names]


def analytics(feedback, complaints):
    ratings = [row["rating"] for row in feedback if "rating" in row]
    return dict(feedback=len(feedback), complaints=len(complaints),
                urgency=group(complaints, "urgency", URGENCIES),
                status=group(complaints, "status", STATUSES),
                date=group(complaints, "date"), region=group(complaints, "region"),
                carrier=group(complaints, "carrier"), category=group(complaints, "category"),
                rated=len(ratings), rating_average=round(sum(ratings) / len(ratings), 2) if ratings else None,
                ratings=group([{"rating": str(rating).removesuffix(".0")} for rating in ratings], "rating"))


def outcome_patterns(feedback, complaints, orders):
    cohorts = {name: {"name": name, "orders": 0, "feedback": 0, "rated": 0, "ratings": 0.0,
                     "tickets": 0, "open_tickets": 0}
               for name in ("Late", "On time", "Unknown")}
    outcomes = {order["order_id"]: actual_outcome(order) for order in orders}
    for outcome in outcomes.values():
        cohorts[outcome]["orders"] += 1
    for row in feedback:
        cohort = cohorts.get(outcomes.get(row.get("order_id")))
        if cohort is not None:
            cohort["feedback"] += 1
            if "rating" in row:
                cohort["rated"] += 1
                cohort["ratings"] += row["rating"]
    for row in complaints:
        cohort = cohorts.get(outcomes.get(row.get("order_id")))
        if cohort is not None:
            cohort["tickets"] += 1
            cohort["open_tickets"] += row["status"] != "Resolved"
    for cohort in cohorts.values():
        total = cohort.pop("ratings")
        cohort["average_rating"] = round(total / cohort["rated"], 2) if cohort["rated"] else None
    return list(cohorts.values())


def ask(question, rows):
    question = question.strip().casefold()
    if not question or re.search(r"\b(why|predict|forecast|will|correlat\w*|revenue|profit|recommend|percentage|percent|average|rate|yesterday|today|week|month|quarter|year|since|between)\b|\b\d{4}\b", question):
        raise HTTPException(422, "Ask for complaint counts by date, region, carrier or status, or for late delivery counts. Set date ranges in the filters.")
    late = bool(re.search(r"\b(late|delay\w*|overdue)\b", question))
    if late:
        rows = [row for row in rows if str(row.get("category", "")).casefold() == "late delivery"
                or re.search(r"\b(late delivery|late shipment|delayed|delivery delay|overdue|not arrived|never arrived)\b", row.get("text", ""), re.I)]
    explicit_status = next((status for status in STATUSES if re.search(r"\b" + status.casefold() + r"\b", question)), None)
    if "unresolved" in question.split():
        rows = [row for row in rows if row["status"] != "Resolved"]
    elif explicit_status:
        rows = [row for row in rows if row["status"] == explicit_status]
    dimension = next((key for key in ("region", "carrier", "status", "date") if re.search(r"\b" + key + r"s?\b", question)), None)
    if dimension is None and re.search(r"\b(trend|over time|daily)\b", question):
        dimension = "date"
    if not dimension and not late and not re.search(r"\b(complaints?|tickets?|volume|unresolved)\b", question):
        raise HTTPException(422, "Supported questions cover complaint volume, late delivery, regions, carriers and status.")
    values = group(rows, dimension) if dimension else [{"name": "Complaints", "count": len(rows)}]
    ticket_count = "ticket matches" if len(rows) == 1 else "tickets match"
    return {"answer": f"{len(rows)} {'late-delivery ' if late else ''}complaint {ticket_count} the selected scope" +
            (f", grouped by {dimension}." if dimension else "."),
            "values": values, "dimension": dimension or "total"}


def csv_text(rows, fields):
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
                         for k, value in row.items() if k in fields})
    return output.getvalue()


def csv_response(name, rows, fields):
    return Response(csv_text(rows, fields), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})
