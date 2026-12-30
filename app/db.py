"""Conexión a MongoDB e índices."""
from __future__ import annotations

from flask import Flask, current_app
from pymongo import ASCENDING, DESCENDING, GEOSPHERE, MongoClient
from pymongo.database import Database
from pymongo.errors import PyMongoError


def init_app(app: Flask) -> None:
    client = MongoClient(
        app.config["MONGO_URI"],
        serverSelectionTimeoutMS=app.config["MONGO_TIMEOUT_MS"],
        tz_aware=True,
        connect=False,
    )
    database = client[app.config["MONGO_DB_NAME"]]
    app.extensions["mongo_client"] = client
    app.extensions["mongo_db"] = database

    if app.config.get("AUTO_CREATE_INDEXES", True):
        try:
            ensure_indexes(database, app.config["GEOCODE_CACHE_DAYS"])
        except PyMongoError as exc:
            # La app arranca igual; las rutas que usan la base responden 503.
            app.logger.warning("MongoDB no disponible al iniciar: %s", exc)


def get_db() -> Database:
    return current_app.extensions["mongo_db"]


def ensure_indexes(database: Database, geocode_cache_days: int = 30) -> None:
    """Crea los índices si no existen. Es idempotente."""
    containers = database.containers
    containers.create_index([("container_id", ASCENDING)], unique=True)
    containers.create_index([("location", GEOSPHERE)])
    containers.create_index([("circuit_id", ASCENDING), ("position", ASCENDING)])

    circuits = database.circuits
    circuits.create_index([("circuit_id", ASCENDING)], unique=True)
    circuits.create_index([("geometry", GEOSPHERE)])

    # Zonas de Hogares Sustentables: son pocas y se piden todas juntas, así que
    # no llevan índice geográfico (que además rechazaría polígonos dudosos).
    database.zones.create_index([("zone_id", ASCENDING)], unique=True)

    history = database.pickup_history
    # Clave natural del levante: hace que la ingesta sea un upsert idempotente.
    history.create_index(
        [("container_id", ASCENDING), ("collected_at", ASCENDING), ("source", ASCENDING)],
        unique=True,
    )
    # Consultas de ventana móvil por contenedor y por circuito / día de semana.
    history.create_index([("container_id", ASCENDING), ("collected_at", DESCENDING)])
    history.create_index(
        [("circuit_id", ASCENDING), ("weekday", ASCENDING), ("collected_at", DESCENDING)]
    )
    history.create_index([("collected_at", ASCENDING)])

    reports = database.user_reports
    reports.create_index(
        [("container_id", ASCENDING), ("report_type", ASCENDING), ("reported_at", DESCENDING)]
    )
    reports.create_index([("ip_hash", ASCENDING), ("reported_at", DESCENDING)])

    cache = database.geocode_cache
    cache.create_index([("query", ASCENDING)], unique=True)
    cache.create_index(
        [("created_at", ASCENDING)], expireAfterSeconds=geocode_cache_days * 86400
    )
