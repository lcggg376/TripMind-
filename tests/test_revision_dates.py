import asyncio
from datetime import date
from typing import TypedDict
from unittest.mock import AsyncMock

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from app.chat.service import ChatService
from app.core.database import get_conn, init_db
from app.core.memory import load_itinerary, save_itinerary
from app.planning import graph, helpers, revision
from app.planning import runtime_worker
from app.planning.revision_dates import TripDateChange, check_saved_calendar, date_only_request, resolve_dates
from app.planning.schemas import TravelPlanState
from app.runtime.manager import RunManager
from app.runtime.repositories import ConversationRepository


def test_reschedule_changsha_updates_the_saved_days_weather_and_transport(monkeypatch):
    days = [{"day": i, "date": f"2026-12-0{i + 5}", "timeline": [
        {"type": "attraction", "name": "五一广场"}, {"type": "attraction", "name": "坡子街"}],
        "theme": "老城漫步"} for i in range(1, 4)]
    base = {"destination": "长沙", "start_date": "2026-12-06", "end_date": "2026-12-08",
            "days_count": 3, "days": days, "weather_forecast": [{"date": "2026-12-06", "day_weather": "晴"}]}
    state = TravelPlanState(query="长沙", days=3, destination="长沙", travel_start_date=date(2026, 12, 6),
        travel_end_date=date(2026, 12, 8), revision_base_plan=base, revision_user_message="修改行程时间为12.3-12.5")
    monkeypatch.setattr(revision, "build_structured_llm", lambda *a, **kw: None)
    monkeypatch.setattr(revision, "ainvoke_structured", AsyncMock(return_value=revision.RevisionSearchIntent()))
    weather = AsyncMock(return_value=([{"date":"2026-12-03", "day_weather":"小雨"}], None))
    monkeypatch.setattr(helpers, "fetch_weather_for_dates_async", weather)
    monkeypatch.setattr(helpers, "amap_key", lambda: "test")
    delta = asyncio.run(revision.make_revision_prepare_node()(state))
    revised = state.model_copy(update=delta)
    assert (revised.travel_start_date, revised.travel_end_date) == (date(2026,12,3), date(2026,12,5))
    result = asyncio.run(graph.enrich_transport(revised))
    plan = result["final_plan"]
    dates = ["2026-12-03", "2026-12-04", "2026-12-05"]
    assert plan["start_date"] == dates[0] and plan["end_date"] == dates[-1] and plan["days_count"] == 3
    assert [d["date"] for d in plan["days"]] == [d["transport_legs"][0]["date"] for d in plan["days"]] == dates
    assert [d["theme"] for d in plan["days"]] == ["老城漫步"] * 3
    assert [w["date"] for w in plan["weather_forecast"]] == dates[:1]
    weather.assert_awaited_once_with("长沙", date(2026,12,3), date(2026,12,5), "test")
    assert base["days"][0]["date"] == "2026-12-06"


def test_chat_revises_saved_calendar_and_history_but_preserves_previous_version(tmp_path, monkeypatch):
    db = tmp_path / "calendar.db"
    init_db(db)
    manager = RunManager(db)
    service = ChatService(manager, db)
    original = {"destination":"长沙", "start_date":"2026-12-06", "end_date":"2026-12-08",
                "days":[{"day":i, "date":f"2026-12-0{i+5}", "timeline":[]} for i in (1, 2, 3)]}
    with get_conn(db) as c:
        c.execute("INSERT INTO users(id,username,password_hash,created_at) VALUES('u','u','hash','2026-12-02')")
        parent = save_itinerary("u", original, "长沙", c)
    conversation = ConversationRepository(db).create("u", "改期")
    monkeypatch.setattr(helpers, "amap_key", lambda: "test")
    monkeypatch.setattr(helpers, "fetch_weather_for_dates_async", AsyncMock(return_value=([], "暂无预报")))
    monkeypatch.setattr(runtime_worker, "_launch_silent_tip_task", lambda *a, **kw: None)

    class Result(TypedDict):
        itinerary: str

    async def run():
        _, task = await service.submit_message("u", conversation["id"], "修改行程时间为12.3-12.5", related_itinerary_id=parent)
        async def revise(_):
            result_id, _ = await service.execute_revision_tool(task, parent, "调整出行时间并核对天气")
            return {"itinerary": result_id}
        main = StateGraph(Result)
        main.add_node("revise", revise)
        main.add_edge(START, "revise")
        main.add_edge("revise", END)
        return await main.compile(checkpointer=InMemorySaver()).ainvoke({}, {"configurable":{"thread_id":"calendar"}})

    result_id = asyncio.run(run())["itinerary"]
    with get_conn(db) as c:
        updated = load_itinerary(result_id, c)
        assert updated["parent_id"] == parent and updated["version"] == 2
        assert tuple(c.execute("select start_date,end_date from itineraries where id=?", (result_id,)).fetchone()) == ("2026-12-03", "2026-12-05")
        assert updated["planner_state"]["travel_start_date"] == "2026-12-03"
        assert [d["date"] for d in updated["plan"]["days"]] == ["2026-12-03","2026-12-04","2026-12-05"]
        assert load_itinerary(parent, c)["plan"]["start_date"] == "2026-12-06"
        reply = c.execute("select content from messages where role='assistant' and related_itinerary_id=?", (result_id,)).fetchone()[0]
        assert "2026-12-03 至 2026-12-05" in reply


def test_mixed_reschedule_sets_new_day_count_before_replanning(monkeypatch):
    state = TravelPlanState(query="长沙", destination="长沙", days=3, travel_start_date=date(2026,12,6),
        travel_end_date=date(2026,12,8), revision_user_message="改到12月3日至6日，再加一个景点",
        revision_base_plan={"days":[{"day":i} for i in (1,2,3)]})
    intent = revision.RevisionSearchIntent(trip_dates=TripDateChange(evidence="12月3日至6日"),
                                            needs_search=True, queries=["长沙景点"])
    monkeypatch.setattr(revision, "build_structured_llm", lambda *a, **kw: None)
    monkeypatch.setattr(revision, "ainvoke_structured", AsyncMock(return_value=intent))
    monkeypatch.setattr(helpers, "refresh_plan_weather", AsyncMock(return_value={"weather_forecast":[], "weather_note":None}))
    result = asyncio.run(revision.make_revision_prepare_node()(state))
    assert result["days"] == 4 and result["travel_end_date"] == date(2026,12,6)
    assert result["revision_needs_search"] and not result["revision_time_only"]
    with pytest.raises(ValueError, match="改期未保存"):
        check_saved_calendar(result["revision_base_plan"], result["travel_start_date"], result["travel_end_date"])


def test_invalid_calendar_requests_wait_for_a_valid_range(monkeypatch):
    state = TravelPlanState(query="长沙", destination="长沙", days=1, travel_start_date=date(2026,12,6),
        revision_user_message="修改行程日期为2.30-3.1", revision_base_plan={"days":[{"day":1}]})
    monkeypatch.setattr(helpers, "refresh_plan_weather", AsyncMock(return_value={"weather_forecast":[], "weather_note":None}))
    main = StateGraph(TravelPlanState)
    main.add_node("prepare", revision.make_revision_prepare_node())
    main.add_edge(START, "prepare")
    main.add_edge("prepare", END)
    runner = main.compile(checkpointer=InMemorySaver())
    config = {"configurable":{"thread_id":"invalid"}}
    async def run():
        paused = await runner.ainvoke(state, config)
        assert paused["__interrupt__"]
        return await runner.ainvoke(Command(resume="开始日期：2026-12-09；结束日期：2026-12-10"), config)
    result = asyncio.run(run())
    assert result["days"] == 2 and result["travel_start_date"] == date(2026,12,9)
    assert not date_only_request("只查12.3-12.5的天气")
    assert resolve_dates(TripDateChange(evidence="12.31-1.2"), date(2026,12,6)) == (date(2026,12,31), date(2027,1,2))
