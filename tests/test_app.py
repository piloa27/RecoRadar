"""Tests de la app que no necesitan MongoDB."""
import pytest

from app import create_app
from app.blueprints.api import client_ip


@pytest.fixture()
def offline_app():
    # connect=False en el cliente: no se abre ninguna conexión a la base.
    return create_app("testing", {"AUTO_CREATE_INDEXES": False})


def test_healthz_does_not_need_the_database(offline_app):
    response = offline_app.test_client().get("/healthz")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_favicon_is_served_from_the_root(offline_app):
    response = offline_app.test_client().get("/favicon.ico")
    assert response.status_code == 200
    assert response.mimetype == "image/x-icon"
    # Cabecera de un .ico: reservado 0, tipo 1 (ícono), 3 tamaños.
    assert response.data[:6] == b"\x00\x00\x01\x00\x03\x00"
    svg = offline_app.test_client().get("/static/favicon.svg")
    assert svg.status_code == 200 and svg.mimetype == "image/svg+xml"


def test_client_ip_defaults_to_the_connection(offline_app):
    headers = {"X-Forwarded-For": "203.0.113.9", "CF-Connecting-IP": "203.0.113.9"}
    with offline_app.test_request_context(headers=headers, environ_base={"REMOTE_ADDR": "10.0.0.5"}):
        # Sin configuración no se confía en cabeceras que cualquiera puede enviar.
        assert client_ip() == "10.0.0.5"


def test_client_ip_from_configured_headers(offline_app):
    offline_app.config["CLIENT_IP_HEADERS"] = ("CF-Connecting-IP", "X-Forwarded-For")
    base = {"REMOTE_ADDR": "10.0.0.5"}
    with offline_app.test_request_context(
        headers={"CF-Connecting-IP": "198.51.100.7", "X-Forwarded-For": "203.0.113.9, 10.0.0.1"},
        environ_base=base,
    ):
        assert client_ip() == "198.51.100.7"
    with offline_app.test_request_context(
        headers={"X-Forwarded-For": "2001:db8::1, 10.0.0.1"}, environ_base=base
    ):
        assert client_ip() == "2001:db8::1"
    # Valores que no son una IP se descartan.
    with offline_app.test_request_context(
        headers={"CF-Connecting-IP": "no-es-una-ip", "X-Forwarded-For": "<script>"}, environ_base=base
    ):
        assert client_ip() == "10.0.0.5"
