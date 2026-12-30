"""Fixtures compartidas.

Los tests de API necesitan un MongoDB accesible (MONGO_URI). Usan una base
temporal propia, cargada con datos mock, que se borra al terminar. Si no hay
MongoDB, esos tests se saltean y el resto corre igual.
"""
from __future__ import annotations

import os
import uuid

import pytest
from pymongo.errors import PyMongoError

from app import create_app
from app.db import ensure_indexes
from app.services.jobs import run_sync


@pytest.fixture(scope="session")
def app():
    database_name = f"recoradar_test_{uuid.uuid4().hex[:8]}"
    application = create_app(
        "testing",
        {
            "MONGO_DB_NAME": database_name,
            "MONGO_TIMEOUT_MS": 1500,
            "AUTO_CREATE_INDEXES": False,
            "SYNC_IN_BACKGROUND": False,
        },
    )
    client = application.extensions["mongo_client"]
    try:
        client.admin.command("ping")
    except PyMongoError:
        if os.environ.get("REQUIRE_MONGO"):
            pytest.fail("REQUIRE_MONGO está definido y MongoDB no responde")
        pytest.skip("MongoDB no está disponible: se saltean los tests de integración")
    database = application.extensions["mongo_db"]
    ensure_indexes(database)
    run_sync(database, application.config, seed_mock=True)
    yield application
    client.drop_database(database_name)
    client.close()


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def database(app):
    return app.extensions["mongo_db"]
