import copy
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from app.core.database import get_conn
from app.core.memory import load_itinerary, save_itinerary, update_plan_json
from app.planning.local_highlights import project_highlights
from tests.test_history_pagination import client, _headers_and_history


def sample():
    return {"destination": "上海", "start_date": "2026-12-10", "end_date": "2026-12-10",
            "days": [{"day": 1, "date": "2026-12-10", "timeline": [
                {"type": "attraction", "name": name, "location": {"lng": 121 + i / 100, "lat": 31},
                 "end_time": f"{10+i:02}:00", "start_time": f"{9+i:02}:00"}
                for i, name in enumerate(["外滩", "街角公园", "豫园", "东方明珠", "人民广场", "普通公园"])
            ]}]}


def test_food_and_checkins_follow_current_day_without_adding_stops():
    plan = sample()
    plan["days"][0]["timeline"] = plan["days"][0]["timeline"][:2]
    before = copy.deepcopy(plan["days"][0]["timeline"])
    project_highlights(plan, {"food_preference": "不吃猪肉"})
    day = plan["days"][0]
    assert day["checkin_spots"] == ["外滩"]
    assert "水晶虾仁" in day["local_foods"]
    assert "南翔小笼馒头" not in day["local_foods"]
    assert day["timeline"] == before


def test_existing_changsha_plan_displays_both_daily_lists_on_reopen(client):
    headers = _headers_and_history(count=0)
    days = [{"day": i, "timeline": [{"type": "attraction", "name": name, "end_time": end}],
             "checkin_spots": [], "local_foods": []}
            for i, (name, end) in enumerate([("五一广场", "11:30"), ("岳麓书院", "10:26")], 1)]
    with get_conn() as conn:
        owner = conn.execute("SELECT id FROM users").fetchone()[0]
        plan_id = save_itinerary(owner, {"destination": "长沙", "days": days}, "长沙两日", conn)
    response = client.get(f"/api/history/{plan_id}", headers=headers)
    assert response.status_code == 200
    reply = response.json()["plan"]["days"]
    assert [day["checkin_spots"] for day in reply] == [["五一广场"], ["岳麓书院"]]
    assert all("臭豆腐" in day["local_foods"] for day in reply)
    assert [day["timeline"][0]["end_time"] for day in reply] == ["11:30", "10:26"]
    with get_conn() as conn:
        assert load_itinerary(plan_id, conn)["plan"]["days"] == days


def test_checkins_use_the_map_name_for_yuyuan():
    plan = sample()
    day = plan["days"][0]
    day["timeline"] = [{"type": "attraction", "name": n} for n in ("上海豫园", "豫园站", "豫园商城")]
    project_highlights(plan, {})
    assert day["checkin_spots"] == ["上海豫园"]


@pytest.mark.parametrize("requirement,excluded", [
    ("无猪肉饮食", "腌笃鲜"), ("不能食用猪肉", "南翔小笼馒头"), ("对麸质敏感", "葱油拌面"),
    ("成分需要核对", "水晶虾仁"),
])
def test_hard_dietary_requirements(requirement, excluded):
    plan = sample()
    project_highlights(plan, {"effective_constraints": [
        {"category": "dietary_requirement", "polarity": "require", "value_text": requirement}
    ]})
    assert excluded not in plan["days"][0]["local_foods"]


def test_identical_undated_legs_keep_independent_progress(client, monkeypatch):
    from app.api import history_routes
    async def lookup(leg, **kwargs):
        return dict(leg, status="verified", duration_minutes=10)
    monkeypatch.setattr(history_routes, "query_transport_leg", lookup)
    headers = _headers_and_history(count=0)
    plan = sample()
    first = plan["days"][0]
    first.pop("date")
    first["timeline"] = first["timeline"][:2]
    plan["days"].append(dict(copy.deepcopy(first), day=2))
    with get_conn() as conn:
        owner = conn.execute("SELECT id FROM users").fetchone()[0]
        plan_id = save_itinerary(owner, plan, "上海两日", conn)
    path = f"/api/history/{plan_id}"
    started = client.post(path + "/transport/start", headers=headers, json={"mode": "continue", "lock_version": 1}).json()
    for expected in (1, 2):
        response = client.post(path + "/transport/next", headers=headers,
                               json={"attempt_id": started["attempt_id"], "lock_version": 1})
        assert response.json()["completed"] == expected
        assert client.get(path, headers=headers).json()["transport_progress"]["completed"] == expected


def test_replan_deduplicates_and_delete_only_removes_selected_version(client):
    from app.api.history_routes import manager
    from app.planning.runtime_worker import PlanningFinalizer, snapshot_to_state
    headers = _headers_and_history(count=0)
    with get_conn() as conn:
        owner = conn.execute("SELECT id FROM users").fetchone()[0]
        plan = sample()
        plan["days"].extend([dict(copy.deepcopy(plan["days"][0]), day=n) for n in (2, 3)])
        plan.update(transport_start={"name": "酒店", "day": 0},
                    transport_end={"name": "车站", "day": 2, "arrival_deadline": "17:00"})
        parent = save_itinerary(owner, plan, "上海三日游", conn)
        child = save_itinerary(owner, sample(), "修改", conn, parent_id=parent)
    path = f"/api/history/{parent}"
    first = client.post(path + "/replan", headers=headers, json={"request_id": "double-click"})
    assert first.status_code == 200, first.text
    second = client.post(path + "/replan", headers=headers, json={"request_id": "double-click"})
    assert first.json()["run_id"] == second.json()["run_id"]
    run = first.json()["run"]
    state = snapshot_to_state(run["request_snapshot"])
    assert state.start_endpoint_day == 0 and state.end_endpoint_day == 2
    assert state.travel_start_endpoint == "酒店" and state.endpoint_arrival_deadline == "17:00"
    state.final_plan = sample()
    state.final_plan["days"][0]["timeline"].reverse()
    finalizer = PlanningFinalizer(manager, None)
    generated = finalizer._persist(run, state)
    assert generated != parent and finalizer._persist(run, state) == generated
    original_day = client.get(path, headers=headers).json()["plan"]["days"][0]
    assert original_day["timeline"][0]["name"] == "外滩"
    variant = client.get(f"/api/history/{generated}", headers=headers).json()
    assert variant["parent_id"] == parent and variant["version"] == 3
    assert client.delete(path, headers=headers).is_success
    assert client.get(path, headers=headers).status_code == 404
    assert client.get(f"/api/history/{child}", headers=headers).is_success


def test_transport_resumes_and_discards_stale_attempt(client, monkeypatch):
    from app.api import history_routes
    calls = []
    async def lookup(leg, **kwargs):
        calls.append(leg["leg_id"])
        return dict(leg, status="verified", duration_minutes=12)
    monkeypatch.setattr(history_routes, "query_transport_leg", lookup)
    headers = _headers_and_history(count=0)
    with get_conn() as conn:
        owner = conn.execute("SELECT id FROM users").fetchone()[0]
        plan_id = save_itinerary(owner, sample(), "上海", conn)
    path = f"/api/history/{plan_id}"
    def start(mode):
        response = client.post(path + "/transport/start", headers=headers,
                               json={"mode": mode, "lock_version": 1})
        assert response.is_success, response.text
        return {k: response.json()[k] for k in ("attempt_id", "lock_version")}
    def advance(token):
        return client.post(path + "/transport/next", headers=headers, json=token)
    a = start("continue")
    for _ in range(2):
        assert advance(a).is_success
    assert client.get(path, headers=headers).json()["transport_progress"]["pending"] == 3
    assert len(calls) == 2
    b = start("continue")
    assert advance(a).status_code == 409
    for _ in range(3):
        assert advance(b).is_success
    assert len(set(calls)) == 5
    c = start("restart")
    assert advance(c).json()["completed"] == 1
    with get_conn() as conn:
        plan = load_itinerary(plan_id, conn)["plan"]
        plan["days"][0]["timeline"].pop(1)
        assert update_plan_json(plan_id, owner, plan, conn, expected_lock_version=1)
    assert advance(c).status_code == 409


@pytest.mark.parametrize("change", ["restart", "delete", "edit"])
def test_late_response_cannot_overwrite_newer_state(client, monkeypatch, change):
    from app.api import history_routes
    import asyncio
    entered, release = Event(), Event()
    async def lookup(leg, **kwargs):
        entered.set()
        await asyncio.to_thread(release.wait, 10)
        return dict(leg, status="verified", duration_minutes=42)
    monkeypatch.setattr(history_routes, "query_transport_leg", lookup)
    headers = _headers_and_history(count=0)
    with get_conn() as conn:
        owner = conn.execute("SELECT id FROM users").fetchone()[0]
        plan_id = save_itinerary(owner, sample(), "上海", conn)
    path = f"/api/history/{plan_id}"
    payload = {"lock_version": 1, "mode": "restart"}
    token = client.post(path + "/transport/start", headers=headers, json=payload).json()["attempt_id"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(client.post, path + "/transport/next", headers=headers,
                              json={"lock_version": 1, "attempt_id": token})
        try:
            assert entered.wait(5)
            if change == "delete":
                stranger = _headers_and_history(count=0)
                assert client.delete(path, headers=stranger).status_code == 403
                assert client.delete(path, headers=headers).is_success
            elif change == "restart":
                assert client.post(path + "/transport/start", headers=headers, json=payload).is_success
            else:
                with get_conn() as conn:
                    new = sample()
                    new["days"][0]["timeline"].reverse()
                    assert update_plan_json(plan_id, owner, new, conn, expected_lock_version=1)
        finally:
            release.set()
        assert running.result().status_code == (404 if change == "delete" else 409)
    current = client.get(path, headers=headers)
    if change == "delete":
        assert current.status_code == 404
    else:
        assert current.json()["transport_progress"]["completed"] == 0


def test_food_shops_only_identify_locatable_hits(monkeypatch):
    import asyncio
    from app.planning import helpers, local_highlights
    from app.providers.amap import poi
    seen = []
    def search(city, key, **kwargs):
        seen.append((city, kwargs["keywords"]))
        return [{"name": "示例店", "location": "121.4,31.2", "address": "示例路1号"},
                {"name": "缺少坐标"}]
    monkeypatch.setattr(helpers, "amap_key", lambda: "offline-fixture")
    monkeypatch.setattr(poi, "search_city_pois", search)
    result = asyncio.run(local_highlights.find_food_shops(dish="生煎", city="上海", area="外滩", meal_time="午餐"))
    assert seen == [("上海", "外滩 生煎")]
    assert len(result["shops"]) == 1
    assert result["shops"][0]["dish_availability"] == "unknown"


def test_replacing_homonymous_poi_removes_guide_credit():
    from app.planning.saved_details import refresh_details
    plan = {"destination": "杭州", "days": [{"day": 1, "timeline": [
        {"type": "attraction", "name": "同名公园", "poi_id": "west"}]}],
        "guide_sources": [{"id": "note", "kind": "user_text", "excerpt": "同名公园适合打卡",
                           "highlights": ["同名公园"]}],
        "guide_matches": [{"source_id": "note", "status": "verified", "clue": "同名公园",
                           "name": "同名公园", "poi_id": "west"}]}
    refresh_details(plan, {})
    assert plan["days"][0]["checkin_spots"] == ["同名公园"]
    plan["days"][0]["timeline"][0]["poi_id"] = "east"
    refresh_details(plan, {})
    assert plan["guide_adoptions"] == [] and plan["days"][0]["checkin_spots"] == []
