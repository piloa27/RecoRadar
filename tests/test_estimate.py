from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.services.estimate import (
    EstimateParams,
    build_estimate,
    dedupe_events,
    find_day_cut,
    percentile,
)

TZ = ZoneInfo("America/Montevideo")
# Miércoles 30/12/2026 12:00 en Montevideo.
NOW = datetime(2026, 12, 30, 12, 0, tzinfo=TZ).astimezone(timezone.utc)
MATUTINO = "LUNES, MIERCOLES Y VIERNES CON FERIADOS LABORABLES: Matutino (06 a 14 hrs.)"
NOCTURNO = "DOMINGOS A VIERNES Y TODOS LOS FERIADOS: Nocturno (22 a 06 hrs.)"


def local(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=TZ).astimezone(timezone.utc)


def weekly(start, weeks, offsets_min):
    """Un levante por semana hacia atrás desde `start`, con desvíos en minutos."""
    return [
        (start - timedelta(weeks=i) + timedelta(minutes=offsets_min[i % len(offsets_min)]), "ckan")
        for i in range(weeks)
    ]


def test_percentile_interpolates():
    assert percentile([10, 20, 30, 40], 0.5) == 25
    assert percentile([10, 20, 30, 40], 0.25) == 17.5
    assert percentile([7], 0.75) == 7


def test_day_cut_falls_in_the_largest_gap():
    # Levantes nocturnos entre 23:00 y 01:00: el corte queda cerca del mediodía.
    cut = find_day_cut([23 * 60, 23 * 60 + 30, 10, 60])
    assert 11 * 60 <= cut <= 13 * 60


def test_dedupe_prefers_official_record():
    base = local(2026, 12, 28, 9, 0)
    kept = dedupe_events([(base, "crowdsourced"), (base + timedelta(minutes=20), "ckan")], 60)
    assert kept == [(base + timedelta(minutes=20), "ckan")]


def test_historical_window_per_weekday():
    # Todos los lunes alrededor de las 09:00.
    events = weekly(local(2026, 12, 28, 9, 0), 8, [-20, -10, 0, 10, 20, 5, -5, 15])
    result = build_estimate(events, now=NOW, tz=TZ, schedule_text=MATUTINO)
    assert result["method"] == "historical"
    assert result["samples"] == 8
    assert len(result["weekdays"]) == 1
    window = result["weekdays"][0]
    assert window["start"]["weekday"] == 0 and window["end"]["weekday"] == 0
    assert "08:4" <= window["start"]["time"] <= "09:00"
    assert "09:00" <= window["end"]["time"] <= "09:20"
    assert window["probability"] == 1.0
    assert window["confidence"] == "alta"
    # Hoy es miércoles: la próxima franja es el lunes 4 de enero.
    assert result["next_window"]["start"].startswith("2027-01-04T08:")
    assert result["next_window"]["in_progress"] is False


def test_window_is_never_a_single_instant():
    events = weekly(local(2026, 12, 28, 9, 0), 8, [0])  # siempre exactamente 09:00
    window = build_estimate(events, now=NOW, tz=TZ, schedule_text=None)["weekdays"][0]
    assert window["start"]["time"] == "08:45"
    assert window["end"]["time"] == "09:15"


def test_night_shift_across_midnight_stays_together():
    # Turno del lunes a la noche: a veces 23:40 del lunes, a veces 00:20 del martes.
    monday_night = local(2026, 12, 28, 23, 40)
    events = weekly(monday_night, 8, [0, 40, 10, 50, 20, 30, 0, 40])
    result = build_estimate(events, now=NOW, tz=TZ, schedule_text=NOCTURNO)
    assert result["method"] == "historical"
    assert len(result["weekdays"]) == 1, "no debe partirse en lunes y martes"
    window = result["weekdays"][0]
    assert window["samples"] == 8
    assert window["start"]["weekday"] == 0 and window["start"]["time"] >= "23:40"
    assert window["end"]["weekday"] == 1 and window["end"]["time"] <= "00:30"
    assert window["iqr_minutes"] < 60


def test_falls_back_to_declared_schedule_without_history():
    result = build_estimate([], now=NOW, tz=TZ, schedule_text=MATUTINO)
    assert result["method"] == "declared_schedule"
    assert [w["start"]["weekday"] for w in result["weekdays"]] == [0, 2, 4]
    assert all(w["start"]["time"] == "06:00" and w["end"]["time"] == "14:00" for w in result["weekdays"])
    assert all(w["confidence"] == "baja" for w in result["weekdays"])
    # Miércoles 12:00: el turno de 06 a 14 está en curso.
    assert result["next_window"]["in_progress"] is True
    assert result["next_window"]["start"].startswith("2026-12-30T06:00")


def test_declared_night_shift_ends_next_day():
    result = build_estimate([], now=NOW, tz=TZ, schedule_text=NOCTURNO)
    monday = next(w for w in result["weekdays"] if w["start"]["weekday"] == 0)
    assert monday["start"]["time"] == "22:00"
    assert monday["end"] == {"weekday": 1, "time": "06:00"}
    assert result["next_window"]["start"].startswith("2026-12-30T22:00")


def test_no_data_at_all():
    result = build_estimate([], now=NOW, tz=TZ, schedule_text=None)
    assert result["method"] == "none"
    assert result["weekdays"] == [] and result["next_window"] is None
    assert "GPS" in result["disclaimer"]


def test_events_outside_window_are_ignored():
    old = weekly(local(2026, 9, 7, 9, 0), 6, [0])
    result = build_estimate(old, now=NOW, tz=TZ, schedule_text=None, params=EstimateParams(window_days=28))
    assert result["samples"] == 0 and result["method"] == "none"


def test_sparse_weekday_uses_pooled_window_with_lower_confidence():
    events = weekly(local(2026, 12, 28, 9, 0), 6, [-10, 0, 10])  # lunes: 6 muestras
    events += weekly(local(2026, 12, 24, 9, 30), 2, [0])  # jueves: solo 2
    result = build_estimate(events, now=NOW, tz=TZ, schedule_text=None)
    by_day = {w["start"]["weekday"]: w for w in result["weekdays"]}
    assert by_day[0]["basis"] == "weekday"
    assert by_day[3]["basis"] == "all_days"
    assert by_day[3]["confidence"] != "alta"
