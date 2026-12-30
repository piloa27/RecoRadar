"""Cliente mínimo del CKAN de la Intendencia de Montevideo.

Los recursos de División Limpieza NO están cargados en el DataStore, así que
`datastore_search` responde 400. El flujo es: `package_show` para descubrir las
URLs vigentes y descarga del archivo completo.

Los servidores de la IM responden rápido desde Uruguay, pero desde afuera (por
ejemplo desde GitHub Actions) a veces demoran más de un minuto o no contestan.
Por eso cada pedido se reintenta antes de darlo por fallado.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable, TypeVar
from urllib.parse import urlparse

import requests

# "Levante contenedores 09-2026 -  12-2026"
_PERIOD_RE = re.compile(r"(\d{2})-(\d{4})\s*-\s*(\d{2})-(\d{4})")

T = TypeVar("T")


class CkanError(RuntimeError):
    pass


@dataclass(frozen=True)
class HistoryResource:
    name: str
    url: str
    last_modified: str | None
    start: date  # primer día del período
    end: date  # primer día del mes siguiente al período


class CkanClient:
    def __init__(
        self,
        api_url: str,
        cache_dir: str | Path,
        user_agent: str,
        timeout: int = 60,
        allowed_host_suffix: str = "montevideo.gub.uy",
        attempts: int = 3,
        retry_wait_seconds: float = 10.0,
    ):
        self.api_url = api_url.rstrip("/")
        self.cache_dir = Path(cache_dir)
        self.timeout = timeout
        self.allowed_host_suffix = allowed_host_suffix
        self.attempts = max(1, attempts)
        self.retry_wait_seconds = retry_wait_seconds
        self.session = requests.Session()
        self.session.headers["User-Agent"] = user_agent

    def _with_retries(self, action: Callable[[], T], what: str) -> T:
        """Ejecuta `action`, reintentando ante errores de red o del servidor."""
        last_error: Exception | None = None
        for attempt in range(1, self.attempts + 1):
            try:
                return action()
            except (requests.RequestException, ValueError, OSError) as exc:
                last_error = exc
                status = getattr(getattr(exc, "response", None), "status_code", None)
                # Un 404 o un 403 no se arreglan reintentando.
                if status is not None and 400 <= status < 500 and status not in (408, 429):
                    break
                if attempt < self.attempts:
                    time.sleep(self.retry_wait_seconds * attempt)
        tries = "intento" if attempt == 1 else "intentos"
        raise CkanError(f"{what} (tras {attempt} {tries}): {last_error}") from last_error

    # -- API -----------------------------------------------------------------

    def package_show(self, dataset_id: str) -> dict:
        def request() -> dict:
            response = self.session.get(
                f"{self.api_url}/package_show", params={"id": dataset_id}, timeout=self.timeout
            )
            response.raise_for_status()
            return response.json()

        payload = self._with_retries(request, f"No se pudo consultar el dataset {dataset_id}")
        if not payload.get("success"):
            raise CkanError(f"CKAN rechazó la consulta del dataset {dataset_id}")
        return payload["result"]

    # -- Descargas -----------------------------------------------------------

    def _check_url(self, url: str, suffixes: tuple[str, ...] | None = None) -> None:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        allowed = [s.lower() for s in (suffixes or (self.allowed_host_suffix,))]
        if parsed.scheme != "https" or not any(
            host == suffix or host.endswith("." + suffix) for suffix in allowed
        ):
            raise CkanError(f"URL de recurso fuera del dominio permitido: {url}")

    def get_bytes(
        self, url: str, what: str, allowed_host_suffixes: tuple[str, ...], max_bytes: int
    ) -> bytes:
        """Baja a memoria un recurso chico que no vive en los servidores de la IM.

        Se controla el dominio pedido y el dominio final (por si hay una
        redirección) y se corta si el archivo supera `max_bytes`.
        """
        self._check_url(url, allowed_host_suffixes)

        def fetch() -> bytes:
            with self.session.get(url, stream=True, timeout=self.timeout) as response:
                response.raise_for_status()
                self._check_url(response.url, allowed_host_suffixes)
                chunks, size = [], 0
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    size += len(chunk)
                    if size > max_bytes:
                        raise CkanError(f"{what}: el archivo supera {max_bytes} bytes")
                    chunks.append(chunk)
                return b"".join(chunks)

        return self._with_retries(fetch, what)

    def download(self, url: str, filename: str, version: str | None = None) -> Path:
        """Descarga en streaming a la carpeta de caché.

        Si `version` (el last_modified que informa CKAN) coincide con la de la
        copia local, se reutiliza el archivo y no se vuelve a bajar.
        """
        self._check_url(url)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        target = self.cache_dir / filename
        marker = self.cache_dir / (filename + ".meta.json")

        if version and target.exists() and marker.exists():
            try:
                if json.loads(marker.read_text(encoding="utf-8")).get("version") == version:
                    return target
            except (OSError, ValueError):
                pass

        partial = self.cache_dir / (filename + ".part")

        def fetch() -> None:
            with self.session.get(url, stream=True, timeout=self.timeout) as response:
                response.raise_for_status()
                with open(partial, "wb") as handle:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            handle.write(chunk)

        try:
            self._with_retries(fetch, f"No se pudo descargar {url}")
        except CkanError:
            partial.unlink(missing_ok=True)
            raise
        os.replace(partial, target)
        marker.write_text(json.dumps({"version": version, "url": url}), encoding="utf-8")
        return target


# -- Selección de recursos dentro de un dataset ------------------------------


def find_resource_by_filename(package: dict, filename: str) -> dict:
    wanted = filename.lower()
    for resource in package.get("resources", []):
        url = (resource.get("url") or "").lower()
        if url.rsplit("/", 1)[-1] == wanted:
            return resource
    for resource in package.get("resources", []):
        if wanted in (resource.get("name") or "").lower():
            return resource
    raise CkanError(f"El dataset {package.get('name')} no tiene el recurso {filename}")


def find_live_feed(package: dict) -> dict:
    for resource in package.get("resources", []):
        if "vistas/levantes-contenedores" in (resource.get("url") or ""):
            return resource
    for resource in package.get("resources", []):
        if "24 horas" in (resource.get("name") or "").lower():
            return resource
    raise CkanError("No se encontró el recurso de levantes de las últimas 24 horas")


def history_resources(package: dict) -> list[HistoryResource]:
    """Recursos cuatrimestrales, ordenados del más viejo al más nuevo."""
    found: list[HistoryResource] = []
    for resource in package.get("resources", []):
        match = _PERIOD_RE.search(resource.get("name") or "")
        if not match or not resource.get("url"):
            continue
        start_month, start_year, end_month, end_year = (int(g) for g in match.groups())
        if not (1 <= start_month <= 12 and 1 <= end_month <= 12):
            continue
        end = date(end_year + (end_month == 12), end_month % 12 + 1, 1)
        found.append(
            HistoryResource(
                name=resource["name"].strip(),
                url=resource["url"],
                last_modified=resource.get("last_modified"),
                start=date(start_year, start_month, 1),
                end=end,
            )
        )
    return sorted(found, key=lambda r: r.start)


def resources_covering(resources: list[HistoryResource], since: date, until: date) -> list[HistoryResource]:
    """Los cuatrimestres que tocan el rango [since, until]."""
    return [r for r in resources if r.start <= until and r.end > since]
