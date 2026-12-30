"""Configuración por entorno. Los valores salen de variables de entorno o de `.env`."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

_INSECURE_SECRET = "dev-insecure-change-me"


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def _list(name: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in os.environ.get(name, "").split(",") if part.strip())


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "si", "sí", "on"}


class BaseConfig:
    ENV_NAME = "base"
    DEBUG = False
    TESTING = False

    SECRET_KEY = os.environ.get("SECRET_KEY", _INSECURE_SECRET)

    # --- MongoDB -----------------------------------------------------------
    MONGO_URI = os.environ.get("MONGO_URI", "mongodb://localhost:27017")
    MONGO_DB_NAME = os.environ.get("MONGO_DB_NAME", "recoradar")
    MONGO_TIMEOUT_MS = _int("MONGO_TIMEOUT_MS", 3000)
    AUTO_CREATE_INDEXES = True

    # --- Administración ----------------------------------------------------
    # Sin token, /admin/sync queda deshabilitado (responde 503).
    ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")

    # --- CKAN de la Intendencia de Montevideo ------------------------------
    CKAN_API_URL = os.environ.get(
        "CKAN_API_URL", "https://ckan.montevideo.gub.uy/api/3/action"
    )
    CKAN_DATASET_CONTAINERS = os.environ.get(
        "CKAN_DATASET_CONTAINERS",
        "contenedores-de-residuos-domiciliarios-ubicacion-circuitos-y-frecuencia-de-recoleccion",
    )
    CKAN_DATASET_PICKUPS = os.environ.get(
        "CKAN_DATASET_PICKUPS",
        "informacion-de-levantes-de-contenedores-domiciliarios",
    )
    # Solo se descargan recursos de estos dominios, aunque el CKAN indique otra URL.
    CKAN_ALLOWED_HOST_SUFFIX = "montevideo.gub.uy"
    HTTP_USER_AGENT = os.environ.get("HTTP_USER_AGENT", "RecoRadarMVD/0.1 (MVP educativo)")
    HTTP_TIMEOUT = _int("HTTP_TIMEOUT", 60)
    # Los servidores de la IM a veces no responden desde fuera de Uruguay.
    HTTP_RETRIES = _int("HTTP_RETRIES", 3)
    HTTP_RETRY_WAIT_SECONDS = _float("HTTP_RETRY_WAIT_SECONDS", 10.0)
    # Los CSV cuatrimestrales pesan ~140 MB: van a la carpeta temporal del
    # sistema y no al proyecto, para no subirlos a git ni a OneDrive.
    DATA_CACHE_DIR = os.environ.get(
        "DATA_CACHE_DIR", str(Path(tempfile.gettempdir()) / "recoradar_cache")
    )

    # --- Programa Hogares Sustentables -------------------------------------
    # Zonas donde la IM entregó contenedores para usar dentro del hogar o del
    # predio y retiró los de la calle. No están en el CKAN: la IM las publica
    # en un mapa de Google My Maps, que se baja como KML. Vacío = no se usan.
    ZONES_KML_URL = os.environ.get(
        "ZONES_KML_URL",
        "https://www.google.com/maps/d/kml?mid=1IkgKWP0tyeHbtZVii11NnU0tiJc3aNc&forcekml=1",
    ).strip()
    ZONES_ALLOWED_HOST_SUFFIXES = ("google.com", "googleusercontent.com")
    ZONES_KML_MAX_BYTES = 30 * 1024 * 1024
    ZONES_PROGRAM_URL = (
        "https://montevideo.gub.uy/tipo/area-tematica/ambiente/limpieza/"
        "programa-hogares-sustentables"
    )

    # --- Datos y estimación ------------------------------------------------
    LOCAL_TIMEZONE = "America/Montevideo"
    # Días de historial de levantes que se guardan en MongoDB.
    HISTORY_RETENTION_DAYS = _int("HISTORY_RETENTION_DAYS", 90)
    # Ventana móvil usada para estimar. Con 28 días quedan ~4 muestras por día
    # de la semana, muy pocas para un percentil; 56 días da el doble.
    ESTIMATE_WINDOW_DAYS = _int("ESTIMATE_WINDOW_DAYS", 56)
    ESTIMATE_MIN_SAMPLES_WEEKDAY = _int("ESTIMATE_MIN_SAMPLES_WEEKDAY", 3)
    ESTIMATE_MIN_SAMPLES_TOTAL = _int("ESTIMATE_MIN_SAMPLES_TOTAL", 3)
    # Un contenedor fuera del feed en vivo y sin levantes en estos días se
    # considera "sin datos recientes" y no se muestra por defecto.
    STALE_AFTER_DAYS = _int("STALE_AFTER_DAYS", 30)
    CIRCUIT_SIMPLIFY_METERS = _float("CIRCUIT_SIMPLIFY_METERS", 3.0)
    CONTAINERS_MAX_RESULTS = _int("CONTAINERS_MAX_RESULTS", 20000)

    # --- Reportes de usuarios ----------------------------------------------
    # Cabeceras de las que tomar la IP del visitante, en orden de preferencia.
    # Vacío = la IP de la conexión (correcto en local). Detrás de un proxy como
    # el de Render la conexión es siempre la del proxy, y sin esto el límite de
    # reportes se aplicaría a todos los visitantes juntos. Solo hay que
    # confiar en estas cabeceras cuando la app NO es accesible salteando el proxy.
    CLIENT_IP_HEADERS = _list("CLIENT_IP_HEADERS")
    REPORT_RATE_LIMIT_COUNT = _int("REPORT_RATE_LIMIT_COUNT", 5)
    REPORT_RATE_LIMIT_WINDOW_MIN = _int("REPORT_RATE_LIMIT_WINDOW_MIN", 10)
    REPORT_DEDUPE_WINDOW_MIN = _int("REPORT_DEDUPE_WINDOW_MIN", 15)
    REPORT_NOTE_MAX_LENGTH = 280

    # --- Mapa y geocodificación --------------------------------------------
    TILE_URL = os.environ.get(
        "TILE_URL", "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
    )
    TILE_ATTRIBUTION = (
        '&copy; colaboradores de <a href="https://www.openstreetmap.org/copyright">'
        "OpenStreetMap</a> | Datos: Intendencia de Montevideo"
    )
    MAP_CENTER = (-34.9011, -56.1645)
    MAP_ZOOM = 14
    # lon mín, lat mín, lon máx, lat máx
    MONTEVIDEO_BBOX = (-56.47, -34.95, -55.93, -34.68)

    GEOCODING_ENABLED = _bool("GEOCODING_ENABLED", True)
    NOMINATIM_URL = os.environ.get(
        "NOMINATIM_URL", "https://nominatim.openstreetmap.org/search"
    )
    NOMINATIM_MIN_INTERVAL_S = 1.1
    GEOCODE_CACHE_DAYS = 30


class DevelopmentConfig(BaseConfig):
    ENV_NAME = "development"
    DEBUG = True


class ProductionConfig(BaseConfig):
    ENV_NAME = "production"


class TestingConfig(BaseConfig):
    ENV_NAME = "testing"
    TESTING = True
    MONGO_DB_NAME = "recoradar_test"
    ADMIN_TOKEN = "test-token"
    GEOCODING_ENABLED = False


_CONFIGS = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
}


def get_config(name: str | None = None) -> type[BaseConfig]:
    name = (name or os.environ.get("APP_ENV") or "development").lower()
    try:
        config = _CONFIGS[name]
    except KeyError:
        raise RuntimeError(
            f"APP_ENV desconocido: {name!r}. Opciones: {', '.join(_CONFIGS)}"
        ) from None
    if config is ProductionConfig and config.SECRET_KEY == _INSECURE_SECRET:
        raise RuntimeError("En producción hay que definir SECRET_KEY en el entorno.")
    return config
