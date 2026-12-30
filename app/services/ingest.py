"""Ingesta: descarga desde CKAN, normaliza y hace upsert idempotente en MongoDB.

Dos modos:
* "quick": contenedores, circuitos y feed de las últimas 24 h (segundos).
* "full":  además el historial de levantes cuatrimestral (~140 MB por archivo)
            y las zonas del programa Hogares Sustentables.

Correr dos veces la misma ingesta deja la base igual: todo son upserts sobre
claves naturales (container_id, circuit_id, y container_id + collected_at + source).
"""
from __future__ import annotations

import zipfile
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Callable, Mapping, TextIO
from zoneinfo import ZoneInfo

from pymongo import ReplaceOne, UpdateOne
from pymongo.database import Database
from pymongo.errors import BulkWriteError, OperationFailure

from .ckan import (
    CkanClient,
    CkanError,
    find_live_feed,
    find_resource_by_filename,
    history_resources,
    resources_covering,
)
from .geo import convex_hull_geojson, point_geojson
from .parsers import (
    History,
    LiveFeed,
    circuit_name,
    container_id_for,
    parse_circuits,
    parse_container_schedules,
    parse_history,
    parse_live_feed,
    parse_local_timestamp,
    read_zip_csv,
)
from .zones import parse_zones_kml

BATCH_SIZE = 5000
# Al re-sincronizar se vuelven a mirar los levantes de los últimos días por si
# la IM corrigió o completó datos.
REPROCESS_DAYS = 3

Log = Callable[[str], None]


@dataclass
class RawDataset:
    """Archivos crudos, vengan de CKAN o del generador de datos de prueba."""

    kind: str  # "ckan" | "mock"
    schedules_text: str | None = None  # Contenedores_domiciliarios.csv
    circuits_text: str | None = None  # Circuitos_recoleccion.csv
    live_stream: TextIO | None = None  # levantes de las últimas 24 h
    history_streams: list[TextIO] | None = None  # None = sincronización rápida
    zones_kml: bytes | None = None  # mapa de Hogares Sustentables; None = no tocar


def _noop(_: str) -> None:
    pass


def _bulk(collection, operations: list) -> int:
    """Ejecuta en lotes y devuelve cuántos documentos nuevos se insertaron."""
    inserted = 0
    for start in range(0, len(operations), BATCH_SIZE):
        try:
            result = collection.bulk_write(operations[start : start + BATCH_SIZE], ordered=False)
            inserted += result.upserted_count
        except BulkWriteError as exc:
            # Con upserts concurrentes puede aparecer un duplicado: no es un error real.
            real = [e for e in exc.details.get("writeErrors", []) if e.get("code") != 11000]
            if real:
                raise
            inserted += exc.details.get("nUpserted", 0)
    return inserted


def _reset_data(database: Database) -> None:
    for name in ("containers", "circuits", "pickup_history", "user_reports", "zones"):
        database[name].delete_many({})


# --- Upserts ----------------------------------------------------------------


def upsert_circuits(
    database: Database, circuits: list[dict], schedules: dict[str, dict], now: datetime
) -> dict:
    saved, hull_fallback, failed = 0, [], []
    for circuit in circuits:
        info = schedules.get(circuit["circuit_id"], {})
        fields = {
            "name": circuit["name"],
            "municipio": circuit["municipio"],
            "geometry": circuit["geometry"],
            "updated_at": now,
        }
        if info.get("schedule"):
            fields["frequency"] = info["schedule"]
        if info.get("official_count") is not None:
            fields["official_container_count"] = info["official_count"]
        update = {
            "$set": fields,
            "$setOnInsert": {
                key: value
                for key, value in {"frequency": None, "container_count": 0}.items()
                if key not in fields
            },
        }
        try:
            database.circuits.update_one({"circuit_id": circuit["circuit_id"]}, update, upsert=True)
            saved += 1
        except OperationFailure:
            # El índice 2dsphere rechaza anillos que se tocan a sí mismos.
            hull = convex_hull_geojson(circuit["geometry"])
            if hull is None:
                failed.append(circuit["circuit_id"])
                continue
            fields["geometry"] = hull
            try:
                database.circuits.update_one({"circuit_id": circuit["circuit_id"]}, update, upsert=True)
                saved += 1
                hull_fallback.append(circuit["circuit_id"])
            except OperationFailure:
                failed.append(circuit["circuit_id"])
    return {"saved": saved, "convex_hull_fallback": hull_fallback, "failed": failed}


def upsert_containers(
    database: Database,
    kind: str,
    live: LiveFeed | None,
    history: History | None,
    schedules: dict[str, dict],
    now: datetime,
    tz: tzinfo,
) -> dict:
    keys: set[tuple[str, str]] = set()
    if live is not None:
        keys |= live.containers.keys()
    if history is not None:
        keys |= history.current.keys()
    live_time = parse_local_timestamp(live.data_time, tz) if live and live.data_time else None

    defaults = {
        "frequency": None,
        "inactive": None,
        "last_pickup_at": None,
        "in_live_feed": False,
        "days_without_pickup": None,
        "status_at": None,
        "stale": False,
        "created_at": now,
    }
    operations, skipped = [], 0
    for circuit, position in keys:
        live_item = live.containers.get((circuit, position)) if live is not None else None
        hist_item = history.current.get((circuit, position)) if history is not None else None
        # Las coordenadas del feed en vivo son las más actuales.
        coords = (live_item or {}).get("coords") or (hist_item or {}).get("coords")
        if coords is None:
            skipped += 1
            continue
        fields: dict = {
            "circuit_id": circuit,
            "position": int(position) if position.isdigit() else position,
            "location": point_geojson(*coords),
            "source": kind,
            "updated_at": now,
        }
        schedule = schedules.get(circuit, {}).get("schedule")
        if schedule:
            fields["frequency"] = schedule
        if live is not None:
            fields["in_live_feed"] = live_item is not None
            fields["days_without_pickup"] = live_item["days"] if live_item else None
            if live_item is not None:
                fields["status_at"] = live_time
        if hist_item is not None:
            fields["inactive"] = hist_item["inactive"]
            fields["last_pickup_at"] = parse_local_timestamp(hist_item["last_pickup"] or "", tz)
        operations.append(
            UpdateOne(
                {"container_id": container_id_for(circuit, position)},
                {
                    "$set": fields,
                    "$setOnInsert": {k: v for k, v in defaults.items() if k not in fields},
                },
                upsert=True,
            )
        )
    inserted = _bulk(database.containers, operations)

    if live is not None:
        # Los que no aparecieron en esta sincronización ya no están en el feed.
        database.containers.update_many(
            {"updated_at": {"$lt": now}},
            {"$set": {"in_live_feed": False, "days_without_pickup": None}},
        )
    return {"processed": len(operations), "new": inserted, "skipped_without_coordinates": skipped}


def upsert_pickups(
    database: Database, events: set[tuple[str, str, str]], now: datetime, tz: tzinfo
) -> dict:
    operations = []
    newest: datetime | None = None
    for circuit, position, local_text in events:
        collected_at = parse_local_timestamp(local_text, tz)
        if collected_at is None or collected_at > now + timedelta(hours=1):
            continue
        local = collected_at.astimezone(tz)
        container_id = container_id_for(circuit, position)
        if newest is None or collected_at > newest:
            newest = collected_at
        operations.append(
            UpdateOne(
                {"container_id": container_id, "collected_at": collected_at, "source": "ckan"},
                {
                    "$setOnInsert": {
                        "circuit_id": circuit,
                        "weekday": local.weekday(),  # 0 = lunes, hora de Montevideo
                        "local_minute": local.hour * 60 + local.minute,
                        "ingested_at": now,
                    }
                },
                upsert=True,
            )
        )
    inserted = _bulk(database.pickup_history, operations)
    return {"processed": len(operations), "new": inserted, "newest": newest}


def upsert_zones(database: Database, zones: list[dict], kind: str, now: datetime) -> dict:
    """Reemplaza las zonas de Hogares Sustentables por las del mapa vigente.

    El mapa es la única fuente: lo que ya no figura en él se borra. Quien llama
    garantiza que `zones` no viene vacío, así una descarga fallida no vacía nada.
    """
    operations = [
        ReplaceOne(
            {"zone_id": zone["zone_id"]},
            {**zone, "source": kind, "updated_at": now},
            upsert=True,
        )
        for zone in zones
    ]
    inserted = _bulk(database.zones, operations)
    removed = database.zones.delete_many({"updated_at": {"$lt": now}}).deleted_count
    return {"saved": len(operations), "new": inserted, "removed": removed}


def refresh_stale(database: Database, now: datetime, stale_after_days: int) -> int:
    """Marca como "sin datos recientes" lo que no está en el feed ni tuvo levantes."""
    cutoff = now - timedelta(days=stale_after_days)
    not_live = {"in_live_feed": {"$ne": True}}
    database.containers.update_many({"in_live_feed": True}, {"$set": {"stale": False}})
    database.containers.update_many(
        {**not_live, "last_pickup_at": {"$gte": cutoff}}, {"$set": {"stale": False}}
    )
    result = database.containers.update_many(
        {**not_live, "$or": [{"last_pickup_at": None}, {"last_pickup_at": {"$lt": cutoff}}]},
        {"$set": {"stale": True}},
    )
    return result.matched_count


def refresh_circuit_counts(database: Database, schedules: dict[str, dict], now: datetime) -> None:
    """Actualiza la cantidad de contenedores por circuito.

    Algunos circuitos del dataset de levantes no tienen polígono publicado: se
    guardan igual, sin geometría, para poder filtrarlos en el mapa.
    """
    counts = {
        row["_id"]: row["count"]
        for row in database.containers.aggregate(
            [
                {"$match": {"stale": {"$ne": True}}},
                {"$group": {"_id": "$circuit_id", "count": {"$sum": 1}}},
            ]
        )
    }
    database.circuits.update_many({}, {"$set": {"container_count": 0}})
    operations = [
        UpdateOne(
            {"circuit_id": circuit},
            {
                "$set": {"container_count": count},
                "$setOnInsert": {
                    "name": circuit_name(circuit),
                    "municipio": circuit.split("_")[0],
                    "frequency": schedules.get(circuit, {}).get("schedule"),
                    "updated_at": now,
                },
            },
            upsert=True,
        )
        for circuit, count in counts.items()
    ]
    if operations:
        database.circuits.bulk_write(operations, ordered=False)


# --- Orquestación -----------------------------------------------------------


def apply_dataset(
    database: Database,
    config: Mapping,
    raw: RawDataset,
    now: datetime | None = None,
    log: Log = _noop,
) -> dict:
    """Normaliza un juego de archivos crudos y lo vuelca a MongoDB."""
    now = now or datetime.now(timezone.utc)
    tz = ZoneInfo(config["LOCAL_TIMEZONE"])
    full = raw.history_streams is not None
    summary: dict = {"kind": raw.kind, "mode": "full" if full else "quick"}

    state = database.sync_state.find_one({"_id": "dataset"}) or {}
    if state.get("kind") not in (None, raw.kind):
        # No se mezclan datos de prueba con datos reales.
        log(f"La base tenía datos '{state['kind']}': se vacían antes de cargar '{raw.kind}'.")
        _reset_data(database)
        summary["replaced_previous_kind"] = state["kind"]
        state = {}

    schedules = parse_container_schedules(raw.schedules_text) if raw.schedules_text else {}

    if raw.circuits_text:
        circuits, unusable = parse_circuits(raw.circuits_text, config["CIRCUIT_SIMPLIFY_METERS"])
        summary["circuits"] = upsert_circuits(database, circuits, schedules, now)
        summary["circuits"]["unusable_geometry"] = unusable
        log(f"Circuitos guardados: {summary['circuits']['saved']}")

    live = parse_live_feed(raw.live_stream) if raw.live_stream is not None else None
    if live is not None:
        log(f"Feed de 24 h: {len(live.containers)} contenedores (datos de {live.data_time})")

    retention_cutoff = now - timedelta(days=config["HISTORY_RETENTION_DAYS"])
    history: History | None = None
    if full:
        since = retention_cutoff
        previous_newest = state.get("history_max_collected_at")
        if previous_newest:
            since = max(since, previous_newest - timedelta(days=REPROCESS_DAYS))
        since_local = since.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S")
        log(f"Leyendo historial de levantes desde {since_local}...")
        history = parse_history(raw.history_streams or [], since_local)
        log(f"Historial: {history.rows} filas, {len(history.events)} levantes a procesar")

    summary["containers"] = upsert_containers(
        database, raw.kind, live, history, schedules, now, tz
    )
    log(f"Contenedores procesados: {summary['containers']['processed']}")

    new_state: dict = {"kind": raw.kind, "last_sync_at": now, "last_sync_mode": summary["mode"]}
    if live is not None and live.data_time:
        new_state["live_feed_at"] = parse_local_timestamp(live.data_time, tz)
    if history is not None:
        pickups = upsert_pickups(database, history.events, now, tz)
        newest = pickups.pop("newest")
        pruned = database.pickup_history.delete_many({"collected_at": {"$lt": retention_cutoff}})
        pickups["pruned_older_than_retention"] = pruned.deleted_count
        summary["pickups"] = pickups
        log(f"Levantes nuevos: {pickups['new']} de {pickups['processed']}")
        new_state["last_full_sync_at"] = now
        if history.snapshot_time:
            new_state["history_snapshot_at"] = parse_local_timestamp(history.snapshot_time, tz)
        candidates = [d for d in (newest, state.get("history_max_collected_at")) if d]
        if candidates:
            new_state["history_max_collected_at"] = max(candidates)

    if raw.zones_kml is not None:
        try:
            zones, skipped = parse_zones_kml(raw.zones_kml, config["CIRCUIT_SIMPLIFY_METERS"])
        except ValueError as exc:
            # Fuente mantenida a mano: si viene rota se conservan las zonas previas.
            summary.setdefault("warnings", []).append(f"Zonas de Hogares Sustentables: {exc}")
            log(f"AVISO: {summary['warnings'][-1]}")
        else:
            summary["zones"] = upsert_zones(database, zones, raw.kind, now)
            summary["zones"]["skipped"] = skipped
            new_state["zones_synced_at"] = now
            log(f"Zonas de Hogares Sustentables guardadas: {summary['zones']['saved']}")

    summary["containers"]["stale"] = refresh_stale(database, now, config["STALE_AFTER_DAYS"])
    refresh_circuit_counts(database, schedules, now)
    database.sync_state.update_one({"_id": "dataset"}, {"$set": new_state}, upsert=True)
    return summary


def sync_from_ckan(
    database: Database, config: Mapping, mode: str = "full", log: Log = _noop
) -> dict:
    """Descarga los recursos vigentes del CKAN de la IM y los ingiere."""
    if mode not in ("full", "quick"):
        raise ValueError("mode debe ser 'full' o 'quick'")
    tz = ZoneInfo(config["LOCAL_TIMEZONE"])
    now = datetime.now(timezone.utc)
    client = CkanClient(
        api_url=config["CKAN_API_URL"],
        cache_dir=config["DATA_CACHE_DIR"],
        user_agent=config["HTTP_USER_AGENT"],
        timeout=config["HTTP_TIMEOUT"],
        allowed_host_suffix=config["CKAN_ALLOWED_HOST_SUFFIX"],
        attempts=config["HTTP_RETRIES"],
        retry_wait_seconds=config["HTTP_RETRY_WAIT_SECONDS"],
    )
    warnings: list[str] = []

    # Contenedores y circuitos son un complemento (turno y polígonos): si
    # fallan, igual se actualizan los levantes.
    schedules_text = circuits_text = None
    try:
        package = client.package_show(config["CKAN_DATASET_CONTAINERS"])
        log("Descargando contenedores y circuitos...")
        for filename in ("Contenedores_domiciliarios.zip", "Circuitos_recoleccion.zip"):
            resource = find_resource_by_filename(package, filename)
            text = read_zip_csv(client.download(resource["url"], filename))
            if filename.startswith("Contenedores"):
                schedules_text = text
            else:
                circuits_text = text
    except (CkanError, ValueError, zipfile.BadZipFile) as exc:
        warnings.append(f"Contenedores/circuitos: {exc}")
        log(f"AVISO: {warnings[-1]}")

    # Las zonas de Hogares Sustentables cambian pocas veces por semana: se bajan
    # en la sincronización completa, o en la rápida si todavía no hay ninguna.
    zones_kml = None
    if config.get("ZONES_KML_URL") and (
        mode == "full" or database.zones.find_one({}, {"_id": 1}) is None
    ):
        log("Descargando zonas de Hogares Sustentables...")
        try:
            zones_kml = client.get_bytes(
                config["ZONES_KML_URL"],
                "No se pudo descargar el mapa de Hogares Sustentables",
                config["ZONES_ALLOWED_HOST_SUFFIXES"],
                config["ZONES_KML_MAX_BYTES"],
            )
        except CkanError as exc:
            warnings.append(f"Zonas de Hogares Sustentables: {exc}")
            log(f"AVISO: {warnings[-1]}")

    package = client.package_show(config["CKAN_DATASET_PICKUPS"])
    log("Descargando levantes de las últimas 24 horas...")
    live_path = client.download(find_live_feed(package)["url"], "levantes_24h.csv")

    history_paths = None
    if mode == "full":
        today = now.astimezone(tz).date()
        since = today - timedelta(days=config["HISTORY_RETENTION_DAYS"])
        resources = resources_covering(history_resources(package), since, today)
        if not resources:
            raise CkanError("No se encontró ningún recurso cuatrimestral de levantes vigente")
        history_paths = []
        for resource in resources:
            log(f"Descargando '{resource.name}' (~140 MB, puede tardar)...")
            history_paths.append(
                client.download(
                    resource.url,
                    f"levantes_{resource.start:%Y%m}.csv",
                    version=resource.last_modified,
                )
            )

    with ExitStack() as stack:

        def opened(path) -> TextIO:
            return stack.enter_context(open(path, encoding="utf-8", errors="replace", newline=""))

        raw = RawDataset(
            kind="ckan",
            schedules_text=schedules_text,
            circuits_text=circuits_text,
            live_stream=opened(live_path),
            history_streams=[opened(p) for p in history_paths] if history_paths is not None else None,
            zones_kml=zones_kml,
        )
        summary = apply_dataset(database, config, raw, now=now, log=log)
    if warnings:
        summary["warnings"] = warnings + summary.get("warnings", [])
    return summary
