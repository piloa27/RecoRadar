"""Errores de la API con respuesta JSON uniforme."""
from __future__ import annotations

from flask import Flask, jsonify, request
from pymongo.errors import PyMongoError
from werkzeug.exceptions import HTTPException


class ApiError(Exception):
    """Error esperado: se devuelve tal cual al cliente."""

    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details


def error_response(status: int, code: str, message: str, details: dict | None = None):
    payload: dict = {"error": {"code": code, "message": message}}
    if details:
        payload["error"]["details"] = details
    return jsonify(payload), status


def _is_api_request() -> bool:
    return request.path.startswith(("/api/", "/admin/"))


def register_error_handlers(app: Flask) -> None:
    @app.errorhandler(ApiError)
    def handle_api_error(exc: ApiError):
        return error_response(exc.status, exc.code, exc.message, exc.details)

    @app.errorhandler(PyMongoError)
    def handle_mongo_error(exc: PyMongoError):
        app.logger.error("Error de MongoDB en %s: %s", request.path, exc)
        message = "La base de datos no está disponible. ¿Está corriendo MongoDB?"
        if _is_api_request():
            return error_response(503, "database_unavailable", message)
        return message, 503

    @app.errorhandler(HTTPException)
    def handle_http_error(exc: HTTPException):
        if _is_api_request():
            code = (exc.name or "error").lower().replace(" ", "_")
            return error_response(exc.code or 500, code, exc.description or exc.name)
        return exc

    @app.errorhandler(Exception)
    def handle_unexpected(exc: Exception):
        app.logger.exception("Error no controlado en %s", request.path)
        if _is_api_request():
            return error_response(500, "internal_error", "Error interno del servidor.")
        return "Error interno del servidor.", 500
