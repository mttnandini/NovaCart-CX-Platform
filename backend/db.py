import os
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import load_dotenv
from sqlalchemy import JSON, String, create_engine, event, inspect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

load_dotenv()
PUBLIC_DEMO = os.getenv("NOVACART_PUBLIC_DEMO", "").strip().lower() in {"1", "true", "yes"}
PUBLIC_CSV_MODELS = os.getenv("NOVACART_CSV_TEST_MODELS", "").strip().lower() in {"1", "true", "yes"}
demo_storage = TemporaryDirectory(prefix="novacart-public-demo-") if PUBLIC_DEMO else None
url = (f"sqlite:///{Path(demo_storage.name, 'demo.sqlite3').as_posix()}" if demo_storage else
       os.getenv("NOVACART_DATABASE_URL", "sqlite:///./novacart.sqlite3"))
engine = create_engine(url)

if engine.dialect.name == "sqlite":
    @event.listens_for(engine, "connect")
    def configure_sqlite(connection, _):
        connection.execute("PRAGMA foreign_keys = ON")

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
    active: Mapped[bool] = mapped_column(default=True, server_default="1")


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
    Base.metadata.create_all(database)
    with database.begin() as connection:
        columns = inspect(connection).get_columns("feedback")
        if "active" not in {column["name"] for column in columns}:
            connection.exec_driver_sql("ALTER TABLE feedback ADD COLUMN active BOOLEAN NOT NULL DEFAULT TRUE")
        for table in ("labels", "urgency_labels"):
            if "text_digest" not in {column["name"] for column in inspect(connection).get_columns(table)}:
                connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN text_digest VARCHAR")
