"""Full-text retrieval index published in the same transaction as data changes."""

from sqlalchemy import text


def json_value(postgres, column, *keys):
    if postgres:
        path = ", ".join(f"'{key}'" for key in keys)
        return f"json_extract_path_text({column}, {path})"
    return f"json_extract({column}, '$.{'.'.join(keys)}')"


def initialize_index(db):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("""
            CREATE TABLE IF NOT EXISTS feedback_search (
                feedback_id TEXT PRIMARY KEY, order_id TEXT, category TEXT, carrier TEXT,
                region TEXT, record_date TEXT, source_id TEXT, content TEXT,
                document TSVECTOR GENERATED ALWAYS AS (
                    to_tsvector('simple', category || ' ' || carrier || ' ' || region || ' ' || content)
                ) STORED
            )
        """))
        db.execute(text("CREATE INDEX IF NOT EXISTS feedback_search_document ON feedback_search USING gin(document)"))
    else:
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
    postgres = db.get_bind().dialect.name == "postgresql"
    order_id = json_value(postgres, "f.data", "order_id")
    content = json_value(postgres, "f.data", "text")
    db.execute(text("DELETE FROM feedback_search"))
    db.execute(text(f"""
        INSERT INTO feedback_search (feedback_id, order_id, category, carrier, region, record_date, source_id, content)
        SELECT f.id, {order_id},
               coalesce({json_value(postgres, "f.intelligence", "category")},
                        {json_value(postgres, "f.data", "feedback_triage", "category")}, ''),
               coalesce({json_value(postgres, "o.data", "carrier")}, {json_value(postgres, "f.data", "carrier")}, ''),
               coalesce({json_value(postgres, "o.data", "region")}, {json_value(postgres, "f.data", "region")}, ''),
               {json_value(postgres, "f.data", "date")},
               (SELECT s.dataset_id FROM dataset_rows s JOIN datasets d ON d.id = s.dataset_id
                WHERE s.entity = 'feedback' AND s.record_id = f.id AND d.status = 'Active'
                ORDER BY d.sequence DESC LIMIT 1),
               substr({content}, 1, 8000)
        FROM feedback f LEFT JOIN orders o ON o.id = {order_id}
        WHERE f.active IS TRUE AND trim(coalesce({content}, '')) != ''
    """))
    db.execute(text("""
        INSERT INTO search_publication (id, version) VALUES (1, :version)
        ON CONFLICT(id) DO UPDATE SET version = excluded.version
    """), {"version": version})


def retrieve(db, tokens, complaints_only, prioritized=False, start=None, end=None, carrier=None, region=None):
    postgres = db.get_bind().dialect.name == "postgresql"
    params = {"complaints": complaints_only, "prioritized": prioritized}
    filters = []
    for column, op, name, value in (("record_date", ">=", "start", start), ("record_date", "<=", "end", end),
                                    ("carrier", "=", "carrier", carrier), ("region", "=", "region", region)):
        if value is not None:
            filters.append(f"AND {column} {op} :{name}")
            params[name] = value
    match = ""
    urgency = json_value(postgres, "f.intelligence", "urgency")
    order = f"CASE {urgency} WHEN 'High' THEN 0 ELSE 1 END, " if prioritized else ""
    if tokens:
        params["terms"] = " OR ".join(f'"{token}"' for token in tokens)
        if postgres:
            query = "websearch_to_tsquery('simple', :terms)"
            match = f"AND document @@ {query}"
            order += f"ts_rank(document, {query}) DESC, "
        else:
            match = "AND feedback_search MATCH :terms"
            order += "bm25(feedback_search), "
    return db.execute(text(f"""
        SELECT feedback_id, order_id, category, carrier, region, record_date, content,
               i.filename AS source, e.batch_id
        FROM feedback_search JOIN feedback f ON f.id = feedback_id
        LEFT JOIN imports i ON i.id = source_id
        LEFT JOIN extracts e ON e.id = source_id
        WHERE (NOT :complaints OR f.complaint IS TRUE)
          AND (NOT :prioritized OR f.status != 'Resolved') {match} {' '.join(filters)}
        ORDER BY {order} record_date DESC NULLS LAST, feedback_id LIMIT 6
    """), params).mappings().all()
