import os
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import load_dotenv
from sqlalchemy import JSON, String, create_engine, event, inspect, true
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

load_dotenv()
PUBLIC_DEMO = os.getenv("NOVACART_PUBLIC_DEMO", "").strip().lower() in {"1", "true", "yes"}
PUBLIC_CSV_MODELS = os.getenv("NOVACART_CSV_TEST_MODELS", "").strip().lower() in {"1", "true", "yes"}
demo_storage = TemporaryDirectory(prefix="novacart-public-demo-") if PUBLIC_DEMO else None
url = (f"sqlite:///{Path(demo_storage.name, 'demo.sqlite3').as_posix()}" if demo_storage else
       os.getenv("NOVACART_DATABASE_URL", "sqlite:///./novacart.sqlite3"))
POSTGRES_LOCK = 638224751


def create_database_engine(database_url):
    target = make_url(database_url)
    if target.drivername in {"postgres", "postgresql"}:
        target = target.set(drivername="postgresql+psycopg")
    if target.get_backend_name() == "postgresql":
        database = create_engine(target, pool_pre_ping=True, pool_size=3, max_overflow=2)

        @event.listens_for(database, "connect")
        def configure_postgres(connection, _):
            # Keep application tables outside Supabase's exposed public schema.
            connection.autocommit = True
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET SESSION search_path TO novacart")
            finally:
                connection.autocommit = False

        return database

    database = create_engine(target)
    if database.dialect.name == "sqlite":
        @event.listens_for(database, "connect")
        def configure_sqlite(connection, _):
            connection.execute("PRAGMA foreign_keys = ON")
    return database


engine = create_database_engine(url)

Session = sessionmaker(engine, expire_on_commit=False)


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def text_digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


class Base(DeclarativeBase):
    pass


class Import(Base):
    __tablename__ = "imports"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    filename: Mapped[str]
    kind: Mapped[str]
    count: Mapped[int]
    warnings: Mapped[dict] = mapped_column(JSON)
    created: Mapped[str] = mapped_column(default=timestamp)


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[str] = mapped_column(primary_key=True)
    data: Mapped[dict] = mapped_column(JSON)


class Feedback(Base):
    __tablename__ = "feedback"
    id: Mapped[str] = mapped_column(primary_key=True)
    data: Mapped[dict] = mapped_column(JSON)
    complaint: Mapped[bool]
    status: Mapped[str] = mapped_column(default="New")
    assignee: Mapped[str] = mapped_column(default="")
    action: Mapped[str] = mapped_column(default="Required")
    intelligence: Mapped[dict] = mapped_column(JSON)
    active: Mapped[bool] = mapped_column(default=True, server_default=true())


class Dataset(Base):
    __tablename__ = "datasets"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str]
    sequence: Mapped[int] = mapped_column(unique=True)
    status: Mapped[str]
    mapping: Mapped[dict] = mapped_column(JSON)


class SourceRow(Base):
    __tablename__ = "dataset_rows"
    dataset_id: Mapped[str] = mapped_column(primary_key=True)
    entity: Mapped[str] = mapped_column(primary_key=True)
    record_id: Mapped[str] = mapped_column(primary_key=True, index=True)
    data: Mapped[dict] = mapped_column(JSON)
    complaint: Mapped[bool]


class Activity(Base):
    __tablename__ = "activities"
    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[str] = mapped_column(index=True)
    kind: Mapped[str]
    data: Mapped[dict] = mapped_column(JSON)
    created: Mapped[str] = mapped_column(default=timestamp)


class Label(Base):
    __tablename__ = "labels"
    ticket_id: Mapped[str] = mapped_column(primary_key=True)
    category: Mapped[str]
    text_digest: Mapped[str | None]


class UrgencyLabel(Base):
    __tablename__ = "urgency_labels"
    ticket_id: Mapped[str] = mapped_column(primary_key=True)
    urgency: Mapped[str]
    text_digest: Mapped[str | None]


class Extract(Base):
    __tablename__ = "extracts"
    id: Mapped[str] = mapped_column(primary_key=True)
    batch_id: Mapped[str] = mapped_column(index=True)
    source_date: Mapped[str | None]
    mode: Mapped[str]
    snapshot: Mapped[dict] = mapped_column(JSON)
    comparison: Mapped[dict] = mapped_column(JSON)


class DeliveryPrediction(Base):
    __tablename__ = "delivery_predictions"
    order_id: Mapped[str] = mapped_column(primary_key=True)
    probability: Mapped[float]
    model_version: Mapped[str]
    predicted_at: Mapped[str]
    features: Mapped[list] = mapped_column(JSON)
    imported_at: Mapped[str] = mapped_column(default=timestamp)


class OrderTracking(Base):
    __tablename__ = "order_tracking"
    order_id: Mapped[str] = mapped_column(primary_key=True)
    first_seen: Mapped[str]
    feature_digest: Mapped[str]
    prediction: Mapped[dict | None] = mapped_column(JSON)
    alert_opened: Mapped[str | None]
    alert_active: Mapped[bool] = mapped_column(default=False)


class DeliverySettings(Base):
    __tablename__ = "delivery_settings"
    id: Mapped[int] = mapped_column(primary_key=True)
    high_threshold: Mapped[float]


class WarehouseCutoff(Base):
    __tablename__ = "warehouse_cutoffs"
    warehouse_id: Mapped[str] = mapped_column(primary_key=True)
    cutoff: Mapped[str]
    timezone: Mapped[str]


def initialize_schema(database):
    with database.begin() as connection:
        if connection.dialect.name == "postgresql":
            connection.exec_driver_sql(f"SELECT pg_advisory_xact_lock({POSTGRES_LOCK})")
            connection.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS novacart")
        elif connection.dialect.name == "sqlite":
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        Base.metadata.create_all(connection)
        columns = inspect(connection).get_columns("feedback")
        if "active" not in {column["name"] for column in columns}:
            connection.exec_driver_sql("ALTER TABLE feedback ADD COLUMN active BOOLEAN NOT NULL DEFAULT TRUE")
        for table in ("labels", "urgency_labels"):
            if "text_digest" not in {column["name"] for column in inspect(connection).get_columns(table)}:
                connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN text_digest VARCHAR")


def begin_read_snapshot(db):
    if db.get_bind().dialect.name == "postgresql":
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    else:
        db.connection().exec_driver_sql("BEGIN")
