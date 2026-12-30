"""Interpreta el turno declarado por la IM para un circuito.

Ejemplos reales del campo TURNO_HORARIO:
    LUNES, MIERCOLES Y VIERNES CON FERIADOS LABORABLES: Matutino (06 a 14 hrs.)
    DOMINGOS A VIERNES Y TODOS LOS FERIADOS: Nocturno (22 a 06 hrs.)
    DOMINGOS Y DOMINGOS FERIADOS: Matutino (06 a 14 hrs.)
"""
from __future__ import annotations

import re
import unicodedata

# 0 = lunes ... 6 = domingo (igual que datetime.weekday()).
_DAYS = {
    "LUNES": 0,
    "MARTES": 1,
    "MIERCOLES": 2,
    "JUEVES": 3,
    "VIERNES": 4,
    "SABADO": 5,
    "SABADOS": 5,
    "DOMINGO": 6,
    "DOMINGOS": 6,
}
_DAY_PATTERN = r"LUNES|MARTES|MIERCOLES|JUEVES|VIERNES|SABADOS?|DOMINGOS?"
_RANGE_RE = re.compile(rf"\b({_DAY_PATTERN})\s+A\s+({_DAY_PATTERN})\b")
_DAY_RE = re.compile(rf"\b({_DAY_PATTERN})\b")
_SHIFT_RE = re.compile(r"([A-Za-zÁÉÍÓÚáéíóú]+)\s*\(\s*(\d{1,2})\s*a\s*(\d{1,2})\s*hrs", re.IGNORECASE)


def _normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.upper())
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def parse_schedule(text: str | None) -> dict | None:
    """Devuelve días y turno declarados, o None si el texto no se entiende.

    Para el turno nocturno (22 a 06) el día nombrado es el de inicio del turno.
    Se verificó contra el historial de levantes: los circuitos "domingos a
    viernes" casi no registran levantes en la noche del sábado.
    """
    if not text or not text.strip():
        return None
    raw = " ".join(text.split())
    days_part, _, shift_part = raw.partition(":")
    normalized = _normalize(days_part)

    range_match = _RANGE_RE.search(normalized)
    if range_match:
        start, end = _DAYS[range_match.group(1)], _DAYS[range_match.group(2)]
        days = [(start + i) % 7 for i in range(((end - start) % 7) + 1)]
    else:
        days = sorted({_DAYS[name] for name in _DAY_RE.findall(normalized)})
    if not days:
        return None

    shift_match = _SHIFT_RE.search(shift_part or raw)
    if not shift_match:
        return None
    start_hour, end_hour = int(shift_match.group(2)), int(shift_match.group(3))
    if not (0 <= start_hour <= 23 and 0 <= end_hour <= 24):
        return None

    return {
        "raw": raw,
        "days": sorted(days),
        "shift": shift_match.group(1).capitalize(),
        "start_hour": start_hour,
        "end_hour": end_hour % 24,
    }
