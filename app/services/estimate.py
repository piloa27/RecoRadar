"""Estimación estadística de la franja horaria de recolección.

IMPORTANTE: no existe un feed GPS público en tiempo real de los camiones de la
Intendencia. Todo lo que devuelve este módulo es una ventana estimada (rango
p25-p75) a partir de levantes históricos y reportes de usuarios; nunca una hora
exacta ni garantizada.

El módulo no toca la base de datos: recibe eventos y devuelve un diccionario.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, time, timedelta, tzinfo

from .schedule import parse_schedule

DAY_MINUTES = 1440

DISCLAIMER = (
    "Estimación estadística a partir de levantes históricos publicados por la "
    "Intendencia de Montevideo y de reportes de usuarios. No existe GPS público "
    "en tiempo real de los camiones: la franja es orientativa, nunca una hora "
    "garantizada."
)


@dataclass(frozen=True)
class EstimateParams:
    window_days: int = 56
    min_samples_weekday: int = 3
    min_samples_total: int = 3
    # Dos eventos a menos de este tiempo se consideran el mismo levante
    # (p. ej. un reporte de usuario y el registro oficial).
    dedupe_minutes: int = 60
    # Ancho mínimo de la franja: evita mostrar una "hora exacta".
    min_window_minutes: int = 30


def percentile(sorted_values: list[float], q: float) -> float:
    """Percentil con interpolación lineal sobre una lista ya ordenada."""
    if not sorted_values:
        raise ValueError("No hay valores")
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    position = (len(sorted_values) - 1) * q
    lower = math.floor(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    return sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * (position - lower)


def find_day_cut(minutes: list[float]) -> float:
    """Minuto del día donde "cortar" el reloj: el centro del mayor hueco sin levantes.

    Un turno nocturno tiene levantes a las 23:50 y a las 00:10. Si se calculan
    percentiles sobre la hora cruda, esos dos valores quedan en extremos
    opuestos. Cortando el día en el hueco más grande, todos los levantes de un
    mismo turno quedan contiguos.
    """
    values = sorted(set(round(m, 3) for m in minutes))
    if not values:
        return 0.0
    if len(values) == 1:
        return (values[0] + DAY_MINUTES / 2) % DAY_MINUTES
    best_gap, best_start = -1.0, 0.0
    for index, value in enumerate(values):
        following = values[(index + 1) % len(values)]
        gap = (following - value) % DAY_MINUTES
        if gap > best_gap:
            best_gap, best_start = gap, value
    return (best_start + best_gap / 2) % DAY_MINUTES


def dedupe_events(
    events: list[tuple[datetime, str]], minutes: int
) -> list[tuple[datetime, str]]:
    """Quita eventos casi simultáneos, prefiriendo el dato oficial ("ckan")."""
    kept: list[tuple[datetime, str]] = []
    for when, source in sorted(events, key=lambda e: e[0]):
        if kept and when - kept[-1][0] <= timedelta(minutes=minutes):
            if kept[-1][1] != "ckan" and source == "ckan":
                kept[-1] = (when, source)
            continue
        kept.append((when, source))
    return kept


def _confidence(samples: int, iqr_minutes: float, basis: str) -> str:
    if basis == "weekday" and samples >= 6 and iqr_minutes <= 120:
        return "alta"
    if samples >= 4 and iqr_minutes <= 240:
        return "media"
    return "baja"


def _spread(offsets: list[float], params: EstimateParams) -> tuple[float, float, float, float]:
    ordered = sorted(offsets)
    low, mid, high = (percentile(ordered, q) for q in (0.25, 0.5, 0.75))
    iqr = high - low
    if iqr < params.min_window_minutes:
        half = params.min_window_minutes / 2
        low, high = mid - half, mid + half
    return low, mid, high, iqr


def _historical_windows(
    events: list[tuple[datetime, str]], tz: tzinfo, params: EstimateParams
) -> tuple[list[dict], dict | None]:
    local_times = [when.astimezone(tz) for when, _ in events]
    minutes = [d.hour * 60 + d.minute + d.second / 60 for d in local_times]
    cut = find_day_cut(minutes)

    # "Día de servicio": el día en que cae el corte previo al levante. Así un
    # levante del martes 01:00 de un turno nocturno se agrupa con el del lunes 23:00.
    by_day: dict[int, list[float]] = defaultdict(list)
    pooled: list[float] = []
    for local, minute in zip(local_times, minutes):
        offset = (minute - cut) % DAY_MINUTES
        service_day = (local - timedelta(minutes=offset)).weekday()
        by_day[service_day].append(offset)
        pooled.append(offset)

    weeks = max(params.window_days / 7, 1)
    pooled_low, pooled_mid, pooled_high, pooled_iqr = _spread(pooled, params)
    typical = {
        "start": _clock(cut + pooled_low),
        "median": _clock(cut + pooled_mid),
        "end": _clock(cut + pooled_high),
        "iqr_minutes": round(pooled_iqr),
    }

    windows: list[dict] = []
    for service_day, offsets in by_day.items():
        count = len(offsets)
        if count >= params.min_samples_weekday:
            low, mid, high, iqr = _spread(offsets, params)
            basis, basis_samples = "weekday", count
        elif count >= 2:
            # Pocas muestras para ese día: se usa la franja horaria de todos
            # los días juntos, que es más estable.
            low, mid, high, iqr = pooled_low, pooled_mid, pooled_high, pooled_iqr
            basis, basis_samples = "all_days", len(pooled)
        else:
            continue  # un único levante en la ventana: se trata como excepcional
        confidence = _confidence(basis_samples, iqr, basis)
        if basis == "all_days" and confidence == "alta":
            confidence = "media"
        windows.append(
            {
                "service_weekday": service_day,
                "low": cut + low,
                "mid": cut + mid,
                "high": cut + high,
                "samples": count,
                "probability": round(min(1.0, count / weeks), 2),
                "basis": basis,
                "iqr_minutes": round(iqr),
                "confidence": confidence,
            }
        )
    return windows, typical


def _declared_windows(declared: dict) -> list[dict]:
    start = declared["start_hour"] * 60
    duration = ((declared["end_hour"] - declared["start_hour"]) % 24 or 24) * 60
    return [
        {
            "service_weekday": day,
            "low": start,
            "mid": start + duration / 2,
            "high": start + duration,
            "samples": 0,
            "probability": None,
            "basis": "declared_schedule",
            "iqr_minutes": duration,
            "confidence": "baja",
        }
        for day in declared["days"]
    ]


def _clock(minutes: float) -> str:
    minute = int(round(minutes)) % DAY_MINUTES
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _slot(service_weekday: int, minutes: float) -> dict:
    """Convierte minutos desde las 00:00 del día de servicio en día + hora reales."""
    day_shift, minute = divmod(int(round(minutes)), DAY_MINUTES)
    return {
        "weekday": (service_weekday + day_shift) % 7,
        "time": f"{minute // 60:02d}:{minute % 60:02d}",
    }


def _public_window(window: dict) -> dict:
    return {
        "start": _slot(window["service_weekday"], window["low"]),
        "median": _slot(window["service_weekday"], window["mid"]),
        "end": _slot(window["service_weekday"], window["high"]),
        "samples": window["samples"],
        "probability": window["probability"],
        "basis": window["basis"],
        "iqr_minutes": window["iqr_minutes"],
        "confidence": window["confidence"],
    }


def _next_window(windows: list[dict], now_local: datetime) -> dict | None:
    best: tuple[datetime, datetime, dict] | None = None
    today = now_local.date()
    for delta in range(-2, 9):
        day = today + timedelta(days=delta)
        for window in windows:
            if window["service_weekday"] != day.weekday():
                continue
            base = datetime.combine(day, time(0), tzinfo=now_local.tzinfo)
            start = base + timedelta(minutes=round(window["low"]))
            end = base + timedelta(minutes=round(window["high"]))
            if end <= now_local:
                continue
            if best is None or start < best[0]:
                best = (start, end, window)
    if best is None:
        return None
    start, end, window = best
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "in_progress": start <= now_local,
        "probability": window["probability"],
        "basis": window["basis"],
        "confidence": window["confidence"],
    }


def build_estimate(
    events: list[tuple[datetime, str]],
    *,
    now: datetime,
    tz: tzinfo,
    schedule_text: str | None,
    params: EstimateParams | None = None,
) -> dict:
    """Arma la estimación para un contenedor.

    events: lista de (fecha-hora con zona, fuente) con fuente "ckan" o
    "crowdsourced". Si no alcanza el historial se cae al turno declarado.
    """
    params = params or EstimateParams()
    now_local = now.astimezone(tz)
    since = now - timedelta(days=params.window_days)
    recent = dedupe_events(
        [(when, source) for when, source in events if since <= when <= now + timedelta(minutes=5)],
        params.dedupe_minutes,
    )
    declared = parse_schedule(schedule_text)
    weeks = max(params.window_days / 7, 1)

    windows: list[dict] = []
    typical = None
    method = "none"
    if len(recent) >= params.min_samples_total:
        windows, typical = _historical_windows(recent, tz, params)
        if windows:
            method = "historical"
    if not windows and declared:
        windows = _declared_windows(declared)
        typical = None
        method = "declared_schedule"

    public = sorted(
        (_public_window(w) for w in windows),
        key=lambda w: (w["start"]["weekday"], w["start"]["time"]),
    )
    return {
        "method": method,
        "disclaimer": DISCLAIMER,
        "generated_at": now_local.isoformat(),
        "window_days": params.window_days,
        "samples": len(recent),
        "sources": dict(Counter(source for _, source in recent)),
        "pickups_per_week": round(len(recent) / weeks, 1),
        "last_pickup_at": recent[-1][0].astimezone(tz).isoformat() if recent else None,
        "typical_window": typical,
        "weekdays": public,
        "next_window": _next_window(windows, now_local),
        "declared_schedule": declared,
    }
