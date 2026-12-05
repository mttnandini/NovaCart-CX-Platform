"""Grounded answers from published SQLite records and optional OpenAI synthesis."""

import json
import os
import re
from collections import Counter, deque
from threading import Lock
from time import monotonic

import httpx
from sqlalchemy import select

from .db import Dataset, Feedback, Import, Order
from .delivery import actual_outcome, delivery_summary, filter_orders
from .intelligence import RULES
from .search_index import publication, retrieve

THEMES = {
    **RULES,
    "Tracking updates": r"\b(tracking|carrier scan|shipment update)\b",
    "Support follow-up": r"\b(no response|no reply|follow.?up|contacted twice)\b",
}
ACTIONS = {
    "Late delivery": "Verify tracking and the promised delivery date.",
    "Missing order": "Check shipping scans and delivery evidence.",
    "Damaged item": "Verify damage and review replacement eligibility.",
    "Wrong item": "Confirm the ordered and received items.",
    "Billing or refund": "Check the payment and refund records.",
    "Tracking updates": "Confirm the latest carrier scan before responding.",
    "Support follow-up": "Review the contact history and assign a follow-up.",
}
STOP = set("a an and are about all any be can could did do does for from has have how i in is it me of on or our "
           "please should show summarize tell that the their them these this to us was were what when where which "
           "who why will with would you data dataset feedback complaint complaints customer customers order orders "
           "item items ticket tickets most top many see team support common some records related".split())
calls = deque()
call_lock = Lock()


def enabled():
    return os.getenv("NOVACART_AI_ASSISTANT_ENABLED", "").strip().casefold() in {"1", "true", "yes"}


def assistant_status():
    if not enabled():
        return "OpenAI disabled"
    return "OpenAI configured" if os.getenv("OPENAI_API_KEY") and os.getenv("NOVACART_LLM_MODEL") else "OpenAI not configured"


def terms(question):
    tokens = dict.fromkeys(token for token in re.findall(r"[^\W_]+", question.casefold())
                           if 3 <= len(token) <= 40 and token not in STOP)
    for pattern, related in ((r"\bdamag\w*|\bbroken\b", ("damaged", "broken", "defective", "cracked")),
                             (r"\blat(e|eness)\b|\bdelay\w*", ("late", "delayed", "overdue")),
                             (r"\brefund\w*|\bbill\w*", ("refund", "overcharged", "billing"))):
        if re.search(pattern, question, re.I):
            tokens.update(dict.fromkeys(related))
    return list(tokens)[:12]


def official_summary(evidence, prioritize):
    """The provider only sees fixed topic labels and synthetic references."""
    if assistant_status() != "OpenAI configured":
        return None, assistant_status()
    facts = [{"ref": f"E{index}", "themes": themes} for index, (_, themes) in enumerate(evidence, 1) if themes]
    if not facts:
        return None, "No shareable themes"
    with call_lock:
        now = monotonic()
        while calls and calls[0] <= now - 60:
            calls.popleft()
        if len(calls) >= 10:
            return None, "OpenAI summary rate limit reached"
        calls.append(now)
    try:
        response = httpx.post(
            "https://api.openai.com/v1/responses",
            headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]},
            json={"model": os.environ["NOVACART_LLM_MODEL"], "store": False, "max_output_tokens": 350,
                  "instructions": "Select up to three distinct themes represented in the evidence. "
                                  "Return a JSON object with a themes array. Each element has theme and refs, "
                                  "where refs lists one or more evidence reference strings supporting that theme. "
                                  "Use only the theme labels supplied. Provide no other text or claims.",
                  "text": {"format": {"type": "json_object"}},
                  "input": json.dumps({"task": "prioritize support themes" if prioritize else "summarize feedback themes",
                                       "evidence": facts})},
            timeout=12,
        )
        response.raise_for_status()
        payload = response.json()
        output = next(part["text"] for item in payload["output"] if item["type"] == "message"
                      for part in item["content"] if part["type"] == "output_text")
        selected = json.loads(output)["themes"]
        allowed = {fact["ref"]: set(fact["themes"]) for fact in facts}
        checked = {}
        for row in selected[:3]:
            theme = row["theme"]
            refs = list(dict.fromkeys(ref for ref in row["refs"] if theme in allowed.get(ref, set())))
            if refs:
                checked[theme] = refs
        return (checked, "OpenAI summary") if checked else (None, "OpenAI returned no supported summary")
    except (httpx.HTTPError, ValueError, TypeError, KeyError, StopIteration, AttributeError):
        return None, "OpenAI unavailable. Local evidence is shown."


def describe(db, question, filters):
    q = question.strip().casefold()
    prioritize = bool(re.search(r"prioriti[sz]e|needs? attention|urgent", q)) and "region" not in q
    late = bool(re.search(r"\blate\b|\blateness\b", q)) and not (
        "complaint" in q and not re.search(r"orders|deliveries|carrier|region", q))
    by_carrier = "carrier" in q and (late or "deliver" in q)
    by_region = "region" in q and (late or "deliver" in q or "attention" in q)
    count_requested = bool(re.search(r"how many|\bcount\b|\btotal\b", q))
    feedback_question = bool(re.search(r"feedback|complaint|ticket|damag|refund|broken|tracking|billing", q)) or prioritize
    all_orders = count_requested and "order" in q
    top_complaints = "complaint" in q and bool(re.search(r"\b(top|common|category|categories)\b", q))
    feedback_count = count_requested and ("feedback" in q or "complaint" in q or "ticket" in q)
    unknown_scope = re.search(r"\b(last|this|next)\s+(?:\d+\s+)?(day|week|month|year|quarter)s?\b|\byesterday\b|\btoday\b|\b20\d{2}\b", q)
    result = {"answer": "", "metrics": [], "evidence": [], "themes": [], "period": None,
              "publication": publication(db), "sources": [], "method": "Published data",
              "model_status": assistant_status()}
    if unknown_scope and not (filters.get("start") or filters.get("end")):
        result["answer"] = "Choose date filters for that period before asking."
        return result, [], prioritize
    if re.search(r"\b(delete|insert|update|execute|drop)\s+(table|records|data|sql)\b", q):
        result["answer"] = "Ask a read-only question about published orders or feedback."
        return result, [], prioritize
    if count_requested and not prioritize and (
        re.search(r"\b(predicted|predict|risk|shipped|dispatched|cancelled|canceled)\b", q) or
        (feedback_count and any(re.search(pattern, q, re.I) for pattern in THEMES.values()))
    ):
        result["answer"] = "This assistant cannot calculate that breakdown. Ask for overall counts or look up matching feedback."
        return result, [], prioritize
    orders = {}
    feedback = []
    if late or by_carrier or by_region or all_orders:
        orders = {row.id: row.data for row in db.scalars(select(Order))}
        scoped = list(filter_orders(orders.values(), filters))
    else:
        scoped = []
    if top_complaints or feedback_count or prioritize:
        matching = select(Feedback).where(Feedback.active.is_(True))
        complaints_only = top_complaints or prioritize or "complaint" in q or "ticket" in q
        if complaints_only:
            matching = matching.where(Feedback.complaint.is_(True))
        for row in db.scalars(matching):
            order = orders.get(row.data.get("order_id"))
            if order is None and row.data.get("order_id"):
                # Load linked context only when a carrier or region filter is applied.
                if filters.get("carrier") or filters.get("region"):
                    linked = db.get(Order, row.data["order_id"])
                    order = linked.data if linked else None
            day = row.data.get("date")
            if any(filters.get(key) and (order or {}).get(key, row.data.get(key)) != filters[key]
                   for key in ("carrier", "region")):
                continue
            if filters.get("start") and (not day or day < filters["start"]):
                continue
            if filters.get("end") and (not day or day > filters["end"]):
                continue
            feedback.append(row)
    if late or by_carrier or by_region:
        summary = delivery_summary(scoped)
        result["metrics"] = [{"label": label, "value": summary[key]} for label, key in
                             (("Late orders", "late"), ("Known outcomes", "known"), ("Unknown outcomes", "unknown"))]
        if not summary["known"]:
            result["answer"] = "There are no known delivery outcomes in scope. Import order analytics or a linked extract with delivery outcomes."
        elif by_carrier or by_region:
            dimension = "carrier" if by_carrier else "region"
            ranked = sorted((row for row in summary[dimension] if row["name"] != "Unknown" and row["known"]),
                            key=lambda row: (-row["late"], -row["known"], row["name"]))
            if ranked:
                result["answer"] = "Ranked by observed late-order count. Known outcomes are shown alongside each count."
                result["metrics"].extend({"label": row["name"], "value": f"{row['late']} late / {row['known']} known"}
                                         for row in ranked[:5])
            else:
                result["answer"] = f"Known outcomes exist, but no {dimension} is available for these orders."
        else:
            result["answer"] = f"{summary['late']} orders were delivered late out of {summary['known']} with known outcomes."
        result["evidence"] = [{"order_id": row.get("order_id"), "date": row.get("dispatch_date") or row.get("order_date")}
                              for row in scoped if actual_outcome(row) == "Late"][:6]
    elif top_complaints:
        counts = Counter(row.intelligence.get("category", "Unclassified") for row in feedback)
        result["answer"] = "Top categories among active complaint records." if counts else "No complaint records match this scope."
        result["metrics"] = [{"label": category, "value": count} for category, count in counts.most_common(6)]
    elif prioritize:
        urgent = sum(row.status != "Resolved" and row.intelligence.get("urgency") == "High" for row in feedback)
        result["answer"] = f"{urgent} unresolved high-priority complaints in scope. Review their evidence before acting."
        result["metrics"] = [{"label": "Unresolved high-priority complaints", "value": urgent}]
    elif feedback_count or all_orders:
        label = ("Complaint records" if "complaint" in q or "ticket" in q else "Feedback records") if feedback_count else "Orders"
        count = len(feedback) if feedback_count else len(scoped)
        result["answer"] = f"{count} {label.lower()} in scope."
        result["metrics"] = [{"label": label, "value": count}]

    indexed = []
    if feedback_question:
        search_terms = [] if top_complaints or prioritize or feedback_count else terms(question)
        candidates = retrieve(db, search_terms, prioritize or top_complaints or "complaint" in q,
                              prioritized=prioritize, **filters)
        for number, row in enumerate(candidates, 1):
            topics = [theme for theme, pattern in THEMES.items()
                      if re.search(pattern, row["content"], re.I) or (row["category"] or "").casefold() == theme.casefold()]
            indexed.append((row, topics))
            result["evidence"].append({"ref": f"E{number}", "feedback_id": row["feedback_id"], "order_id": row["order_id"],
                                       "category": row["category"], "carrier": row["carrier"], "region": row["region"],
                                       "date": row["record_date"], "source": row["source"], "batch_id": row["batch_id"],
                                       "topics": topics})
    if not result["answer"]:
        result["answer"] = ("Published feedback matching this question is listed under Evidence." if indexed else
                            "There is insufficient published evidence to answer. Try asking about late orders, complaint categories, or feedback topics.")
    result["sources"] = list(db.scalars(select(Import.filename).join(Dataset, Dataset.id == Import.id)
                                      .where(Dataset.status == "Active").order_by(Dataset.sequence.desc()).limit(20)))
    dates = [day for day in [*(row.get("dispatch_date") or row.get("order_date") for row in scoped),
                            *(row.data.get("date") for row in feedback),
                            *(row["record_date"] for row, _ in indexed)] if day]
    result["period"] = {"start": min(dates), "end": max(dates)} if dates else None
    return result, indexed, prioritize


def answer_question(db, question, filters):
    # SQLite's default SELECT mode does not start a transaction. Pin one consistent read snapshot.
    db.connection().exec_driver_sql("BEGIN")
    result, evidence, prioritize = describe(db, question, filters)
    db.rollback()
    if not evidence:
        return result
    themes, status = official_summary(evidence, prioritize)
    used_openai = themes is not None
    if themes is None:
        themes = {}
        for index, (_, labels) in enumerate(evidence, 1):
            for label in labels:
                themes.setdefault(label, []).append(f"E{index}")
        themes = dict(sorted(themes.items(), key=lambda item: -len(item[1]))[:3])
    result["method"] = "Published data and OpenAI-selected themes" if used_openai else "Published data and local retrieval"
    result["model_status"] = status
    result["themes"] = [{"label": label, "refs": refs, "suggested_action": ACTIONS[label]} for label, refs in themes.items()]
    return result
