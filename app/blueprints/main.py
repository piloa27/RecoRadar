from __future__ import annotations

from flask import Blueprint, current_app, jsonify, render_template

from ..services.estimate import DISCLAIMER

bp = Blueprint("main", __name__)


@bp.get("/healthz")
def healthz():
    """Chequeo de salud para el hosting. No consulta la base a propósito."""
    return jsonify({"status": "ok"})


@bp.get("/")
def index():
    config = current_app.config
    client_config = {
        "center": list(config["MAP_CENTER"]),
        "zoom": config["MAP_ZOOM"],
        "bbox": list(config["MONTEVIDEO_BBOX"]),
        "tileUrl": config["TILE_URL"],
        "tileAttribution": config["TILE_ATTRIBUTION"],
        "timezone": config["LOCAL_TIMEZONE"],
        "geocoding": config["GEOCODING_ENABLED"],
        "noteMaxLength": config["REPORT_NOTE_MAX_LENGTH"],
    }
    return render_template("index.html", client_config=client_config, disclaimer=DISCLAIMER)
