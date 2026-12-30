"""Lectura y normalización de los archivos publicados por la IM.

Formatos reales (verificados en diciembre de 2026):

* Contenedores_domiciliarios.csv  -> `;`, Latin-1, UTM 21S, campos rellenos con espacios.
    GID;"COD_CIRCUITO";"TURNO_HORARIO";X;Y;"MOTIVO"
* Circuitos_recoleccion.csv       -> `;`, POLÍGONOS en WKT (UTM 21S), no recorridos.
    GID;"COD_CIRCUITO";"MUNICIPIO";"VERTICES"
* Levantes, últimas 24 h          -> `,`, ya en WGS84, sin hora de levante.
    fecha_datos,cod_recorrido,posicion,dias_sin_levantar,longitud,latitud
* Levantes, cuatrimestral         -> `,`, WGS84. Es una foto diaria (06:00) por contenedor;
    fecha_datos,circuito,cod_recorrido,posicion,cod_motivo_inactiva,ult_levante,longitud,latitud
  los levantes se deducen de los valores distintos de `ult_levante`.

No hay un identificador común entre el dataset de contenedores (GID) y el de
levantes (cod_recorrido + posicion). Por eso los contenedores se toman del
dataset de levantes y del otro solo se usa el turno, que es único por circuito.
"""
from __future__ import annotations

import csv
import io
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Iterable, TextIO

from .geo import in_montevideo, polygons_wkt_to_geojson

csv.field_size_limit(16 * 1024 * 1024)  # los WKT de circuitos son campos largos


def decode_bytes(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def read_zip_csv(path: str | Path) -> str:
    """Devuelve el texto del primer CSV dentro de un ZIP."""
    with zipfile.ZipFile(path) as archive:
        names = [n for n in archive.namelist() if n.lower().endswith(".csv")]
        if not names:
            raise ValueError(f"{Path(path).name} no contiene ningún CSV")
        return decode_bytes(archive.read(names[0]))


def container_id_for(circuit_id: str, position: str | int) -> str:
    return f"{circuit_id}-{position}"


def circuit_name(circuit_id: str) -> str:
    """A_DU_RM_CL_105 -> 'A 105'."""
    parts = circuit_id.split("_")
    return f"{parts[0]} {parts[-1]}" if len(parts) >= 2 else circuit_id


def parse_local_timestamp(text: str, tz: tzinfo) -> datetime | None:
    """'2026-12-23 15:49:50' (hora de Montevideo) -> datetime en UTC."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        naive = datetime.fromisoformat(text)
    except ValueError:
        return None
    return naive.replace(tzinfo=tz).astimezone(timezone.utc)


def _dict_rows(text: str, delimiter: str) -> Iterable[dict[str, str]]:
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        header = [h.strip().upper() for h in next(reader)]
    except StopIteration:
        return
    for row in reader:
        if row:
            yield {key: (value or "").strip() for key, value in zip(header, row)}


def _require(columns: Iterable[str], needed: Iterable[str], what: str) -> None:
    missing = sorted(set(needed) - set(columns))
    if missing:
        raise ValueError(f"{what}: faltan columnas {', '.join(missing)}")


# --- Contenedores (solo se usa el turno por circuito) -----------------------


def parse_container_schedules(text: str) -> dict[str, dict]:
    """circuito -> {"schedule": turno declarado, "official_count": contenedores}."""
    schedules: dict[str, Counter] = defaultdict(Counter)
    counts: Counter = Counter()
    checked = False
    for row in _dict_rows(text, ";"):
        if not checked:
            _require(row, ("COD_CIRCUITO", "TURNO_HORARIO"), "Contenedores")
            checked = True
        circuit = row["COD_CIRCUITO"]
        if not circuit:
            continue
        counts[circuit] += 1
        if row["TURNO_HORARIO"]:
            schedules[circuit][" ".join(row["TURNO_HORARIO"].split())] += 1
    return {
        circuit: {
            "schedule": schedules[circuit].most_common(1)[0][0] if schedules[circuit] else None,
            "official_count": counts[circuit],
        }
        for circuit in counts
    }


# --- Circuitos (polígonos) --------------------------------------------------


def parse_circuits(text: str, simplify_m: float = 3.0) -> tuple[list[dict], list[str]]:
    """Devuelve (circuitos con geometría WGS84, códigos cuya geometría no sirvió)."""
    wkts: dict[str, list[str]] = defaultdict(list)
    municipio: dict[str, str] = {}
    checked = False
    for row in _dict_rows(text, ";"):
        if not checked:
            _require(row, ("COD_CIRCUITO", "VERTICES"), "Circuitos")
            checked = True
        circuit = row["COD_CIRCUITO"]
        if not circuit or not row["VERTICES"]:
            continue
        wkts[circuit].append(row["VERTICES"])
        municipio.setdefault(circuit, row.get("MUNICIPIO", ""))

    circuits: list[dict] = []
    failed: list[str] = []
    for circuit, parts in wkts.items():
        geometry = polygons_wkt_to_geojson(parts, simplify_m)
        if geometry is None:
            failed.append(circuit)
            continue
        circuits.append(
            {
                "circuit_id": circuit,
                "name": circuit_name(circuit),
                "municipio": municipio.get(circuit) or None,
                "geometry": geometry,
            }
        )
    return circuits, failed


# --- Levantes ---------------------------------------------------------------


def _coords(lon_text: str, lat_text: str) -> tuple[float, float] | None:
    try:
        lon, lat = float(lon_text), float(lat_text)
    except (TypeError, ValueError):
        return None
    return (lon, lat) if in_montevideo(lon, lat) else None


@dataclass
class LiveFeed:
    # (circuito, posición) -> {"days": int | None, "coords": (lon, lat) | None}
    containers: dict[tuple[str, str], dict] = field(default_factory=dict)
    data_time: str | None = None  # fecha_datos más reciente, hora local
    rows: int = 0


def parse_live_feed(stream: TextIO) -> LiveFeed:
    feed = LiveFeed()
    reader = csv.reader(stream)
    try:
        header = [h.strip().lower() for h in next(reader)]
    except StopIteration:
        return feed
    _require(header, ("fecha_datos", "cod_recorrido", "posicion", "dias_sin_levantar"), "Feed de levantes")
    col = {name: index for index, name in enumerate(header)}
    lon_i, lat_i = col.get("longitud"), col.get("latitud")
    for row in reader:
        if len(row) < len(header):
            continue
        feed.rows += 1
        circuit, position = row[col["cod_recorrido"]].strip(), row[col["posicion"]].strip()
        if not circuit or not position:
            continue
        days_text = row[col["dias_sin_levantar"]].strip()
        try:
            days = int(float(days_text)) if days_text else None
        except ValueError:
            days = None
        when = row[col["fecha_datos"]].strip()
        if when and (feed.data_time is None or when > feed.data_time):
            feed.data_time = when
        feed.containers[(circuit, position)] = {
            "days": days,
            "coords": _coords(row[lon_i], row[lat_i]) if lon_i is not None and lat_i is not None else None,
        }
    return feed


@dataclass
class History:
    # Levantes distintos: (circuito, posición, ult_levante en hora local).
    events: set[tuple[str, str, str]] = field(default_factory=set)
    # Estado de cada contenedor en la foto más reciente.
    current: dict[tuple[str, str], dict] = field(default_factory=dict)
    snapshot_time: str | None = None
    rows: int = 0


def parse_history(streams: Iterable[TextIO], events_since: str | None = None) -> History:
    """Recorre uno o más CSV cuatrimestrales en streaming.

    events_since: 'YYYY-MM-DD HH:MM:SS' en hora local; se ignoran levantes
    anteriores. Como el formato es ISO, alcanza con comparar los textos.
    """
    history = History()
    latest: dict[tuple[str, str], tuple[str, str, str, str, str]] = {}
    for stream in streams:
        reader = csv.reader(stream)
        try:
            header = [h.strip().lower() for h in next(reader)]
        except StopIteration:
            continue
        _require(
            header,
            ("fecha_datos", "cod_recorrido", "posicion", "ult_levante", "longitud", "latitud"),
            "Historial de levantes",
        )
        col = {name: index for index, name in enumerate(header)}
        i_date, i_circuit, i_pos = col["fecha_datos"], col["cod_recorrido"], col["posicion"]
        i_last, i_lon, i_lat = col["ult_levante"], col["longitud"], col["latitud"]
        i_reason = col.get("cod_motivo_inactiva")
        width = len(header)
        for row in reader:
            if len(row) < width:
                continue
            history.rows += 1
            circuit, position = row[i_circuit], row[i_pos]
            if not circuit or not position:
                continue
            key = (circuit, position)
            snapshot, last_pickup = row[i_date], row[i_last]
            if last_pickup and (events_since is None or last_pickup >= events_since):
                history.events.add((circuit, position, last_pickup))
            previous = latest.get(key)
            if previous is None or snapshot >= previous[0]:
                reason = row[i_reason] if i_reason is not None else ""
                latest[key] = (snapshot, reason, last_pickup, row[i_lon], row[i_lat])

    if latest:
        history.snapshot_time = max(item[0] for item in latest.values())
        last_day = history.snapshot_time[:10]
        for key, (snapshot, reason, last_pickup, lon, lat) in latest.items():
            # Posiciones que ya no figuran en la última foto fueron dadas de baja.
            if snapshot[:10] != last_day:
                continue
            history.current[key] = {
                "inactive": reason.strip() not in ("", "0"),
                "last_pickup": last_pickup or None,
                "coords": _coords(lon, lat),
            }
    return history
