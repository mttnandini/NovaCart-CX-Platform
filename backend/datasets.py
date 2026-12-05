from collections import defaultdict

from fastapi import HTTPException

from .db import POSTGRES_LOCK, Dataset, Extract, Feedback, Import, Label, Order, SourceRow, UrgencyLabel, text_digest
from .delivery import delivery_summary
from .imports import ORDER_KINDS, prepare
from .intelligence import analyze
from .order_delivery import sync_orders

ORDER_FIELDS = {"order_id", "customer_id", "customer_name", "order_date", "region", "carrier",
                "dispatch_date", "promised_date", "delivered_date", "promised_timestamp", "delivered_timestamp",
                "order_status", "was_late", "outcome_known", "dispatch_features", "order_timestamp", "dispatch_timestamp",
                "warehouse_id", "is_simulated"}


def inventory(db):
    states = {row.id: row for row in db.query(Dataset)}
    extracts = {row.id: row for row in db.query(Extract.id, Extract.batch_id, Extract.source_date, Extract.mode, Extract.comparison)}
    return [{**{key: getattr(row, key) for key in ("id", "filename", "kind", "count", "warnings", "created")},
             **(dict(batch_id=extract.batch_id, source_date=extract.source_date, mode=extract.mode,
                     comparison=extract.comparison) if (extract := extracts.get(row.id)) else {}),
             "status": states[row.id].status if row.id in states else "Legacy"}
            for row in db.query(Import).outerjoin(Dataset, Import.id == Dataset.id)
            .order_by(Import.created.desc(), Dataset.sequence.desc().nulls_last(), Import.id)]


def dataset_for(db, ident):
    dataset = db.get(Dataset, ident)
    if not dataset or dataset.status != "Active":
        raise HTTPException(409, "This operation requires an active, source-tracked dataset.")
    return dataset


def source_rows(db, ident):
    return db.query(SourceRow).filter_by(dataset_id=ident)


def dataset_detail(db, ident):
    if not db.get(Import, ident):
        raise HTTPException(404, "Dataset not found.")
    dataset = db.get(Dataset, ident)
    records = source_rows(db, ident).order_by(SourceRow.entity, SourceRow.record_id)
    return {"sample": [row.data for row in records.limit(12)] if dataset else [],
            "feedback": records.filter_by(entity="feedback").count(),
            "orders": records.filter_by(entity="order").count(),
            "mapping": dataset.mapping if dataset else {}}


def extract_metrics(snapshot, kind):
    data = list(snapshot.values())
    orders = {}
    for row, _ in data:
        if row.get("order_id") and (kind in ORDER_KINDS or kind == "joined"):
            orders.setdefault(row["order_id"], {}).update(row)
    delivery = delivery_summary(orders.values())
    ratings = [row["rating"] for row, _ in data if "rating" in row]
    return {"records": len(data), "complaints": sum(bool(flag) for _, flag in data) if kind not in ORDER_KINDS else None,
            "unique_orders": len(orders) if kind in ORDER_KINDS or kind == "joined" else None,
            "late_rate": delivery["late_rate"], "known_outcomes": delivery["known"] if orders else None,
            "average_rating": round(sum(ratings) / len(ratings), 2) if ratings else None}


def compare_extract(db, kind, records, selected=None):
    snapshot = {ident: [data, complaint] for ident, data, complaint in records}
    previous = db.get(Dataset, selected) if selected else db.query(Dataset).filter_by(
        kind=kind, status="Active").order_by(Dataset.sequence.desc()).first()
    old = {}
    if previous:
        extract = db.get(Extract, previous.id)
        old = extract.snapshot if extract else {
            row.record_id: [row.data, row.complaint] for row in source_rows(db, previous.id)
            if row.entity == ("order" if previous.kind in ORDER_KINDS else "feedback")
        }
    intersection = snapshot.keys() & old.keys()
    duplicates = {ident for ident in intersection if snapshot[ident] == old[ident]}
    current = extract_metrics(snapshot, kind)
    baseline = extract_metrics(old, previous.kind) if previous else {}
    metrics = [{"key": name, "current": value, "previous": baseline.get(name),
                "delta": round(value - baseline[name], 2) if value is not None and baseline.get(name) is not None else None}
               for name, value in current.items()]
    return snapshot, old, duplicates, {
        "previous_id": previous.id if previous else None,
        "previous_name": db.get(Import, previous.id).filename if previous else None,
        "added": len(snapshot.keys() - old.keys()), "changed": len(intersection - duplicates),
        "duplicates": len(duplicates), "absent": len(old.keys() - snapshot.keys()), "metrics": metrics,
    }


def extract_plan(db, raw, kind, mapping, mode, replace=None):
    previous = dataset_for(db, replace) if replace else None
    key, preview, records = prepare(db, raw, kind, mapping, overlap_feedback=True)
    order_only = preview["kind"] in ORDER_KINDS
    if previous and (previous.kind in ORDER_KINDS) != order_only:
        preview["errors"].append("Replacement must preserve the dataset's order or feedback record type.")
    if preview["errors"]:
        return key, preview, records, {}
    snapshot, _, _, comparison = compare_extract(db, preview["kind"], records, replace)
    orders = {row.id: row.data for row in db.query(Order)}
    active = orders if order_only else {
        row.id: row for row in db.query(Feedback).filter(Feedback.active.is_(True))
    }
    new_ids = sum(ident not in active for ident, _, _ in records)
    if mode == "append":
        records = [row for row in records if row[0] not in active]
    elif mode == "update":
        entity = "order" if order_only else "feedback"
        own_sources = db.query(SourceRow).join(Dataset, SourceRow.dataset_id == Dataset.id).filter(
            Dataset.kind == preview["kind"], Dataset.status == "Active", SourceRow.entity == entity
        ).order_by(Dataset.sequence)
        own_values = defaultdict(dict)
        for row in own_sources:
            own_values[row.record_id].update(row.data)

        def changes(ident, data, complaint):
            current = active.get(ident)
            if current is None or ident not in own_values:
                return True
            if order_only:
                return any(current.get(field) != value or own_values[ident].get(field) != value
                           for field, value in data.items() if field in ORDER_FIELDS)
            if current.complaint != complaint or any(
                current.data.get(field) != value or own_values[ident].get(field) != value for field, value in data.items()
            ):
                return True
            return preview["kind"] == "joined" and data.get("order_id") not in orders

        records = [row for row in records if changes(*row)]
    preview.update(ready=len(records), comparison=comparison, mode=mode,
                   can_record=bool(snapshot), impact={"added": new_ids, "matching_applied": len(records) - new_ids,
                                                     "skipped": len(snapshot) - len(records)})
    return key, preview, records, snapshot


def preserve_legacy(db, entity, identifiers):
    model = Order if entity == "order" else Feedback
    ids = list(identifiers)
    for offset in range(0, len(ids), 500):
        batch = ids[offset:offset + 500]
        managed = {row.record_id for row in db.query(SourceRow.record_id).filter(
            SourceRow.entity == entity, SourceRow.record_id.in_(batch))}
        for current in db.query(model).filter(model.id.in_(batch)):
            if current.id not in managed:
                db.add(SourceRow(dataset_id="legacy", entity=entity, record_id=current.id,
                                 data=current.data, complaint=entity == "feedback" and current.complaint))


def refresh_records(db, affected):
    db.flush()
    active = {row.id: (row.kind, row.sequence) for row in db.query(Dataset).filter_by(status="Active")}
    for entity, identifiers in affected.items():
        by_id = defaultdict(list)
        ids = sorted(identifiers)
        for offset in range(0, len(ids), 500):
            contributions = db.query(SourceRow).filter(
                SourceRow.entity == entity, SourceRow.record_id.in_(ids[offset:offset + 500]))
            for row in contributions:
                if row.dataset_id in active or row.dataset_id == "legacy":
                    by_id[row.record_id].append(row)
        model = Order if entity == "order" else Feedback
        current_by_id = {}
        for offset in range(0, len(ids), 500):
            current_by_id.update((row.id, row) for row in db.query(model).filter(model.id.in_(ids[offset:offset + 500])))
        for ident in ids:
            current = current_by_id.get(ident)
            candidates = by_id[ident]
            if not candidates:
                if entity == "feedback" and current:
                    current.active = False
                elif current:
                    db.delete(current)
                continue
            if entity == "order":
                def precedence(row):
                    if row.dataset_id == "legacy":
                        return 1, 0
                    kind, sequence = active[row.dataset_id]
                    return int(kind in ORDER_KINDS) * 2, sequence
                data = {}
                for candidate in sorted(candidates, key=precedence):
                    for field in ("delivered", "promised", "order", "dispatch"):
                        if field + "_date" in candidate.data:
                            data.pop(field + "_timestamp", None)
                    data.update(candidate.data)
                if current:
                    current.data = data
                else:
                    db.add(Order(id=ident, data=data))
            else:
                candidates.sort(key=lambda row: active.get(row.dataset_id, ("legacy", 0))[1])
                latest = candidates[-1]
                data = {}
                for candidate in candidates:
                    data.update(candidate.data)
                intelligence = analyze(data)
                if not latest.complaint:
                    data["feedback_triage"] = intelligence
                if current:
                    if current.data.get("text", "") != data.get("text", ""):
                        for label_type in (Label, UrgencyLabel):
                            label = db.get(label_type, ident)
                            if label is not None and label.text_digest is None:
                                label.text_digest = text_digest(current.data.get("text", ""))
                    current.active = True
                    current.data = data
                    current.complaint = latest.complaint
                    if latest.complaint:
                        current.intelligence = intelligence
                else:
                    db.add(Feedback(id=ident, data=data, complaint=latest.complaint,
                                    intelligence=intelligence if latest.complaint else {}))


def commit_dataset(db, raw, filename, kind, mapping, replace=None, overlap_feedback=False,
                   mode=None, source_date=None, batch_id=None):
    previous = dataset_for(db, replace) if replace else None
    allowed = set()
    affected = defaultdict(set)
    if previous:
        for row in source_rows(db, replace):
            affected[row.entity].add(row.record_id)
        allowed = affected["feedback"]
    if mode:
        key, preview, records, snapshot = extract_plan(db, raw, kind, mapping, mode, replace)
    else:
        key, preview, records = prepare(db, raw, kind, mapping, allowed_feedback=allowed, overlap_feedback=overlap_feedback)
    if preview["duplicate_import"]:
        raise HTTPException(409, "This file was already imported for this dataset type.")
    if preview["errors"] or (not records and not (mode and snapshot)):
        raise HTTPException(422, "No new valid rows to import. Review the mapping and validation results.")
    resolved = preview["kind"]
    if previous and (previous.kind in ORDER_KINDS) != (resolved in ORDER_KINDS):
        raise HTTPException(422, "Replacement must preserve the dataset’s order or feedback record type.")
    db.add(Import(id=key, filename=filename, kind=resolved, count=len(records), warnings=preview["warnings"]))
    next_sequence = db.query(Dataset.sequence).order_by(Dataset.sequence.desc()).limit(1).scalar() or 0
    db.add(Dataset(id=key, kind=resolved, sequence=next_sequence + 1, status="Active", mapping=preview["mapping"]))
    if mode:
        db.add(Extract(id=key, batch_id=batch_id, source_date=source_date, mode=mode,
                       snapshot=snapshot, comparison=preview["comparison"]))
    if resolved not in ORDER_KINDS:
        preserve_legacy(db, "feedback", [ident for ident, _, _ in records])
    order_rows = {}
    for ident, data, complaint in records:
        order_id = data.get("order_id")
        if (resolved == "joined" or resolved in ORDER_KINDS) and order_id:
            order_rows.setdefault(order_id, {}).update({k: v for k, v in data.items() if k in ORDER_FIELDS})
        if resolved not in ORDER_KINDS:
            affected["feedback"].add(ident)
            db.add(SourceRow(dataset_id=key, entity="feedback", record_id=ident, data=data, complaint=complaint))
    preserve_legacy(db, "order", order_rows)
    for ident, data in order_rows.items():
        affected["order"].add(ident)
        db.add(SourceRow(dataset_id=key, entity="order", record_id=ident, data=data, complaint=False))
    if previous:
        previous.status = "Replaced"
    refresh_records(db, affected)
    if affected["order"]:
        sync_orders(db, affected["order"])
    return len(records)


def lock_sources(db):
    if db.bind.dialect.name == "sqlite":
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    elif db.bind.dialect.name == "postgresql":
        db.connection().exec_driver_sql(f"SELECT pg_advisory_xact_lock({POSTGRES_LOCK})")


def delete_dataset(db, ident):
    lock_sources(db)
    dataset_for(db, ident).status = "Deleted"
    affected = defaultdict(set)
    for row in source_rows(db, ident):
        affected[row.entity].add(row.record_id)
    refresh_records(db, affected)
    if affected["order"]:
        sync_orders(db, affected["order"])
