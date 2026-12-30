"""Reproyección SIRGAS2000 / UTM 21S -> WGS84 y armado de geometrías GeoJSON.

Los datasets de contenedores y circuitos de la IM vienen en EPSG:31981.
MongoDB (2dsphere) y Leaflet trabajan en WGS84 (EPSG:4326); GeoJSON usa el
orden [lon, lat] y Leaflet [lat, lon].
"""
from __future__ import annotations

from functools import lru_cache

import numpy as np
import shapely
from pyproj import Transformer
from shapely import wkt
from shapely.geometry import MultiPolygon, Polygon, mapping, shape
from shapely.geometry.polygon import orient
from shapely.ops import unary_union
from shapely.validation import make_valid

SOURCE_CRS = "EPSG:31981"  # SIRGAS 2000 / UTM zona 21S
TARGET_CRS = "EPSG:4326"  # WGS84
COORD_DECIMALS = 6  # ~10 cm

# Caja amplia del departamento: descarta coordenadas vacías o corruptas.
MONTEVIDEO_BOUNDS = (-56.60, -35.05, -55.80, -34.60)


@lru_cache(maxsize=1)
def _to_wgs84() -> Transformer:
    return Transformer.from_crs(SOURCE_CRS, TARGET_CRS, always_xy=True)


@lru_cache(maxsize=1)
def _to_utm() -> Transformer:
    return Transformer.from_crs(TARGET_CRS, SOURCE_CRS, always_xy=True)


def utm_to_wgs84(x: float, y: float) -> tuple[float, float]:
    """Devuelve (lon, lat) en WGS84."""
    lon, lat = _to_wgs84().transform(x, y)
    return round(lon, COORD_DECIMALS), round(lat, COORD_DECIMALS)


def wgs84_to_utm(lon: float, lat: float) -> tuple[float, float]:
    """Devuelve (x, y) en UTM 21S. Se usa para generar datos de prueba."""
    return _to_utm().transform(lon, lat)


def in_montevideo(lon: float, lat: float) -> bool:
    min_lon, min_lat, max_lon, max_lat = MONTEVIDEO_BOUNDS
    return min_lon <= lon <= max_lon and min_lat <= lat <= max_lat


def point_geojson(lon: float, lat: float) -> dict:
    return {
        "type": "Point",
        "coordinates": [round(lon, COORD_DECIMALS), round(lat, COORD_DECIMALS)],
    }


def bbox_polygon(min_lon: float, min_lat: float, max_lon: float, max_lat: float) -> dict:
    return {
        "type": "Polygon",
        "coordinates": [
            [
                [min_lon, min_lat],
                [max_lon, min_lat],
                [max_lon, max_lat],
                [min_lon, max_lat],
                [min_lon, min_lat],
            ]
        ],
    }


def _polygons(geom) -> list[Polygon]:
    if geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    if hasattr(geom, "geoms"):
        found: list[Polygon] = []
        for part in geom.geoms:
            found.extend(_polygons(part))
        return found
    return []


def _clean_ring(ring) -> list[list[float]] | None:
    """Redondea y elimina vértices consecutivos repetidos (MongoDB los rechaza)."""
    cleaned: list[list[float]] = []
    for x, y, *_ in ring:
        point = [round(x, COORD_DECIMALS), round(y, COORD_DECIMALS)]
        if not cleaned or cleaned[-1] != point:
            cleaned.append(point)
    if len(cleaned) > 1 and cleaned[0] == cleaned[-1]:
        cleaned.pop()
    if len(cleaned) < 3:
        return None
    cleaned.append(list(cleaned[0]))
    return cleaned


def _polygon_coords(polygon: Polygon) -> list | None:
    exterior = _clean_ring(polygon.exterior.coords)
    if exterior is None:
        return None
    rings = [exterior]
    for interior in polygon.interiors:
        ring = _clean_ring(interior.coords)
        if ring is not None:
            rings.append(ring)
    return rings


def _geojson_from_polygons(polygons: list[Polygon]) -> dict | None:
    coords = [c for c in (_polygon_coords(p) for p in polygons) if c is not None]
    if not coords:
        return None
    if len(coords) == 1:
        return {"type": "Polygon", "coordinates": coords[0]}
    return {"type": "MultiPolygon", "coordinates": coords}


def polygons_wkt_to_geojson(wkts: list[str], simplify_m: float = 3.0) -> dict | None:
    """Une los polígonos WKT (UTM 21S) de un circuito y los pasa a GeoJSON WGS84.

    La simplificación se hace en metros, antes de reproyectar.
    """
    polygons: list[Polygon] = []
    for text in wkts:
        try:
            geom = wkt.loads(text)
        except Exception:
            continue
        if geom.is_empty:
            continue
        if not geom.is_valid:
            geom = make_valid(geom)
        polygons.extend(_polygons(geom))
    return _merge_utm_to_geojson(polygons, simplify_m)


def lonlat_polygons_to_geojson(
    polygons: list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]],
    simplify_m: float = 3.0,
) -> dict | None:
    """Une polígonos dados en WGS84 como (anillo exterior, huecos) y los normaliza.

    Sirve para fuentes que ya vienen en lon/lat (por ejemplo un KML): se pasan a
    UTM para simplificar en metros y salen con las mismas garantías que los
    circuitos (válidos, orientados y sin vértices repetidos).
    """
    transformer = _to_utm()

    def project(coords: np.ndarray) -> np.ndarray:
        x, y = transformer.transform(coords[:, 0], coords[:, 1])
        return np.column_stack([x, y])

    in_utm: list[Polygon] = []
    for exterior, holes in polygons:
        try:
            geom = shapely.transform(Polygon(exterior, holes), project)
        except Exception:
            continue
        if geom.is_empty:
            continue
        if not geom.is_valid:
            geom = make_valid(geom)
        in_utm.extend(_polygons(geom))
    return _merge_utm_to_geojson(in_utm, simplify_m)


def _merge_utm_to_geojson(polygons: list[Polygon], simplify_m: float) -> dict | None:
    if not polygons:
        return None

    merged = unary_union(polygons)
    if simplify_m > 0:
        merged = merged.simplify(simplify_m, preserve_topology=True)
    if not merged.is_valid:
        merged = make_valid(merged)

    parts = [p for p in _polygons(merged) if p.area > 1.0]  # descarta astillas < 1 m²
    if not parts:
        return None

    transformer = _to_wgs84()

    def project(coords: np.ndarray) -> np.ndarray:
        lon, lat = transformer.transform(coords[:, 0], coords[:, 1])
        return np.column_stack([lon, lat])

    projected = [orient(shapely.transform(p, project), sign=1.0) for p in parts]
    return _geojson_from_polygons(projected)


def convex_hull_geojson(geometry: dict) -> dict | None:
    """Plan B cuando MongoDB rechaza una geometría: su envolvente convexa."""
    hull = shape(geometry).convex_hull
    if not isinstance(hull, (Polygon, MultiPolygon)):
        return None
    return _geojson_from_polygons([orient(p, sign=1.0) for p in _polygons(hull)])
