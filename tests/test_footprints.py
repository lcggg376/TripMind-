import pytest
from fastapi.testclient import TestClient

from app.core.database import configure_database, get_conn, get_db_path, init_db


@pytest.fixture
def client(tmp_path, monkeypatch):
    from app.main import app

    previous = get_db_path()
    configure_database(tmp_path / "app.db")
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    try:
        init_db()
        with TestClient(app) as session:
            yield session
    finally:
        configure_database(previous)


def register(client, name):
    credentials = {"username": name, "password": "footprint-test-pass"}
    assert client.post("/api/auth/register", json=credentials).is_success
    token = client.post("/api/auth/login", json=credentials).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_manual_city_lights_its_province_until_last_source_is_removed(client):
    owner = register(client, "traveler")
    other = register(client, "other-traveler")
    url = "/api/footprints"
    assert client.get(url).status_code == 401
    assert client.put(f"{url}/430000", headers=owner).status_code == 422
    for city, verb, expected in [
        ("430100", "put", ["430100"]),
        ("430100", "put", ["430100"]),
        ("430200", "put", ["430100", "430200"]),
        ("430100", "delete", ["430200"]),
        ("430200", "delete", []),
    ]:
        response = client.request(verb, f"{url}/{city}", headers=owner)
        assert response.is_success
        init_db()
        state = client.get(url, headers=owner).json()
        assert state["city_ids"] == expected
        assert state["recorded_trip_count"] == 0
        assert state["province_ids"] == (["430000"] if expected else [])
        assert client.get(url, headers=other).json()["city_ids"] == []
        assert client.get("/api/profile", headers=owner).json()["footprint_city_count"] == len(expected)


def test_no_model_key_rejects_ai_submission_before_creating_a_run(client):
    headers = register(client, "planner")
    conversation = client.post("/api/conversations", headers=headers, json={"title": "长沙"}).json()
    response = client.post(f"/api/conversations/{conversation['id']}/messages",
                           headers=headers, json={"content": "去长沙"})
    assert response.status_code == 503
    assert "DEEPSEEK_API_KEY" in response.json()["detail"]
    assert client.get("/api/runs", headers=headers).json() == []
    assert client.post("/api/planning-briefs/example/memory/refresh", headers=headers).status_code == 503
    assert client.get(f"/api/conversations/{conversation['id']}/messages", headers=headers).is_success


def test_map_catalog_matches_every_selectable_region(client):
    assets = "/assets/footprints/"
    catalog = client.get(assets + "catalog.json").json()
    cities = catalog["cities"]
    assert set(catalog["frames"]) == {"national", *catalog["provinces"]}
    assert {layer for layer, frame in catalog["frames"].items() if "inset" in frame} == {"national", "460000"}
    for city in cities.values():
        for projection in ("local", "national"):
            x, y = city[projection]
            assert 0 <= x <= 1000 and 0 <= y <= 660
    assert set(client.get(assets + "national.json").json()) == set(catalog["provinces"])
    for province in catalog["provinces"]:
        paths = client.get(assets + province + ".json").json()
        assert paths and all(path.startswith("M") and path.endswith("Z") for path in paths.values())
        assert set(paths) == {code for code, city in cities.items() if city["province"] == province}
    for code, name, province in [("430100", "长沙市", "430000"), ("430200", "株洲市", "430000"),
                                 ("110000", "北京市", "110000"), ("513200", "阿坝藏族羌族自治州", "510000"),
                                 ("tw-63000", "台北市", "710000")]:
        assert (cities[code]["name"], cities[code]["province"]) == (name, province)


def test_existing_plan_survives_repeat_initialization_without_lighting_a_city(client):
    from app.core.memory import save_itinerary

    owner = register(client, "existing-traveler")
    with get_conn() as conn:
        # Reproduce the pre-footprints schema in this fixture's disposable database.
        conn.execute("DROP TABLE manual_city_footprints")
        user_id = conn.execute("SELECT id FROM users WHERE username=?", ("existing-traveler",)).fetchone()[0]
        plan_id = save_itinerary(user_id, {"destination": "长沙", "days": []}, "长沙计划", conn)
    init_db()
    init_db()
    assert client.get("/api/history/" + plan_id, headers=owner).is_success
    assert client.get("/api/footprints", headers=owner).json() == {
        "city_ids": [], "province_ids": [], "recorded_trip_count": 0,
    }
    assert client.get("/api/profile", headers=owner).json()["trip_count"] == 1
