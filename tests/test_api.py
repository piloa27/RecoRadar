"""Tests de integración: requieren MongoDB (se saltean si no está disponible)."""
from datetime import datetime, timezone

from app.services.jobs import run_sync

CIRCUIT = "MOCK_DU_RM_CL_01"
WITH_HISTORY = f"{CIRCUIT}-5"
WITHOUT_HISTORY = f"{CIRCUIT}-1"
ADMIN = {"X-Admin-Token": "test-token"}


def test_index_renders_map_and_disclaimer(client):
    response = client.get("/")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'id="map"' in html and "leaflet" in html
    assert "No existe GPS público en tiempo real" in html


def test_indexes_include_2dsphere(database):
    container_indexes = database.containers.index_information()
    assert any(spec["key"] == [("location", "2dsphere")] for spec in container_indexes.values())
    circuit_indexes = database.circuits.index_information()
    assert any(spec["key"] == [("geometry", "2dsphere")] for spec in circuit_indexes.values())


def test_containers_geojson_and_stale_filter(client):
    data = client.get("/api/containers").get_json()
    assert data["type"] == "FeatureCollection"
    # 40 por circuito, menos los 2 inactivos que no están en el feed ni tienen levantes.
    assert data["meta"] == {"count": 228, "truncated": False}
    feature = data["features"][0]
    assert feature["geometry"]["type"] == "Point"
    lon, lat = feature["geometry"]["coordinates"]
    assert -56.3 < lon < -56.0 and -35.0 < lat < -34.8
    assert set(feature["properties"]) == {
        "container_id", "circuit_id", "days_without_pickup", "in_live_feed", "inactive",
    }
    everything = client.get("/api/containers?include_stale=1").get_json()
    assert everything["meta"]["count"] == 240


def test_containers_bbox_uses_geowithin(client):
    one = client.get(f"/api/containers?circuit_id={CIRCUIT}").get_json()["features"][0]
    lon, lat = one["geometry"]["coordinates"]
    bbox = f"{lon - 0.0005},{lat - 0.0005},{lon + 0.0005},{lat + 0.0005}"
    data = client.get(f"/api/containers?bbox={bbox}").get_json()
    ids = [f["properties"]["container_id"] for f in data["features"]]
    assert one["properties"]["container_id"] in ids
    assert 1 <= len(ids) < 10
    assert client.get("/api/containers?bbox=-10,-10,-9,-9").get_json()["meta"]["count"] == 0


def test_containers_filter_by_circuit_and_limit(client):
    data = client.get(f"/api/containers?circuit_id={CIRCUIT}").get_json()
    assert data["meta"]["count"] == 38
    assert {f["properties"]["circuit_id"] for f in data["features"]} == {CIRCUIT}
    limited = client.get("/api/containers?limit=10").get_json()
    assert limited["meta"] == {"count": 10, "truncated": True}


def test_containers_reject_bad_parameters(client):
    for query in ("bbox=1,2,3", "bbox=a,b,c,d", "bbox=-56,-34,-57,-35", "bbox=-60,-40,-50,-30",
                  "circuit_id=%24where", "limit=muchos"):
        response = client.get(f"/api/containers?{query}")
        assert response.status_code == 400, query
        assert "message" in response.get_json()["error"]


def test_circuits_are_polygons_with_counts(client):
    data = client.get("/api/circuits").get_json()
    assert len(data["features"]) == 6
    first = data["features"][0]
    assert first["geometry"]["type"] in ("Polygon", "MultiPolygon")
    assert first["properties"]["circuit_id"] == CIRCUIT
    assert first["properties"]["container_count"] == 38
    assert "Matutino" in first["properties"]["frequency"]
    # $geoIntersects: un bbox lejano no toca ningún circuito.
    assert client.get("/api/circuits?bbox=-56.45,-34.75,-56.40,-34.70").get_json()["features"] == []


def test_zones_geojson_from_the_program_map(client):
    data = client.get("/api/zones").get_json()
    assert data["type"] == "FeatureCollection"
    assert data["meta"]["count"] == 2 and data["meta"]["synced_at"]
    assert data["meta"]["source_url"].startswith("https://montevideo.gub.uy/")
    # Primero el barrio y después el predio, para que este quede dibujado encima.
    barrio, cooperativa = data["features"]
    assert barrio["properties"]["kind"] == "intradomiciliario"
    assert barrio["properties"]["name"] == "Barrio de prueba"
    assert barrio["properties"]["delivered_on"] == "2024-04-09"
    assert barrio["properties"]["mixed_pickup"].startswith("Lunes y jueves")
    assert barrio["geometry"]["type"] == "Polygon"
    assert cooperativa["properties"]["kind"] == "intrapredial"
    assert cooperativa["properties"]["recyclables_pickup"] is None
    assert "source" not in barrio["properties"] and "updated_at" not in barrio["properties"]


def test_zones_follow_the_map_and_survive_a_broken_download(app, database):
    from app.services.ingest import RawDataset, apply_dataset
    from app.services.mock import MOCK_CENTER, build_mock_zones_kml
    from app.services.geo import wgs84_to_utm

    kml = build_mock_zones_kml(*wgs84_to_utm(*MOCK_CENTER))
    try:
        # La IM renombra una zona y saca la otra del mapa.
        changed = kml.replace("Barrio de prueba".encode(), "Barrio renombrado".encode())
        changed = changed.replace("Hogares intraprediales.".encode(), "Otra carpeta".encode())
        summary = apply_dataset(database, app.config, RawDataset(kind="mock", zones_kml=changed))
        assert summary["zones"] == {"saved": 1, "new": 1, "removed": 2, "skipped": 0}
        assert [z["name"] for z in database.zones.find()] == ["Barrio renombrado"]

        # Una respuesta que no es el mapa deja lo guardado como estaba y avisa.
        summary = apply_dataset(database, app.config, RawDataset(kind="mock", zones_kml=b"<html/>"))
        assert "zones" not in summary and "Zonas de Hogares Sustentables" in summary["warnings"][0]
        assert database.zones.count_documents({}) == 1

        # Sin KML (sincronización rápida) las zonas no se tocan.
        summary = apply_dataset(database, app.config, RawDataset(kind="mock"))
        assert "zones" not in summary and database.zones.count_documents({}) == 1
    finally:
        apply_dataset(database, app.config, RawDataset(kind="mock", zones_kml=kml))
    assert database.zones.count_documents({}) == 2


def test_estimate_from_history(client):
    data = client.get(f"/api/containers/{WITH_HISTORY}/estimate").get_json()
    assert data["container"]["circuit_id"] == CIRCUIT
    assert data["container"]["circuit_name"] == "MOCK 01"
    estimate = data["estimate"]
    assert estimate["method"] == "historical"
    assert estimate["samples"] >= 15
    # El circuito mock 01 pasa lunes, miércoles y viernes de mañana.
    assert {w["start"]["weekday"] for w in estimate["weekdays"]} == {0, 2, 4}
    for window in estimate["weekdays"]:
        assert "06:00" <= window["start"]["time"] < window["end"]["time"] <= "14:00"
    assert estimate["next_window"]["start"] < estimate["next_window"]["end"]
    assert "nunca una hora garantizada" in estimate["disclaimer"]


def test_estimate_falls_back_to_declared_schedule(client):
    estimate = client.get(f"/api/containers/{WITHOUT_HISTORY}/estimate").get_json()["estimate"]
    assert estimate["method"] == "declared_schedule"
    assert estimate["samples"] == 0
    assert [w["start"]["time"] for w in estimate["weekdays"]] == ["06:00"] * 3


def test_estimate_unknown_container(client):
    response = client.get("/api/containers/NO_EXISTE-1/estimate")
    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "container_not_found"


def test_report_validation(client):
    assert client.post("/api/reports", data="no json").status_code == 400
    assert client.post("/api/reports", json={"container_id": WITH_HISTORY, "report_type": "otro"}).status_code == 400
    assert client.post("/api/reports", json={"container_id": {"$ne": ""}, "report_type": "full"}).status_code == 400
    assert client.post("/api/reports", json={"container_id": "NO_EXISTE-1", "report_type": "full"}).status_code == 404
    long_note = {"container_id": WITH_HISTORY, "report_type": "full", "note": "x" * 281}
    assert client.post("/api/reports", json=long_note).status_code == 400


def test_report_flow_dedupe_and_rate_limit(client, database):
    database.user_reports.delete_many({})
    container = f"{CIRCUIT}-7"
    before = database.pickup_history.count_documents({"container_id": container})

    created = client.post(
        "/api/reports", json={"container_id": container, "report_type": "passed", "note": "  pasó\nrecién  "}
    )
    assert created.status_code == 201
    assert created.get_json()["status"] == "created"
    stored = database.user_reports.find_one({"container_id": container})
    assert stored["note"] == "pasó recién" and stored["circuit_id"] == CIRCUIT
    assert "ip_hash" in stored and "127.0.0.1" not in str(stored)
    # "Pasó el camión" se suma al historial como dato informado por usuarios.
    assert database.pickup_history.count_documents({"container_id": container, "source": "crowdsourced"}) == 1
    assert database.pickup_history.count_documents({"container_id": container}) == before + 1

    duplicate = client.post("/api/reports", json={"container_id": container, "report_type": "passed"})
    assert duplicate.status_code == 200 and duplicate.get_json()["status"] == "duplicate"
    assert database.user_reports.count_documents({"container_id": container}) == 1

    summary = client.get(f"/api/containers/{container}/estimate").get_json()["reports_last_24h"]
    assert summary == {"passed": 1, "full": 0, "empty": 0}

    # Límite: 5 reportes por origen en la ventana. Ya hay 1; entran 4 más.
    for position in range(10, 14):
        response = client.post(
            "/api/reports", json={"container_id": f"{CIRCUIT}-{position}", "report_type": "full"}
        )
        assert response.status_code == 201
    blocked = client.post("/api/reports", json={"container_id": f"{CIRCUIT}-20", "report_type": "full"})
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"] == "600"
    assert blocked.get_json()["error"]["code"] == "rate_limited"

    database.user_reports.delete_many({})
    database.pickup_history.delete_many({"source": "crowdsourced"})


def test_admin_requires_token(client):
    assert client.post("/admin/sync").status_code == 401
    assert client.post("/admin/sync", headers={"X-Admin-Token": "incorrecto"}).status_code == 401
    assert client.get("/admin/sync/status").status_code == 401
    assert client.post("/admin/sync?mode=raro", headers=ADMIN).status_code == 400


def test_admin_disabled_without_token(app, client):
    original = app.config["ADMIN_TOKEN"]
    app.config["ADMIN_TOKEN"] = ""
    try:
        response = client.post("/admin/sync", headers=ADMIN)
        assert response.status_code == 503
        assert response.get_json()["error"]["code"] == "admin_disabled"
    finally:
        app.config["ADMIN_TOKEN"] = original


def test_admin_sync_mock_and_status(client):
    response = client.post("/admin/sync?mock=1", headers={"Authorization": "Bearer test-token"})
    assert response.status_code == 202
    assert response.get_json()["kind"] == "mock"
    status = client.get("/admin/sync/status", headers=ADMIN).get_json()
    assert status["status"] == "ok" and status["kind"] == "mock"
    assert status["summary"]["containers"]["processed"] == 240


def test_sync_is_idempotent(app, database):
    counts_before = {
        name: database[name].count_documents({}) for name in ("containers", "circuits", "pickup_history")
    }
    fixed_now = database.sync_state.find_one({"_id": "dataset"})["last_sync_at"]
    assert isinstance(fixed_now, datetime) and fixed_now.tzinfo is not None
    summary = run_sync(database, app.config, seed_mock=True)
    counts_after = {
        name: database[name].count_documents({}) for name in ("containers", "circuits", "pickup_history")
    }
    assert summary["containers"]["new"] == 0
    assert counts_after["containers"] == counts_before["containers"] == 240
    assert counts_after["circuits"] == counts_before["circuits"] == 6
    # A lo sumo aparecen levantes simulados entre una corrida y la otra.
    assert 0 <= counts_after["pickup_history"] - counts_before["pickup_history"] <= 12
    assert summary["pickups"]["new"] == counts_after["pickup_history"] - counts_before["pickup_history"]


def test_meta(client):
    meta = client.get("/api/meta").get_json()
    assert meta["dataset"] == "mock"
    assert meta["counts"]["containers"] == 228 and meta["counts"]["containers_stale"] == 12
    assert meta["counts"]["circuits"] == 6
    assert meta["counts"]["zones"] == 2 and meta["zones_synced_at"]
    assert meta["live_feed_at"] and meta["history_snapshot_at"]
    assert datetime.fromisoformat(meta["last_sync_at"]).astimezone(timezone.utc) <= datetime.now(timezone.utc)


def test_geocode_disabled_in_tests_and_unknown_api_route_is_json(client):
    assert client.get("/api/geocode?q=18 de julio").status_code == 404
    response = client.get("/api/no-existe")
    assert response.status_code == 404 and "error" in response.get_json()
