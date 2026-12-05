"""SQLite retrieval index published in the same transaction as data changes."""

from sqlalchemy import text


def initialize_index(db):
    db.execute(text("""
        CREATE VIRTUAL TABLE IF NOT EXISTS feedback_search USING fts5(
            feedback_id UNINDEXED, order_id UNINDEXED, category, carrier, region,
            record_date UNINDEXED, source_id UNINDEXED, content
        )
    """))
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS search_publication (
            id INTEGER PRIMARY KEY CHECK (id = 1), version TEXT NOT NULL
        )
    """))


def publication(db):
    return db.execute(text("SELECT version FROM search_publication WHERE id = 1")).scalar_one_or_none()


def publish_index(db, version):
    db.flush()
    db.execute(text("DELETE FROM feedback_search"))
    db.execute(text("""
        INSERT INTO feedback_search
        SELECT f.id, json_extract(f.data, '$.order_id'),
               coalesce(json_extract(f.intelligence, '$.category'),
                        json_extract(f.data, '$.feedback_triage.category'), ''),
               coalesce(json_extract(o.data, '$.carrier'), json_extract(f.data, '$.carrier'), ''),
               coalesce(json_extract(o.data, '$.region'), json_extract(f.data, '$.region'), ''),
               json_extract(f.data, '$.date'),
               (SELECT s.dataset_id FROM dataset_rows s JOIN datasets d ON d.id = s.dataset_id
                WHERE s.entity = 'feedback' AND s.record_id = f.id AND d.status = 'Active'
                ORDER BY d.sequence DESC LIMIT 1),
               substr(json_extract(f.data, '$.text'), 1, 8000)
        FROM feedback f LEFT JOIN orders o ON o.id = json_extract(f.data, '$.order_id')
        WHERE f.active = 1 AND trim(coalesce(json_extract(f.data, '$.text'), '')) != ''
    """))
    db.execute(text("""
        INSERT INTO search_publication (id, version) VALUES (1, :version)
        ON CONFLICT(id) DO UPDATE SET version = excluded.version
    """), {"version": version})


def retrieve(db, tokens, complaints_only, prioritized=False, start=None, end=None, carrier=None, region=None):
    params = {"start": start, "end": end, "carrier": carrier, "region": region}
    match = ""
    if tokens:
        params["terms"] = " OR ".join(f'"{token}"' for token in tokens)
        match = "AND feedback_search MATCH :terms"
    order = "CASE json_extract(f.intelligence, '$.urgency') WHEN 'High' THEN 0 ELSE 1 END, " if prioritized else ""
    if tokens:
        order += "bm25(feedback_search), "
    return db.execute(text(f"""
        SELECT feedback_id, order_id, category, carrier, region, record_date, content,
               i.filename AS source, e.batch_id
        FROM feedback_search JOIN feedback f ON f.id = feedback_id
        LEFT JOIN imports i ON i.id = source_id
        LEFT JOIN extracts e ON e.id = source_id
        WHERE (:start IS NULL OR record_date >= :start)
          AND (:end IS NULL OR record_date <= :end)
          AND (:carrier IS NULL OR carrier = :carrier)
          AND (:region IS NULL OR region = :region)
          AND (:complaints = 0 OR f.complaint = 1)
          AND (:prioritized = 0 OR f.status != 'Resolved') {match}
        ORDER BY {order} record_date DESC, feedback_id LIMIT 6
    """), {**params, "complaints": int(complaints_only), "prioritized": int(prioritized)}).mappings().all()
