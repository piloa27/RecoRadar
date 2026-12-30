import io
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest
import requests

from app.services.ckan import (
    CkanClient,
    CkanError,
    find_live_feed,
    history_resources,
    resources_covering,
)
from app.services.mock import build_mock_dataset
from app.services.parsers import (
    parse_circuits,
    parse_container_schedules,
    parse_history,
    parse_live_feed,
    parse_local_timestamp,
)

TZ = ZoneInfo("America/Montevideo")

CONTAINERS_CSV = (
    'GID;"COD_CIRCUITO";"TURNO_HORARIO";X;Y;"MOTIVO"\n'
    '1;"A_DU_RM_CL_109      ";"LUNES, MIERCOLES Y VIERNES CON FERIADOS LABORABLES: Matutino (06 a 14 hrs.)      ";569167.4;6144930.9;"          "\n'
    '2;"A_DU_RM_CL_109      ";"LUNES, MIERCOLES Y VIERNES CON FERIADOS LABORABLES: Matutino (06 a 14 hrs.)      ";569200.0;6144950.0;"Mantenimiento  "\n'
    '3;"G_DU_RM_CL_112      ";"DOMINGOS A VIERNES Y TODOS LOS FERIADOS: Nocturno (22 a 06 hrs.)   ";567674.7;6150326.7;"   "\n'
)

HISTORY_CSV = (
    "fecha_datos,circuito,cod_recorrido,posicion,cod_motivo_inactiva,ult_levante,longitud,latitud\n"
    "2026-12-27 06:00:00,A_103,A_DU_RM_CL_103,1,0,2026-12-26 07:10:00,-56.2402,-34.8733\n"
    "2026-12-27 06:00:00,A_103,A_DU_RM_CL_103,2,0,2026-12-20 07:30:00,-56.2397,-34.8741\n"
    "2026-12-27 06:00:00,A_103,A_DU_RM_CL_103,9,0,2026-12-01 08:00:00,-56.2390,-34.8750\n"
    "2026-12-28 06:00:00,A_103,A_DU_RM_CL_103,1,0,2026-12-26 07:10:00,-56.2402,-34.8733\n"
    "2026-12-28 06:00:00,A_103,A_DU_RM_CL_103,2,1,2026-12-27 07:35:00,,\n"
    "2026-12-29 06:00:00,A_103,A_DU_RM_CL_103,1,0,2026-12-28 07:05:00,-56.2402,-34.8733\n"
    "2026-12-29 06:00:00,A_103,A_DU_RM_CL_103,2,1,2026-12-27 07:35:00,,\n"
)


def test_container_schedules_strip_padding_and_group_by_circuit():
    schedules = parse_container_schedules(CONTAINERS_CSV)
    assert set(schedules) == {"A_DU_RM_CL_109", "G_DU_RM_CL_112"}
    assert schedules["A_DU_RM_CL_109"]["official_count"] == 2
    assert schedules["A_DU_RM_CL_109"]["schedule"].endswith("Matutino (06 a 14 hrs.)")


def test_missing_columns_fail_loudly():
    with pytest.raises(ValueError, match="faltan columnas"):
        parse_container_schedules('GID;"OTRA"\n1;"x"\n')


def test_circuits_are_polygons_in_wgs84():
    text = (
        'GID;"COD_CIRCUITO";"MUNICIPIO";"VERTICES"\n'
        '10;"G_DU_RM_CL_103      ";"G ";"POLYGON ((573000 6144000, 573100 6144000, 573100 6144100, 573000 6144100, 573000 6144000))"\n'
        '11;"G_DU_RM_CL_103      ";"G ";"POLYGON ((574000 6144000, 574100 6144000, 574100 6144100, 574000 6144100, 574000 6144000))"\n'
        '12;"X_DU_RM_CL_999      ";"A ";"no es una geometría"\n'
    )
    circuits, failed = parse_circuits(text)
    assert failed == ["X_DU_RM_CL_999"]
    assert len(circuits) == 1
    circuit = circuits[0]
    assert circuit["circuit_id"] == "G_DU_RM_CL_103"
    assert circuit["name"] == "G 103" and circuit["municipio"] == "G"
    assert circuit["geometry"]["type"] == "MultiPolygon"
    lon, lat = circuit["geometry"]["coordinates"][0][0][0]
    assert -57 < lon < -55 and -36 < lat < -34


def test_live_feed():
    feed = parse_live_feed(
        io.StringIO(
            "fecha_datos,cod_recorrido,posicion,dias_sin_levantar,longitud,latitud\n"
            "2026-12-30 08:00,A_DU_RM_CL_105,2,7,-56.240387,-34.856594\n"
            "2026-12-30 08:00,A_DU_RM_CL_105,3,,0,0\n"
        )
    )
    assert feed.data_time == "2026-12-30 08:00"
    assert feed.containers[("A_DU_RM_CL_105", "2")] == {"days": 7, "coords": (-56.240387, -34.856594)}
    # Sin dato de días y con coordenadas fuera de Montevideo.
    assert feed.containers[("A_DU_RM_CL_105", "3")] == {"days": None, "coords": None}


def test_history_derives_distinct_pickups_from_daily_snapshots():
    history = parse_history([io.StringIO(HISTORY_CSV)])
    assert history.rows == 7
    assert history.snapshot_time == "2026-12-29 06:00:00"
    # La misma hora repetida en varias fotos es un único levante.
    assert history.events == {
        ("A_DU_RM_CL_103", "1", "2026-12-26 07:10:00"),
        ("A_DU_RM_CL_103", "1", "2026-12-28 07:05:00"),
        ("A_DU_RM_CL_103", "2", "2026-12-20 07:30:00"),
        ("A_DU_RM_CL_103", "2", "2026-12-27 07:35:00"),
        ("A_DU_RM_CL_103", "9", "2026-12-01 08:00:00"),
    }
    # La posición 9 no está en la última foto: fue dada de baja.
    assert set(history.current) == {("A_DU_RM_CL_103", "1"), ("A_DU_RM_CL_103", "2")}
    assert history.current[("A_DU_RM_CL_103", "1")]["inactive"] is False
    second = history.current[("A_DU_RM_CL_103", "2")]
    assert second["inactive"] is True and second["coords"] is None


def test_history_since_filter():
    history = parse_history([io.StringIO(HISTORY_CSV)], events_since="2026-12-27 00:00:00")
    assert {event[2] for event in history.events} == {"2026-12-28 07:05:00", "2026-12-27 07:35:00"}


def test_local_timestamp_to_utc():
    # Montevideo es UTC-3 todo el año.
    assert parse_local_timestamp("2026-12-23 15:49:50", TZ) == datetime(
        2026, 12, 23, 18, 49, 50, tzinfo=timezone.utc
    )
    assert parse_local_timestamp("2026-12-30 08:00", TZ).hour == 11
    assert parse_local_timestamp("", TZ) is None
    assert parse_local_timestamp("no es fecha", TZ) is None


def test_ckan_resource_selection():
    package = {
        "name": "levantes",
        "resources": [
            {"name": "Levantes de las últimas 24 horas", "url": "https://ckan-data.montevideo.gub.uy/vistas/levantes-contenedores?format=csv"},
            {"name": "Levante contenedores 05-2026 -  08-2026 ", "url": "https://ckan-data.montevideo.gub.uy/a.csv", "last_modified": "2026-09-01"},
            {"name": "Levante contenedores 09-2026 -  12-2026 ", "url": "https://ckan-data.montevideo.gub.uy/b.csv", "last_modified": "2026-12-30"},
            {"name": "Levante contenedores 01-2027 -  04-2027 ", "url": "https://ckan-data.montevideo.gub.uy/c.csv"},
        ],
    }
    assert "vistas/levantes-contenedores" in find_live_feed(package)["url"]
    resources = history_resources(package)
    assert [r.start for r in resources] == [date(2026, 5, 1), date(2026, 9, 1), date(2027, 1, 1)]
    assert resources[1].end == date(2027, 1, 1)
    # 90 días hacia atrás desde el 10 de enero tocan dos cuatrimestres.
    covering = resources_covering(resources, date(2026, 10, 12), date(2027, 1, 10))
    assert [r.url[-5:] for r in covering] == ["b.csv", "c.csv"]


def test_download_rejects_hosts_outside_the_intendencia(tmp_path):
    client = CkanClient("https://ckan.montevideo.gub.uy/api/3/action", tmp_path, "test")
    for url in (
        "https://example.com/Contenedores_domiciliarios.zip",
        "http://ckan-data.montevideo.gub.uy/x.csv",
        "https://montevideo.gub.uy.example.com/x.csv",
    ):
        with pytest.raises(CkanError, match="dominio permitido"):
            client.download(url, "x.csv")


class _FakeResponse:
    def __init__(self, status=200, payload=None, body=b""):
        self.status_code, self._payload, self._body = status, payload, body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)

    def json(self):
        return self._payload

    def iter_content(self, chunk_size=1):
        yield self._body


class _FakeSession:
    """Devuelve en orden las respuestas dadas; una excepción se lanza."""

    def __init__(self, outcomes):
        self.outcomes, self.calls, self.headers = list(outcomes), 0, {}

    def get(self, *args, **kwargs):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _client(tmp_path, outcomes, attempts=3):
    client = CkanClient(
        "https://ckan.montevideo.gub.uy/api/3/action", tmp_path, "test",
        attempts=attempts, retry_wait_seconds=0,
    )
    client.session = _FakeSession(outcomes)
    return client


def test_package_show_retries_after_a_timeout(tmp_path):
    ok = _FakeResponse(payload={"success": True, "result": {"name": "x"}})
    client = _client(tmp_path, [requests.ReadTimeout("read timeout"), _FakeResponse(status=503), ok])
    assert client.package_show("x") == {"name": "x"}
    assert client.session.calls == 3


def test_package_show_gives_up_after_the_configured_attempts(tmp_path):
    client = _client(tmp_path, [requests.ReadTimeout("read timeout")] * 3)
    with pytest.raises(CkanError, match="tras 3 intentos"):
        client.package_show("x")
    assert client.session.calls == 3


def test_client_errors_are_not_retried(tmp_path):
    client = _client(tmp_path, [_FakeResponse(status=404), _FakeResponse(payload={"success": True})])
    with pytest.raises(CkanError, match="tras 1 intento"):
        client.package_show("no-existe")
    assert client.session.calls == 1


def test_download_retries_and_leaves_no_partial_file(tmp_path):
    url = "https://ckan-data.montevideo.gub.uy/x.csv"
    client = _client(tmp_path, [requests.ConnectionError("corte"), _FakeResponse(body=b"a,b\n1,2\n")])
    path = client.download(url, "x.csv")
    assert path.read_bytes() == b"a,b\n1,2\n"
    assert not (tmp_path / "x.csv.part").exists()

    failing = _client(tmp_path, [requests.ConnectionError("corte")] * 2, attempts=2)
    with pytest.raises(CkanError, match="tras 2 intentos"):
        failing.download(url, "y.csv")
    assert not (tmp_path / "y.csv").exists() and not (tmp_path / "y.csv.part").exists()


def test_mock_dataset_uses_the_real_raw_formats():
    now = datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)
    raw = build_mock_dataset(now, TZ)
    schedules = parse_container_schedules(raw.schedules_text)
    circuits, failed = parse_circuits(raw.circuits_text)
    live = parse_live_feed(raw.live_stream)
    history = parse_history(raw.history_streams)
    assert len(schedules) == 6 and len(circuits) == 6 and failed == []
    assert all(c["geometry"]["type"] == "Polygon" for c in circuits)
    assert len(history.current) == 240
    assert len(live.containers) == 228  # 2 inactivos por circuito quedan fuera del feed
    assert len(history.events) > 2000
