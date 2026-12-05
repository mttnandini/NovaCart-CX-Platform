import os
from uuid import uuid4

import pytest
from sqlalchemy.engine import make_url

from backend.db import create_database_engine


POSTGRES_TEST_URL = os.getenv("NOVACART_TEST_POSTGRES_URL")


@pytest.fixture(params=["sqlite", "postgresql"] if POSTGRES_TEST_URL else ["sqlite"])
def workspace_engine(request, tmp_path):
    if request.param == "sqlite":
        engine = create_database_engine(f"sqlite:///{tmp_path / 'test.sqlite3'}")
        try:
            yield engine
        finally:
            engine.dispose()
        return

    admin_engine = create_database_engine(POSTGRES_TEST_URL)
    database = f"novacart_test_{uuid4().hex}"
    engine = create_database_engine(make_url(POSTGRES_TEST_URL).set(database=database))
    with admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.exec_driver_sql(f"CREATE DATABASE {database}")
        try:
            yield engine
        finally:
            engine.dispose()
            connection.exec_driver_sql(f"DROP DATABASE {database}")
    admin_engine.dispose()
