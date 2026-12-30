"""Ejecución de sincronizaciones, desde la CLI o en segundo plano desde /admin/sync."""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Callable, Mapping
from zoneinfo import ZoneInfo

from flask import Flask
from pymongo.database import Database

from .ingest import apply_dataset, sync_from_ckan
from .mock import build_mock_dataset

# Evita dos sincronizaciones simultáneas dentro del mismo proceso.
_lock = threading.Lock()


def _record(database: Database, **fields) -> None:
    database.sync_state.update_one({"_id": "last_run"}, {"$set": fields}, upsert=True)


def run_sync(
    database: Database,
    config: Mapping,
    mode: str = "full",
    seed_mock: bool = False,
    log: Callable[[str], None] = lambda _: None,
) -> dict:
    """Corre una sincronización y deja registrado cómo terminó."""
    started = datetime.now(timezone.utc)
    kind = "mock" if seed_mock else "ckan"
    _record(
        database,
        status="running",
        kind=kind,
        mode=mode,
        started_at=started,
        finished_at=None,
        error=None,
        summary=None,
    )
    try:
        if seed_mock:
            raw = build_mock_dataset(started, ZoneInfo(config["LOCAL_TIMEZONE"]))
            summary = apply_dataset(database, config, raw, now=started, log=log)
        else:
            summary = sync_from_ckan(database, config, mode=mode, log=log)
    except Exception as exc:
        _record(database, status="error", finished_at=datetime.now(timezone.utc), error=str(exc))
        raise
    finished = datetime.now(timezone.utc)
    summary["duration_seconds"] = round((finished - started).total_seconds(), 1)
    _record(database, status="ok", finished_at=finished, summary=summary)
    return summary


def start_background_sync(app: Flask, mode: str, seed_mock: bool = False) -> bool:
    """Lanza la sincronización en un hilo. Devuelve False si ya hay una corriendo."""
    if not _lock.acquire(blocking=False):
        return False

    def worker() -> None:
        try:
            with app.app_context():
                database = app.extensions["mongo_db"]
                run_sync(database, app.config, mode=mode, seed_mock=seed_mock, log=app.logger.info)
        except Exception:
            app.logger.exception("Falló la sincronización en segundo plano")
        finally:
            _lock.release()

    if app.config.get("SYNC_IN_BACKGROUND", True):
        threading.Thread(target=worker, name="recoradar-sync", daemon=True).start()
    else:
        worker()
    return True
