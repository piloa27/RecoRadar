"""Rutas de administración, protegidas por ADMIN_TOKEN."""
from __future__ import annotations

import hmac

from flask import Blueprint, current_app, jsonify, request

from ..db import get_db
from ..errors import ApiError
from ..services.jobs import start_background_sync

bp = Blueprint("admin", __name__, url_prefix="/admin")


@bp.before_request
def require_token() -> None:
    expected = current_app.config.get("ADMIN_TOKEN") or ""
    if not expected:
        raise ApiError(
            503, "admin_disabled", "Definí ADMIN_TOKEN en el entorno para habilitar /admin."
        )
    provided = request.headers.get("X-Admin-Token", "")
    authorization = request.headers.get("Authorization", "")
    if not provided and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()
    if not provided or not hmac.compare_digest(provided.encode(), expected.encode()):
        raise ApiError(401, "unauthorized", "Token de administración inválido o ausente.")


def _flag(value) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "si", "on"}


@bp.post("/sync")
def sync():
    """Dispara la ingesta. Responde 202 y sigue en segundo plano.

    Parámetros (query string o JSON): mode=full|quick, mock=1 para datos de prueba.
    """
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    mode = str(request.args.get("mode") or body.get("mode") or "full").lower()
    if mode not in ("full", "quick"):
        raise ApiError(400, "invalid_mode", "mode debe ser 'full' o 'quick'.")
    seed_mock = _flag(request.args.get("mock") or body.get("mock") or "")

    started = start_background_sync(current_app._get_current_object(), mode, seed_mock)
    if not started:
        raise ApiError(409, "sync_running", "Ya hay una sincronización en curso.")
    return (
        jsonify(
            {
                "status": "started",
                "mode": mode,
                "kind": "mock" if seed_mock else "ckan",
                "status_url": "/admin/sync/status",
            }
        ),
        202,
    )


@bp.get("/sync/status")
def sync_status():
    run = get_db().sync_state.find_one({"_id": "last_run"}, {"_id": 0})
    if run is None:
        return jsonify({"status": "never_run"})
    for key in ("started_at", "finished_at"):
        if run.get(key) is not None:
            run[key] = run[key].isoformat()
    return jsonify(run)
