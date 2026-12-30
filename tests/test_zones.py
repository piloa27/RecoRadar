"""Zonas de Hogares Sustentables: lectura del KML y descarga. No requieren MongoDB."""
import pytest
import requests

from app.services.ckan import CkanClient, CkanError
from app.services.geo import wgs84_to_utm
from app.services.mock import MOCK_CENTER, build_mock_zones_kml
from app.services.zones import parse_zones_kml

GOOGLE = ("google.com", "googleusercontent.com")
KML_URL = "https://www.google.com/maps/d/kml?mid=abc&forcekml=1"


def _mock_kml() -> bytes:
    return build_mock_zones_kml(*wgs84_to_utm(*MOCK_CENTER))


def test_parse_keeps_only_program_zones_and_cleans_free_text():
    zones, skipped = parse_zones_kml(_mock_kml())
    assert skipped == 0
    # La carpeta "Municipios" no es una zona del programa.
    by_name = {zone["name"]: zone for zone in zones}
    assert set(by_name) == {"Barrio de prueba", "Cooperativa de prueba"}

    barrio = by_name["Barrio de prueba"]
    assert barrio["kind"] == "intradomiciliario"
    assert barrio["delivered_on"] == "2024-04-09"
    assert barrio["households"] == "1.144"
    assert barrio["removed_containers"] == "34"
    assert barrio["mixed_pickup"] == "Lunes y jueves a partir de las 13.30 h."
    assert barrio["recyclables_pickup"] == "Viernes a partir de las 14 h."
    # Viñetas fuera, una línea por ítem.
    assert barrio["equipment"].splitlines() == [
        "Contenedores intradomiciliarios para materiales reciclables.",
        "Contenedores intradomiciliarios para residuos mezclados.",
    ]
    assert barrio["geometry"]["type"] == "Polygon"
    lon, lat = barrio["geometry"]["coordinates"][0][0]
    assert -56.3 < lon < -56.0 and -35.0 < lat < -34.8
    # Los grupos de WhatsApp del mapa no se guardan.
    assert "whatsapp" not in str(barrio).lower()

    cooperativa = by_name["Cooperativa de prueba"]
    # Carpeta "Hogares intraprediales." (con punto) y campos con espacio final.
    assert cooperativa["kind"] == "intrapredial"
    assert cooperativa["address"] == "Calle Falsa 123"
    assert cooperativa["delivered_on"] is None  # "a confirmar" no es una fecha
    assert cooperativa["households"] == "40 (entre las 2 zonas)"  # texto libre, tal cual
    assert cooperativa["removed_containers"] is None
    assert cooperativa["recyclables_pickup"] is None  # "-" quiere decir que no hay
    assert cooperativa["mixed_pickup"] == "Martes, jueves y sábados - turno matutino"


def test_zone_ids_are_stable_and_unique():
    first, _ = parse_zones_kml(_mock_kml())
    second, _ = parse_zones_kml(_mock_kml())
    assert [z["zone_id"] for z in first] == [z["zone_id"] for z in second]
    assert len({z["zone_id"] for z in first}) == len(first)


@pytest.mark.parametrize(
    "data, message",
    [
        (b"<html><body>Sign in</body></html>", "ninguna zona"),
        (b"esto no es xml", "no se pudo leer"),
        (b'<?xml version="1.0"?><!DOCTYPE kml [<!ENTITY a "b">]><kml/>', "DTD"),
        (
            b'<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
            b"<Folder><name>Municipios</name></Folder></Document></kml>",
            "ninguna zona",
        ),
    ],
)
def test_unusable_kml_raises_instead_of_returning_nothing(data, message):
    # Así una respuesta rota no borra las zonas ya guardadas.
    with pytest.raises(ValueError, match=message):
        parse_zones_kml(data)


def test_zone_outside_montevideo_or_without_polygon_is_skipped():
    kml = _mock_kml().decode("utf-8")
    far = kml.replace("-56.", "-50.")  # corre todo fuera del departamento
    with pytest.raises(ValueError, match="ninguna zona"):
        parse_zones_kml(far.encode("utf-8"))


class _Response:
    def __init__(self, body=b"", url=KML_URL, status=200):
        self._body, self.url, self.status_code = body, url, status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)

    def iter_content(self, chunk_size=1):
        for start in range(0, len(self._body), 4):
            yield self._body[start : start + 4]


class _Session:
    def __init__(self, outcomes):
        self.outcomes, self.calls, self.headers = list(outcomes), 0, {}

    def get(self, *args, **kwargs):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _client(tmp_path, outcomes):
    client = CkanClient(
        "https://ckan.montevideo.gub.uy/api/3/action", tmp_path, "test",
        attempts=3, retry_wait_seconds=0,
    )
    client.session = _Session(outcomes)
    return client


def test_get_bytes_retries_and_returns_the_body(tmp_path):
    client = _client(tmp_path, [requests.ConnectionError("corte"), _Response(b"<kml/>")])
    assert client.get_bytes(KML_URL, "mapa", GOOGLE, 1000) == b"<kml/>"
    assert client.session.calls == 2


def test_get_bytes_checks_host_redirects_and_size(tmp_path):
    # Dominio no permitido: ni siquiera se hace el pedido.
    client = _client(tmp_path, [])
    for url in ("https://example.com/x.kml", "http://www.google.com/x.kml", "https://google.com.example.com/x"):
        with pytest.raises(CkanError, match="dominio permitido"):
            client.get_bytes(url, "mapa", GOOGLE, 1000)
    assert client.session.calls == 0

    redirected = _client(tmp_path, [_Response(b"<kml/>", url="https://example.com/login")])
    with pytest.raises(CkanError, match="dominio permitido"):
        redirected.get_bytes(KML_URL, "mapa", GOOGLE, 1000)

    huge = _client(tmp_path, [_Response(b"x" * 50)])
    with pytest.raises(CkanError, match="supera 10 bytes"):
        huge.get_bytes(KML_URL, "mapa", GOOGLE, 10)
    assert huge.session.calls == 1  # no tiene sentido reintentar
