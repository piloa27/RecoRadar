"""API pública en JSON / GeoJSON."""
from __future__ import annotations

import hashlib
import ipaddress
import math
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import Blueprint, current_app, jsonify, request
from pymongo.errors import DuplicateKeyError

from ..db import get_db
from ..errors import ApiError
from ..services.estimate import EstimateParams, build_estimate
from ..services.geo import bbox_polygon
from ..services.geocode import GeocodeError, geocode
from ..services.parsers import circuit_name

bp = Blueprint("api", __name__, url_prefix="/api")

REPORT_TYPES = ("passed", "full", "empty")
_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
MAX_BBOX_SPAN_DEGREES = 3.0


def _tz() -> ZoneInfo:
    return ZoneInfo(current_app.config["LOCAL_TIMEZONE"])


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(_tz()).isoformat() if value else None


def _flag(name: str) -> bool:
    return request.args.get(name, "").strip().lower() in {"1", "true", "yes", "si", "on"}


def _parse_bbox(raw: str) -> tuple[float, float, float, float]:
    try:
        values = [float(part) for part in raw.split(",")]
    except ValueError:
        values = []
    if len(values) != 4 or not all(math.isfinite(v) for v in values):
        raise ApiError(400, "invalid_bbox", "bbox debe ser minLon,minLat,maxLon,maxLat.")
    min_lon, min_lat, max_lon, max_lat = values
    if not (-180 <= min_lon < max_lon <= 180 and -90 <= min_lat < max_lat <= 90):
        raise ApiError(400, "invalid_bbox", "bbox fuera de rango o con mínimos y máximos invertidos.")
    if max_lon - min_lon > MAX_BBOX_SPAN_DEGREES or max_lat - min_lat > MAX_BBOX_SPAN_DEGREES:
        raise ApiError(400, "bbox_too_large", "bbox demasiado grande: acercá el mapa a Montevideo.")
    return min_lon, min_lat, max_lon, max_lat


def _circuit_arg() -> str | None:
    circuit_id = request.args.get("circuit_id", "").strip()
    if not circuit_id:
        return None
    if not _ID_RE.match(circuit_id):
        raise ApiError(400, "invalid_circuit_id", "circuit_id inválido.")
    return circuit_id


# --- Contenedores -----------------------------------------------------------


@bp.get("/containers")
def containers():
    """GeoJSON de contenedores, filtrable por bbox y por circuito."""
    query: dict = {}
    if request.args.get("bbox"):
        bbox = _parse_bbox(request.args["bbox"])
        query["location"] = {"$geoWithin": {"$geometry": bbox_polygon(*bbox)}}
    circuit_id = _circuit_arg()
    if circuit_id:
        query["circuit_id"] = circuit_id
    if not _flag("include_stale"):
        query["stale"] = {"$ne": True}

    maximum = current_app.config["CONTAINERS_MAX_RESULTS"]
    try:
        limit = max(1, min(int(request.args.get("limit", maximum)), maximum))
    except ValueError:
        raise ApiError(400, "invalid_limit", "limit debe ser un número entero.") from None

    projection = {
        "_id": 0,
        "container_id": 1,
        "circuit_id": 1,
        "location": 1,
        "days_without_pickup": 1,
        "in_live_feed": 1,
        "inactive": 1,
    }
    documents = list(get_db().containers.find(query, projection).limit(limit + 1))
    truncated = len(documents) > limit
    features = [
        {
            "type": "Feature",
            "geometry": doc["location"],
            "properties": {
                "container_id": doc["container_id"],
                "circuit_id": doc["circuit_id"],
                "days_without_pickup": doc.get("days_without_pickup"),
                "in_live_feed": bool(doc.get("in_live_feed")),
                "inactive": bool(doc.get("inactive")),
            },
        }
        for doc in documents[:limit]
    ]
    return jsonify(
        {
            "type": "FeatureCollection",
            "features": features,
            "meta": {"count": len(features), "truncated": truncated},
        }
    )


@bp.get("/containers/<container_id>/estimate")
def container_estimate(container_id: str):
    """Franja estimada de paso del camión para un contenedor."""
    if not _ID_RE.match(container_id):
        raise ApiError(400, "invalid_container_id", "container_id inválido.")
    database = get_db()
    container = database.containers.find_one({"container_id": container_id}, {"_id": 0})
    if container is None:
        raise ApiError(404, "container_not_found", "No existe ese contenedor.")

    config = current_app.config
    params = EstimateParams(
        window_days=config["ESTIMATE_WINDOW_DAYS"],
        min_samples_weekday=config["ESTIMATE_MIN_SAMPLES_WEEKDAY"],
        min_samples_total=config["ESTIMATE_MIN_SAMPLES_TOTAL"],
    )
    now = datetime.now(timezone.utc)
    events = [
        (doc["collected_at"], doc.get("source", "ckan"))
        for doc in database.pickup_history.find(
            {
                "container_id": container_id,
                "collected_at": {"$gte": now - timedelta(days=params.window_days)},
            },
            {"_id": 0, "collected_at": 1, "source": 1},
        )
    ]
    estimate = build_estimate(
        events, now=now, tz=_tz(), schedule_text=container.get("frequency"), params=params
    )

    recent_reports = {kind: 0 for kind in REPORT_TYPES}
    for row in database.user_reports.aggregate(
        [
            {"$match": {"container_id": container_id, "reported_at": {"$gte": now - timedelta(hours=24)}}},
            {"$group": {"_id": "$report_type", "count": {"$sum": 1}}},
        ]
    ):
        if row["_id"] in recent_reports:
            recent_reports[row["_id"]] = row["count"]

    lon, lat = container["location"]["coordinates"]
    return jsonify(
        {
            "container": {
                "container_id": container["container_id"],
                "circuit_id": container["circuit_id"],
                "circuit_name": circuit_name(container["circuit_id"]),
                "position": container.get("position"),
                "frequency": container.get("frequency"),
                "days_without_pickup": container.get("days_without_pickup"),
                "status_at": _iso(container.get("status_at")),
                "in_live_feed": bool(container.get("in_live_feed")),
                "inactive": bool(container.get("inactive")),
                "last_pickup_at": _iso(container.get("last_pickup_at")),
                "lat": lat,
                "lon": lon,
            },
            "estimate": estimate,
            "reports_last_24h": recent_reports,
        }
    )


# --- Circuitos --------------------------------------------------------------


@bp.get("/circuits")
def circuits():
    """Polígonos de los circuitos (ya simplificados en la ingesta)."""
    query: dict = {}
    if request.args.get("bbox"):
        bbox = _parse_bbox(request.args["bbox"])
        query["geometry"] = {"$geoIntersects": {"$geometry": bbox_polygon(*bbox)}}
    features = [
        {
            "type": "Feature",
            "geometry": doc.get("geometry"),  # null si la IM no publicó el polígono
            "properties": {
                "circuit_id": doc["circuit_id"],
                "name": doc.get("name") or circuit_name(doc["circuit_id"]),
                "municipio": doc.get("municipio"),
                "frequency": doc.get("frequency"),
                "container_count": doc.get("container_count", 0),
            },
        }
        for doc in get_db().circuits.find(query, {"_id": 0}).sort("circuit_id", 1)
    ]
    return jsonify({"type": "FeatureCollection", "features": features})


# --- Zonas de Hogares Sustentables ------------------------------------------

_ZONE_FIELDS = (
    "name",
    "kind",
    "delivered_on",
    "households",
    "removed_containers",
    "equipment",
    "mixed_pickup",
    "recyclables_pickup",
    "address",
    "boundaries",
    "recycling_points",
)


@bp.get("/zones")
def zones():
    """Zonas donde los contenedores están dentro del hogar o del predio.

    Los días y horarios son los que declara la IM en el mapa del programa, no
    una estimación.
    """
    database = get_db()
    state = database.sync_state.find_one({"_id": "dataset"}) or {}
    features = [
        {
            "type": "Feature",
            "geometry": doc["geometry"],
            "properties": {
                "zone_id": doc["zone_id"],
                **{field: doc.get(field) for field in _ZONE_FIELDS},
            },
        }
        # Primero las zonas grandes (barrios): así los predios quedan dibujados
        # encima y se pueden tocar.
        for doc in database.zones.find({}, {"_id": 0}).sort([("kind", 1), ("name", 1)])
    ]
    return jsonify(
        {
            "type": "FeatureCollection",
            "features": features,
            "meta": {
                "count": len(features),
                "synced_at": _iso(state.get("zones_synced_at")),
                "source_url": current_app.config["ZONES_PROGRAM_URL"],
            },
        }
    )


# --- Reportes de usuarios ---------------------------------------------------


def client_ip() -> str:
    """IP del visitante: de las cabeceras configuradas o, si no, de la conexión."""
    for header in current_app.config["CLIENT_IP_HEADERS"]:
        # En X-Forwarded-For puede venir una lista: el visitante es el primero.
        candidate = request.headers.get(header, "").split(",")[0].strip()
        if not candidate:
            continue
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            continue
    return request.remote_addr or "unknown"


def _ip_hash() -> str:
    # No se guarda la IP: solo un hash con sal, suficiente para limitar abusos.
    address = client_ip()
    secret = current_app.config["SECRET_KEY"]
    return hashlib.sha256(f"{secret}|{address}".encode()).hexdigest()[:32]


@bp.post("/reports")
def create_report():
    """Registra un reporte: pasó el camión / está lleno / está vacío."""
    config = current_app.config
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_body", "Se esperaba un objeto JSON.")

    container_id = body.get("container_id")
    if not isinstance(container_id, str) or not _ID_RE.match(container_id):
        raise ApiError(400, "invalid_container_id", "container_id inválido.")
    report_type = body.get("report_type")
    if report_type not in REPORT_TYPES:
        raise ApiError(
            400, "invalid_report_type", f"report_type debe ser uno de: {', '.join(REPORT_TYPES)}."
        )
    note = body.get("note")
    if note is not None:
        if not isinstance(note, str):
            raise ApiError(400, "invalid_note", "note debe ser texto.")
        note = " ".join(_CONTROL_RE.sub(" ", note).split())
        if len(note) > config["REPORT_NOTE_MAX_LENGTH"]:
            raise ApiError(
                400,
                "note_too_long",
                f"La nota no puede superar {config['REPORT_NOTE_MAX_LENGTH']} caracteres.",
            )
        note = note or None

    database = get_db()
    container = database.containers.find_one(
        {"container_id": container_id}, {"_id": 0, "circuit_id": 1}
    )
    if container is None:
        raise ApiError(404, "container_not_found", "No existe ese contenedor.")

    now = datetime.now(timezone.utc).replace(microsecond=0)
    ip_hash = _ip_hash()

    # Anti-spam 1: tope de reportes por origen en una ventana corta.
    window = timedelta(minutes=config["REPORT_RATE_LIMIT_WINDOW_MIN"])
    recent = database.user_reports.count_documents(
        {"ip_hash": ip_hash, "reported_at": {"$gte": now - window}}
    )
    if recent >= config["REPORT_RATE_LIMIT_COUNT"]:
        response = jsonify(
            {
                "error": {
                    "code": "rate_limited",
                    "message": "Demasiados reportes seguidos. Probá de nuevo en unos minutos.",
                }
            }
        )
        response.headers["Retry-After"] = str(int(window.total_seconds()))
        return response, 429

    # Anti-spam 2: el mismo reporte sobre el mismo contenedor no se duplica.
    duplicate = database.user_reports.find_one(
        {
            "container_id": container_id,
            "report_type": report_type,
            "reported_at": {"$gte": now - timedelta(minutes=config["REPORT_DEDUPE_WINDOW_MIN"])},
        },
        {"_id": 1},
    )
    if duplicate is not None:
        return jsonify(
            {"status": "duplicate", "message": "Ya había un reporte igual hace instantes. ¡Gracias!"}
        )

    document = {
        "container_id": container_id,
        "circuit_id": container["circuit_id"],
        "reported_at": now,
        "report_type": report_type,
        "ip_hash": ip_hash,
    }
    if note:
        document["note"] = note
    database.user_reports.insert_one(document)

    if report_type == "passed":
        # "Pasó el camión" alimenta la estimación como levante informado por usuarios.
        local = now.astimezone(_tz())
        try:
            database.pickup_history.insert_one(
                {
                    "container_id": container_id,
                    "circuit_id": container["circuit_id"],
                    "collected_at": now,
                    "weekday": local.weekday(),
                    "local_minute": local.hour * 60 + local.minute,
                    "source": "crowdsourced",
                    "ingested_at": now,
                }
            )
        except DuplicateKeyError:
            pass

    return (
        jsonify(
            {
                "status": "created",
                "message": "Reporte registrado. ¡Gracias!",
                "report": {
                    "container_id": container_id,
                    "report_type": report_type,
                    "reported_at": _iso(now),
                },
            }
        ),
        201,
    )


# --- Geocodificación y estado -----------------------------------------------


@bp.get("/geocode")
def geocode_search():
    if not current_app.config["GEOCODING_ENABLED"]:
        raise ApiError(404, "geocoding_disabled", "La búsqueda de direcciones está deshabilitada.")
    query = " ".join(request.args.get("q", "").split())
    if not 3 <= len(query) <= 120:
        raise ApiError(400, "invalid_query", "La búsqueda debe tener entre 3 y 120 caracteres.")
    try:
        results = geocode(get_db(), current_app.config, query)
    except GeocodeError as exc:
        current_app.logger.warning("Nominatim falló: %s", exc)
        raise ApiError(502, "geocoder_unavailable", "El buscador de direcciones no respondió.") from exc
    return jsonify({"query": query, "results": results})


@bp.get("/meta")
def meta():
    """Estado de los datos: qué hay cargado y de cuándo es."""
    database = get_db()
    state = database.sync_state.find_one({"_id": "dataset"}) or {}
    run = database.sync_state.find_one({"_id": "last_run"}) or {}
    return jsonify(
        {
            "dataset": state.get("kind"),
            "last_sync_at": _iso(state.get("last_sync_at")),
            "last_full_sync_at": _iso(state.get("last_full_sync_at")),
            "live_feed_at": _iso(state.get("live_feed_at")),
            "history_snapshot_at": _iso(state.get("history_snapshot_at")),
            "zones_synced_at": _iso(state.get("zones_synced_at")),
            "sync_status": run.get("status"),
            "estimate_window_days": current_app.config["ESTIMATE_WINDOW_DAYS"],
            "counts": {
                "containers": database.containers.count_documents({"stale": {"$ne": True}}),
                "containers_stale": database.containers.count_documents({"stale": True}),
                "circuits": database.circuits.estimated_document_count(),
                "zones": database.zones.estimated_document_count(),
                "pickup_history": database.pickup_history.estimated_document_count(),
                "user_reports": database.user_reports.estimated_document_count(),
            },
        }
    )
