from app.services.geo import (
    convex_hull_geojson,
    in_montevideo,
    polygons_wkt_to_geojson,
    utm_to_wgs84,
    wgs84_to_utm,
)
from app.services.schedule import parse_schedule


def test_utm_21s_to_wgs84_real_container():
    # Coordenadas de un contenedor real del circuito A_DU_RM_CL_109.
    lon, lat = utm_to_wgs84(569167.409189918, 6144930.92890772)
    assert in_montevideo(lon, lat)
    assert abs(lon - (-56.243533)) < 1e-4
    assert abs(lat - (-34.835566)) < 1e-4


def test_roundtrip_is_stable():
    x, y = wgs84_to_utm(-56.1645, -34.9011)
    lon, lat = utm_to_wgs84(x, y)
    assert abs(lon - (-56.1645)) < 1e-5
    assert abs(lat - (-34.9011)) < 1e-5


def test_adjacent_polygons_merge_into_one_closed_ring():
    left = "POLYGON ((573000 6144000, 573100 6144000, 573100 6144100, 573000 6144100, 573000 6144000))"
    right = "POLYGON ((573100 6144000, 573200 6144000, 573200 6144100, 573100 6144100, 573100 6144000))"
    geometry = polygons_wkt_to_geojson([left, right], simplify_m=1.0)
    assert geometry["type"] == "Polygon"
    ring = geometry["coordinates"][0]
    assert ring[0] == ring[-1]
    assert len(ring) == 5  # la simplificación elimina los vértices del borde compartido
    assert all(in_montevideo(lon, lat) for lon, lat in ring)


def test_separate_polygons_become_multipolygon_and_bad_wkt_is_ignored():
    a = "POLYGON ((573000 6144000, 573100 6144000, 573100 6144100, 573000 6144100, 573000 6144000))"
    b = "POLYGON ((574000 6144000, 574100 6144000, 574100 6144100, 574000 6144100, 574000 6144000))"
    geometry = polygons_wkt_to_geojson([a, "esto no es WKT", b])
    assert geometry["type"] == "MultiPolygon"
    assert len(geometry["coordinates"]) == 2
    assert polygons_wkt_to_geojson(["basura"]) is None
    assert convex_hull_geojson(geometry)["type"] == "Polygon"


def test_schedule_list_of_days():
    parsed = parse_schedule(
        "LUNES, MIERCOLES Y VIERNES CON FERIADOS LABORABLES: Matutino (06 a 14 hrs.)   "
    )
    assert parsed["days"] == [0, 2, 4]
    assert (parsed["shift"], parsed["start_hour"], parsed["end_hour"]) == ("Matutino", 6, 14)


def test_schedule_range_wrapping_the_week():
    parsed = parse_schedule("DOMINGOS A VIERNES Y TODOS LOS FERIADOS: Nocturno (22 a 06 hrs.)")
    assert parsed["days"] == [0, 1, 2, 3, 4, 6]  # todos menos sábado
    assert (parsed["start_hour"], parsed["end_hour"]) == (22, 6)


def test_schedule_other_real_variants():
    assert parse_schedule("LUNES A SABADOS CON FERIADO LABORABLE: Vespertino (14 a 22 hrs.)")["days"] == [0, 1, 2, 3, 4, 5]
    assert parse_schedule("DOMINGOS Y DOMINGOS FERIADOS: Matutino (06 a 14 hrs.)")["days"] == [6]
    assert parse_schedule("MARTES JUEVES Y SABADOS CON FERIADOS LABORABLES: Nocturno (22 a 06 hrs.)")["days"] == [1, 3, 5]
    assert parse_schedule("DOMINGOS, MIÉRCOLES Y VIERNES: Vespertino (14 a 22 hrs.)")["days"] == [2, 4, 6]


def test_schedule_unparseable():
    assert parse_schedule(None) is None
    assert parse_schedule("   ") is None
    assert parse_schedule("A coordinar con el municipio") is None
