"""Búsqueda de direcciones con Nominatim (OpenStreetMap).

La política de uso de Nominatim exige identificarse con un User-Agent propio,
no superar 1 consulta por segundo y cachear resultados. El caché vive en
MongoDB (colección `geocode_cache`, con vencimiento por índice TTL).
El límite de 1 req/s se aplica por proceso.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Mapping

import requests
from pymongo.database import Database
from pymongo.errors import PyMongoError

_lock = threading.Lock()
_last_call = 0.0


class GeocodeError(RuntimeError):
    pass


def normalize_query(query: str) -> str:
    return " ".join(query.lower().split())


def geocode(database: Database, config: Mapping, query: str) -> list[dict]:
    global _last_call
    key = normalize_query(query)
    cached = database.geocode_cache.find_one({"query": key})
    if cached is not None:
        return cached["results"]

    min_lon, min_lat, max_lon, max_lat = config["MONTEVIDEO_BBOX"]
    params = {
        # Sin la ciudad, Nominatim devuelve calles homónimas de Canelones.
        "q": query if "montevideo" in key else f"{query}, Montevideo",
        "format": "jsonv2",
        "limit": 5,
        "countrycodes": "uy",
        "viewbox": f"{min_lon},{max_lat},{max_lon},{min_lat}",
        "bounded": 1,
        "accept-language": "es",
    }
    with _lock:
        wait = config["NOMINATIM_MIN_INTERVAL_S"] - (time.monotonic() - _last_call)
        if wait > 0:
            time.sleep(wait)
        try:
            response = requests.get(
                config["NOMINATIM_URL"],
                params=params,
                headers={"User-Agent": config["HTTP_USER_AGENT"]},
                timeout=10,
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise GeocodeError(str(exc)) from exc
        finally:
            _last_call = time.monotonic()

    results = []
    for item in payload if isinstance(payload, list) else []:
        try:
            results.append(
                {
                    "label": str(item.get("display_name", ""))[:200],
                    "lat": float(item["lat"]),
                    "lon": float(item["lon"]),
                }
            )
        except (KeyError, TypeError, ValueError):
            continue

    try:
        database.geocode_cache.update_one(
            {"query": key},
            {"$set": {"results": results, "created_at": datetime.now(timezone.utc)}},
            upsert=True,
        )
    except PyMongoError:
        pass  # el caché es una optimización: si falla, igual se responde
    return results
