"""Datos de prueba para trabajar sin red (`flask sync --seed-mock`).

Genera los cuatro archivos con el MISMO formato crudo que publica la IM
(incluido UTM 21S y campos rellenos con espacios), de modo que pasan por los
mismos parsers y la misma reproyección que los datos reales. También arma un
KML de zonas de Hogares Sustentables con las rarezas del mapa real.
"""
from __future__ import annotations

import io
import random
from bisect import bisect_right
from datetime import datetime, time, timedelta, timezone, tzinfo
from xml.sax.saxutils import escape

from .geo import utm_to_wgs84, wgs84_to_utm
from .ingest import RawDataset
from .schedule import parse_schedule

MOCK_CENTER = (-56.165, -34.895)  # lon, lat: zona Cordón / Tres Cruces
CELL_WIDTH_M, CELL_HEIGHT_M = 700.0, 600.0
GRID_COLUMNS, GRID_ROWS = 3, 2
CONTAINERS_PER_CIRCUIT = 40
HISTORY_DAYS = 70

SCHEDULES = [
    "LUNES, MIERCOLES Y VIERNES CON FERIADOS LABORABLES: Matutino (06 a 14 hrs.)",
    "MARTES JUEVES Y SABADOS CON FERIADOS LABORABLES: Vespertino (14 a 22 hrs.)",
    "DOMINGOS A VIERNES Y TODOS LOS FERIADOS: Nocturno (22 a 06 hrs.)",
    "LUNES A SABADOS CON FERIADO LABORABLE: Vespertino (14 a 22 hrs.)",
    "DOMINGOS, MARTES Y JUEVES CON FERIADOS LABORABLES: Nocturno (22 a 06 hrs.)",
    "LUNES, MIERCOLES Y VIERNES CON FERIADOS LABORABLES: Nocturno (22 a 06 hrs.)",
]


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _kml_placemark(name: str, data: dict[str, str], box: tuple[float, float, float, float]) -> str:
    """Un rectángulo (en metros UTM) como Placemark, con los campos del mapa real."""
    x0, y0, x1, y1 = box
    ring = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
    coordinates = " ".join("{},{},0".format(*utm_to_wgs84(x, y)) for x, y in ring)
    fields = "".join(
        f'<Data name="{escape(key)}"><value>{escape(value)}</value></Data>'
        for key, value in data.items()
    )
    return (
        f"<Placemark><name>{escape(name)}</name><ExtendedData>{fields}</ExtendedData>"
        "<Polygon><outerBoundaryIs><LinearRing>"
        f"<coordinates>{coordinates}</coordinates>"
        "</LinearRing></outerBoundaryIs></Polygon></Placemark>"
    )


def build_mock_zones_kml(origin_x: float, origin_y: float) -> bytes:
    """Dos zonas al este de la grilla de circuitos: un barrio y una cooperativa."""
    east = origin_x + GRID_COLUMNS * CELL_WIDTH_M + 60
    barrio = _kml_placemark(
        "Barrio de prueba",
        {
            "Fecha de entrega": "09/04/2024",
            "Hogares ": "1.144",
            "Contenedores retirados de la vía pública": "34",
            "Equipamiento entregado": (
                "- Contenedores intradomiciliarios para materiales reciclables.\n"
                "- Contenedores intradomiciliarios para residuos mezclados."
            ),
            "Recolección de materiales reciclables": "Viernes a partir de las 14 h. ",
            "Recolección de residuos mezclados": "Lunes y jueves a partir de las 13.30 h.",
            "Limitantes del área comprendida ": "Todo",
            "Grupos de WhatsApp": "https://chat.whatsapp.com/no-se-guarda",
        },
        (east, origin_y, east + 500, origin_y + 500),
    )
    cooperativa = _kml_placemark(
        "Cooperativa de prueba",
        {
            "Fecha de entrega": "a confirmar",
            "Hogares ": "40 (entre las 2 zonas)",
            "Contenedores retirados de la vía pública": "",
            "Equipamiento entregado": "- Contenedores intraprediales para residuos mezclados.",
            "Recolección de materiales reciclables": "-",
            "Recolección de residuos mezclados": "Martes, jueves y sábados - turno matutino\xa0",
            "Dirección ": "Calle Falsa 123",
        },
        (east + 100, origin_y + 100, east + 180, origin_y + 180),
    )
    municipio = _kml_placemark("Límites del Municipio B", {"municipio": "B"}, (east, origin_y, east + 900, origin_y + 900))
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>Hogares Sustentables</name>'
        f"<Folder><name>Municipios</name>{municipio}</Folder>"
        f"<Folder><name>Hogares intraprediales.</name>{cooperativa}</Folder>"
        f"<Folder><name>Hogares intradomiciliarios</name>{barrio}</Folder>"
        "</Document></kml>"
    ).encode("utf-8")


def build_mock_dataset(now: datetime | None = None, tz: tzinfo = timezone.utc, seed: int = 42) -> RawDataset:
    rng = random.Random(seed)
    now_local = (now or datetime.now(timezone.utc)).astimezone(tz).replace(tzinfo=None)
    today = now_local.date()

    center_x, center_y = wgs84_to_utm(*MOCK_CENTER)
    origin_x = center_x - GRID_COLUMNS * CELL_WIDTH_M / 2
    origin_y = center_y - GRID_ROWS * CELL_HEIGHT_M / 2

    containers_csv = ['GID;"COD_CIRCUITO";"TURNO_HORARIO";X;Y;"MOTIVO"']
    circuits_csv = ['GID;"COD_CIRCUITO";"MUNICIPIO";"VERTICES"']
    history_rows: list[tuple[str, str]] = []
    live_csv = ["fecha_datos,cod_recorrido,posicion,dias_sin_levantar,longitud,latitud"]
    live_time = now_local.strftime("%Y-%m-%d %H:00")

    gid = 1000
    for index in range(GRID_COLUMNS * GRID_ROWS):
        circuit = f"MOCK_DU_RM_CL_{index + 1:02d}"
        short = f"MOCK_{index + 1:02d}"
        schedule = SCHEDULES[index % len(SCHEDULES)]
        declared = parse_schedule(schedule)
        column, row = index % GRID_COLUMNS, index // GRID_COLUMNS
        x0, y0 = origin_x + column * CELL_WIDTH_M, origin_y + row * CELL_HEIGHT_M
        x1, y1 = x0 + CELL_WIDTH_M, y0 + CELL_HEIGHT_M

        # Dos polígonos por circuito, como admite el dataset real.
        middle = (x0 + x1) / 2
        for left, right in ((x0, middle), (middle, x1)):
            ring = [(left, y0), (right, y0), (right, y1), (left, y1), (left, y0)]
            wkt = "POLYGON ((" + ", ".join(f"{x:.4f} {y:.4f}" for x, y in ring) + "))"
            circuits_csv.append(f'{gid};"{circuit:<20}";"B ";"{wkt}"')
            gid += 1

        for position in range(1, CONTAINERS_PER_CIRCUIT + 1):
            grid_col, grid_row = (position - 1) % 8, (position - 1) // 8
            x = x0 + (grid_col + 0.5) * CELL_WIDTH_M / 8 + rng.uniform(-20, 20)
            y = y0 + (grid_row + 0.5) * CELL_HEIGHT_M / 5 + rng.uniform(-20, 20)
            lon, lat = utm_to_wgs84(x, y)
            inactive = position > CONTAINERS_PER_CIRCUIT - 2  # los dos últimos, en mantenimiento
            without_history = position == 1  # sirve para probar el fallback al turno declarado

            reason = "Mantenimiento" if inactive else ""
            containers_csv.append(
                f'{gid};"{circuit:<20}";"{schedule:<120}";{x:.6f};{y:.6f};"{reason:<30}"'
            )
            gid += 1

            # Levantes simulados: cada contenedor tiene su hora típica dentro del
            # turno, con ruido de ~30 minutos, y algunos días no pasa el camión.
            lifts: list[datetime] = []
            if not inactive and not without_history:
                typical = declared["start_hour"] * 60 + 30 + position * 10 + rng.gauss(0, 15)
                for delta in range(HISTORY_DAYS, -1, -1):
                    day = today - timedelta(days=delta)
                    if day.weekday() not in declared["days"] or rng.random() > 0.88:
                        continue
                    lift = datetime.combine(day, time(0)) + timedelta(minutes=typical + rng.gauss(0, 30))
                    if lift < now_local:
                        lifts.append(lift.replace(microsecond=0))
                lifts.sort()

            # Fotos diarias de las 06:00, igual que el CSV cuatrimestral.
            for delta in range(HISTORY_DAYS, -1, -1):
                snapshot = datetime.combine(today - timedelta(days=delta), time(6))
                if snapshot > now_local:
                    continue
                last_index = bisect_right(lifts, snapshot)
                last = _fmt(lifts[last_index - 1]) if last_index else ""
                history_rows.append(
                    (
                        _fmt(snapshot),
                        f"{_fmt(snapshot)},{short},{circuit},{position},{int(inactive)},{last},{lon},{lat}",
                    )
                )

            if not inactive:
                days = (now_local - lifts[-1]).days if lifts else 30
                live_csv.append(f"{live_time},{circuit},{position},{days},{lon},{lat}")

    history_rows.sort(key=lambda item: item[0])
    history_csv = [
        "fecha_datos,circuito,cod_recorrido,posicion,cod_motivo_inactiva,ult_levante,longitud,latitud"
    ] + [line for _, line in history_rows]

    return RawDataset(
        kind="mock",
        schedules_text="\n".join(containers_csv) + "\n",
        circuits_text="\n".join(circuits_csv) + "\n",
        live_stream=io.StringIO("\n".join(live_csv) + "\n"),
        history_streams=[io.StringIO("\n".join(history_csv) + "\n")],
        zones_kml=build_mock_zones_kml(origin_x, origin_y),
    )
