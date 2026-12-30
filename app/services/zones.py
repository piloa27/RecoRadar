"""Zonas del programa Hogares Sustentables de la Intendencia de Montevideo.

En esas zonas la IM entrega contenedores para usar dentro de cada casa
("intradomiciliarios") o dentro del predio de una cooperativa, complejo o
edificio ("intraprediales") y retira los contenedores de la calle. Explican
buena parte de los huecos sin contenedores del mapa.

La IM NO publica estas zonas en el CKAN: las mantiene a mano en un mapa de
Google My Maps, que se puede bajar como KML. Por eso el formato es frágil:
los nombres de los campos traen espacios de más, hay carpetas casi repetidas
("Hogares intraprediales" y "Hogares intraprediales.") y varios valores son
texto libre ("340 (entre las 5 zonas)"). Se guarda lo que se puede leer y el
resto se deja como texto.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
import xml.etree.ElementTree as ET

from .geo import in_montevideo, lonlat_polygons_to_geojson

KML_NS = "{http://www.opengis.net/kml/2.2}"
KIND_INTRADOMICILIARIO = "intradomiciliario"
KIND_INTRAPREDIAL = "intrapredial"
MAX_TEXT_LENGTH = 600

# Campo del mapa (sin tildes, en minúsculas) -> campo guardado.
_FIELDS = {
    "hogares": "households",
    "contenedores retirados de la via publica": "removed_containers",
    "equipamiento entregado": "equipment",
    "recoleccion de materiales reciclables": "recyclables_pickup",
    "recoleccion de residuos mezclados": "mixed_pickup",
    "direccion": "address",
    "limitantes del area comprendida": "boundaries",
    "islas para disponer materiales reciclables en la via publica": "recycling_points",
}
# Campos que son listas: conservan un ítem por línea. En el resto, un salto de
# línea es solo cómo quedó escrito en el mapa ("a partir de\nlas 7 h.").
_LIST_FIELDS = {"equipment", "recycling_points"}
_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_BULLET_RE = re.compile(r"^[-*•·]+\s*")


def _key(text: str | None) -> str:
    """Nombre de campo o de carpeta sin tildes, en minúsculas y sin espacios de más."""
    plain = unicodedata.normalize("NFKD", text or "")
    plain = "".join(ch for ch in plain if not unicodedata.combining(ch))
    return " ".join(plain.lower().split()).rstrip(".")


def _clean(text: str | None, keep_lines: bool = False) -> str | None:
    """Texto libre del mapa: sin etiquetas, viñetas ni espacios raros, y acotado."""
    if not text:
        return None
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]{0,200}>", " ", text)
    lines = []
    for line in text.splitlines():
        line = " ".join(line.replace("\xa0", " ").split())
        if _BULLET_RE.match(line):
            keep_lines = True  # venía como lista con viñetas
            line = _BULLET_RE.sub("", line)
        if line and line != "-":
            lines.append(line)
    cleaned = ("\n" if keep_lines else " ").join(lines)
    if not cleaned:
        return None
    if len(cleaned) > MAX_TEXT_LENGTH:
        cleaned = cleaned[: MAX_TEXT_LENGTH - 1].rstrip() + "…"
    return cleaned


def _iso_date(text: str | None) -> str | None:
    """'09/04/2024' -> '2024-04-09'. Otros formatos no se adivinan."""
    match = _DATE_RE.match((text or "").strip())
    if not match:
        return None
    day, month, year = (int(group) for group in match.groups())
    if not (1 <= day <= 31 and 1 <= month <= 12 and 2000 <= year <= 2100):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def _ring(element: ET.Element | None) -> list[tuple[float, float]]:
    """Coordenadas KML ("lon,lat,alt" separadas por espacios) como pares (lon, lat)."""
    points: list[tuple[float, float]] = []
    if element is None or not element.text:
        return points
    for chunk in element.text.split():
        parts = chunk.split(",")
        try:
            points.append((float(parts[0]), float(parts[1])))
        except (IndexError, ValueError):
            continue
    return points


def _placemark_polygons(placemark: ET.Element) -> list[tuple[list, list]]:
    polygons = []
    for polygon in placemark.iter(f"{KML_NS}Polygon"):
        exterior = _ring(
            polygon.find(f"{KML_NS}outerBoundaryIs/{KML_NS}LinearRing/{KML_NS}coordinates")
        )
        if len(exterior) < 4:  # un anillo cerrado tiene al menos 4 puntos
            continue
        holes = [
            ring
            for ring in (
                _ring(inner.find(f"{KML_NS}LinearRing/{KML_NS}coordinates"))
                for inner in polygon.iter(f"{KML_NS}innerBoundaryIs")
            )
            if len(ring) >= 4
        ]
        polygons.append((exterior, holes))
    return polygons


def _kind_for_folder(name: str | None) -> str | None:
    key = _key(name)
    if not key.startswith("hogares"):
        return None  # límites de municipios, islas de reciclables, etc.
    if "intradomiciliario" in key:
        return KIND_INTRADOMICILIARIO
    if "intrapredial" in key:
        return KIND_INTRAPREDIAL
    return None


def parse_zones_kml(data: bytes, simplify_m: float = 3.0) -> tuple[list[dict], int]:
    """Lee el KML del mapa del programa.

    Devuelve (zonas, descartadas). Lanza ValueError si el archivo no es un KML
    utilizable o si no trae ninguna zona, para no vaciar lo ya guardado.
    """
    # Un KML legítimo no declara DTD ni entidades: se rechaza antes de parsear.
    head = data[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in head:
        raise ValueError("El KML de zonas declara un DTD: no se procesa")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"El KML de zonas no se pudo leer: {exc}") from exc

    zones: list[dict] = []
    seen: set[str] = set()
    skipped = 0
    for folder in root.iter(f"{KML_NS}Folder"):
        kind = _kind_for_folder(folder.findtext(f"{KML_NS}name"))
        if kind is None:
            continue
        for placemark in folder.findall(f"{KML_NS}Placemark"):
            polygons = _placemark_polygons(placemark)
            geometry = lonlat_polygons_to_geojson(polygons, simplify_m) if polygons else None
            first = polygons[0][0][0] if polygons else None
            if geometry is None or first is None or not in_montevideo(*first):
                skipped += 1
                continue

            zone: dict = {
                "name": (_clean(placemark.findtext(f"{KML_NS}name")) or "Sin nombre")[:160],
                "kind": kind,
                "geometry": geometry,
            }
            extended = placemark.find(f"{KML_NS}ExtendedData")
            for item in extended if extended is not None else ():
                value = item.findtext(f"{KML_NS}value")
                key = _key(item.get("name"))
                if key == "fecha de entrega":
                    zone["delivered_on"] = _iso_date(value)
                elif key in _FIELDS and not zone.get(_FIELDS[key]):
                    field = _FIELDS[key]
                    zone[field] = _clean(value, keep_lines=field in _LIST_FIELDS)
            for field in ("delivered_on", *_FIELDS.values()):
                zone.setdefault(field, None)

            # El mapa no trae un identificador estable: se arma con lo que
            # distingue a una zona. Si la IM la renombra, entra como nueva y la
            # anterior se borra en esa misma sincronización.
            seed = f"{kind}|{zone['name']}|{first[0]:.5f},{first[1]:.5f}"
            zone_id = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]
            if zone_id in seen:
                skipped += 1
                continue
            seen.add(zone_id)
            zone["zone_id"] = zone_id
            zones.append(zone)

    if not zones:
        raise ValueError("El KML no trae ninguna zona de Hogares Sustentables")
    return zones, skipped
