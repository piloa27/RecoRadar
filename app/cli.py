"""Comandos `flask ...` para cargar y mantener los datos."""
from __future__ import annotations

import json

import click
from flask import Flask

from .db import ensure_indexes, get_db
from .services.jobs import run_sync


def register_cli(app: Flask) -> None:
    @app.cli.command("init-db")
    def init_db() -> None:
        """Crea los índices de MongoDB (incluidos los 2dsphere)."""
        ensure_indexes(get_db(), app.config["GEOCODE_CACHE_DAYS"])
        click.echo(f"Índices listos en la base '{app.config['MONGO_DB_NAME']}'.")

    @app.cli.command("sync")
    @click.option(
        "--quick",
        is_flag=True,
        help="Solo contenedores, circuitos y feed de 24 h (no baja el historial de ~140 MB).",
    )
    @click.option(
        "--seed-mock",
        is_flag=True,
        help="Carga datos de prueba generados localmente, sin usar la red.",
    )
    @click.option("--yes", is_flag=True, help="No pedir confirmación al reemplazar datos.")
    def sync(quick: bool, seed_mock: bool, yes: bool) -> None:
        """Ingesta desde el CKAN de la Intendencia de Montevideo."""
        database = get_db()
        ensure_indexes(database, app.config["GEOCODE_CACHE_DAYS"])

        # Los datos reales y los de prueba no se mezclan: cambiar de uno a otro
        # vacía contenedores, circuitos, historial y reportes.
        new_kind = "mock" if seed_mock else "ckan"
        current = (database.sync_state.find_one({"_id": "dataset"}) or {}).get("kind")
        if current and current != new_kind and not yes:
            click.confirm(
                f"La base '{app.config['MONGO_DB_NAME']}' tiene datos '{current}'. "
                f"Cargar datos '{new_kind}' los BORRA (incluidos los reportes). ¿Continuar?",
                abort=True,
            )
        summary = run_sync(
            database,
            app.config,
            mode="quick" if quick else "full",
            seed_mock=seed_mock,
            log=click.echo,
        )
        click.echo(json.dumps(summary, indent=2, ensure_ascii=False, default=str))
