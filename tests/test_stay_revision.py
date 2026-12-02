import asyncio
from datetime import date
from unittest.mock import AsyncMock

from app.api import history_routes
from app.core.database import get_conn, init_db
from app.core.memory import load_itinerary, save_itinerary
from app.planning import graph, helpers, revision, transport
from app.planning.saved_details import refresh_details
from app.planning.schemas import TravelPlanState
from app.providers.amap import poi


def test_legacy_stay_moves_out_of_the_heading_and_drives_each_days_transport():
    hotel = {"type": "attraction", "name": "坡子街民宿", "id": "stay", "location": {"lng": 113, "lat": 28}}
    spot = {"type": "attraction", "name": "五一广场", "location": {"lng": 113.01, "lat": 28}}
    plan = {"destination": "长沙", "days": [
        {"day": 1, "theme": "【天气】晴｜【住宿】坡子街民宿｜老街漫步", "timeline": [hotel, spot]},
        {"day": 2, "theme": "登山", "timeline": [spot]},
    ]}
    refresh_details(plan, {})
    assert plan["hotel_location"]["poi_id"] == "stay" and plan["hotel_suggested"]
    assert [day["theme"] for day in plan["days"]] == ["老街漫步", "登山"]
    for day in plan["days"]:
        leg, = day["transport_legs"]
        assert leg["lodging_connection"] and (leg["from_name"], leg["to_name"]) == ("坡子街民宿", "五一广场")
        assert day["food_budgets"]["长沙米粉"].endswith("元/碗")
    plan.update(hotel="", hotel_location=None)
    refresh_details(plan, {})
    assert not plan["hotel"] and not plan["days"][1]["transport_legs"]


def test_details_revision_queries_providers_and_preserves_the_sightseeing_route(monkeypatch):
    day = {"day": 1, "date": "2026-12-06", "theme": "逛老街", "timeline": [
        {"type": "attraction", "name": "老街", "start_time": "10:00", "location": {"lng": 113, "lat": 28}}]}
    state = TravelPlanState(query="长沙", destination="长沙", travel_start_date=date(2026,12,6),
        travel_end_date=date(2026,12,6), days=1, revision_base_plan={"days":[day], "destination":"长沙"},
        revision_user_message="补天气和住宿，住民宿")
    monkeypatch.setattr(revision, "build_structured_llm", lambda *args, **kwargs: None)
    monkeypatch.setattr(revision, "ainvoke_structured", AsyncMock(return_value=revision.RevisionSearchIntent(
        details_only=True, lodging_query="民宿", refresh_weather=True)))
    monkeypatch.setattr(helpers, "amap_key", lambda: "test")
    monkeypatch.setattr(helpers, "fetch_weather_for_dates_async", AsyncMock(return_value=([], "超出天气预报范围")))
    monkeypatch.setattr(poi, "search_attraction_pois_async", AsyncMock(return_value=[
        {"name":"坡子街民宿", "location":"112.99,28", "id":"stay", "address":"坡子街"}]))
    async def query(leg, **kwargs):
        return {**leg, "mode": "walking", "status": "verified", "duration_minutes": 9}
    monkeypatch.setattr(transport, "query_transport_leg", query)
    result = asyncio.run(graph.build_runtime_revision_graph().ainvoke(state))
    plan = result["final_plan"]
    assert plan["hotel"] == "坡子街民宿" and plan["hotel_location"]["address"] == "坡子街"
    assert not plan["weather_forecast"] and "超出" in plan["weather_note"]
    assert plan["days"][0]["theme"] == day["theme"] and plan["days"][0]["timeline"] == day["timeline"]
    leg, = plan["days"][0]["transport_legs"]
    assert leg["duration_minutes"] == 9 and leg["from_name"] == plan["hotel"]


def test_refresh_button_persists_a_partial_forecast_against_the_correct_day(tmp_path, monkeypatch):
    db = tmp_path / "weather.db"
    init_db(db)
    with get_conn(db) as c:
        c.execute("INSERT INTO users(id,username,password_hash,created_at) VALUES('u','u','hash','2026-12-01')")
        plan_id = save_itinerary("u", {"destination":"长沙", "start_date":"2026-12-06", "end_date":"2026-12-07",
            "days":[{"day":1, "timeline":[]}, {"day":2, "timeline":[]}], "notes":"保留备注"}, "长沙", c)
    monkeypatch.setattr(history_routes, "get_conn", lambda: get_conn(db))
    monkeypatch.setattr(history_routes, "decode_token", lambda _: "u")
    monkeypatch.setattr(helpers, "amap_key", lambda: "test")
    row = {"date":"2026-12-07", "day_weather":"小雨", "night_temp":0}
    monkeypatch.setattr(helpers, "fetch_weather_for_dates_async", AsyncMock(return_value=([row], "部分日期超出预报范围")))
    plan = asyncio.run(history_routes.refresh_weather(plan_id, "Bearer test"))["plan"]
    assert helpers.weather_by_trip_day(plan["weather_forecast"], date(2026,12,6)) == {2:row}
    with get_conn(db) as c:
        stored = load_itinerary(plan_id, c)["plan"]
        assert stored["weather_forecast"] == [row] and stored["notes"] == "保留备注"


def test_short_lodging_walk_is_only_an_alternative_when_transit_is_required(monkeypatch):
    async def request(path, params, budget):
        return ({"status":"1", "route":{"paths":[{"duration":"300","distance":"350"}]}}
                if path.endswith("walking") else {"status":"1", "route":{"transits":[]}})
    monkeypatch.setattr(transport, "_request", request)
    monkeypatch.setattr(transport, "amap_key", lambda: "test")
    answer = asyncio.run(transport.query_transport_leg({"city":"长沙", "strict_transport":True, "preference":"transit",
        "lodging_connection":True, "from_location":{"lng":113,"lat":28}, "to_location":{"lng":113.003,"lat":28}}))
    assert answer["status"] == "unavailable" and answer["walking_alternative_minutes"] == 5
    assert not answer.get("duration_minutes") and not answer.get("mode")
