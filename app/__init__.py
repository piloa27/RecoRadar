"""RecoRadar MVD: contenedores, circuitos y franjas estimadas de recolección."""
from __future__ import annotations

from flask import Flask

from . import db
from .cli import register_cli
from .config import get_config
from .errors import register_error_handlers


def create_app(config_name: str | None = None, overrides: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_object(get_config(config_name))
    app.config.setdefault("MAX_CONTENT_LENGTH", 64 * 1024)
    if overrides:
        app.config.update(overrides)
    app.json.ensure_ascii = False  # tildes legibles en las respuestas JSON

    db.init_app(app)
    register_error_handlers(app)

    from .blueprints.admin import bp as admin_bp
    from .blueprints.api import bp as api_bp
    from .blueprints.main import bp as main_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(admin_bp)
    register_cli(app)
    return app
