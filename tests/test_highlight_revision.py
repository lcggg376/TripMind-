import asyncio
import json
from typing import TypedDict
from unittest.mock import AsyncMock

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from app.chat.service import ChatService
from app.core.database import get_conn, init_db
from app.core.memory import load_itinerary, save_itinerary
from app.planning import graph, revision, runtime_worker
from app.planning.restaurant_enrichment import route_fingerprint
from app.planning.schemas import TravelPlanState
from app.planning.tip_enrichment import load_tip_enrichment, save_tip_enrichment
from app.planning.transport import build_transport_legs
from app.runtime.manager import RunManager
from app.runtime.repositories import ConversationRepository


REQUEST = "行程需优化：①在你提供的行程里说明热门打卡景点、当地美食这些信息"


def test_web_chat_adds_lists_without_replanning_a_saved_trip(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("A list-only edit should reuse the saved itinerary")

    monkeypatch.setattr(revision, "build_structured_llm", unexpected)
    monkeypatch.setattr(graph, "make_planner_node", lambda _: unexpected)
    monkeypatch.setattr(graph, "make_reviewer_node", lambda _: unexpected)
    monkeypatch.setattr(revision, "revision_search_node", unexpected)
    monkeypatch.setattr(graph, "enrich_transport", unexpected)
    monkeypatch.setattr(runtime_worker, "_launch_silent_tip_task", unexpected)

    db = tmp_path / "lists.db"
    init_db(db)
    day = {"day": 1, "timeline": [
        {"name": "外滩", "type": "attraction", "start_time": "09:00", "end_time": "10:00", "user_departure_time": "10:00"},
        {"name": "豫园", "type": "attraction", "start_time": "10:30", "end_time": "11:40"},
    ]}
    plan = {"destination": "上海", "days": [day]}
    leg, = build_transport_legs(plan, day)
    day["transport_legs"] = [{**leg, "status": "verified", "duration_minutes": 23}]
    with get_conn(db) as conn:
        conn.execute("INSERT INTO users(id,username,password_hash,created_at) VALUES('owner','owner','hash','2026-01-01')")
        parent = save_itinerary("owner", plan, "上海一日", conn, planner_state={"food_preference": "不吃猪肉"})
        stored = load_itinerary(parent, conn)["plan"]
        for key in ("checkin_spots", "local_foods", "highlight_sources"):
            stored["days"][0].pop(key)
        conn.execute("UPDATE itineraries SET plan_json=? WHERE id=?", (json.dumps(stored), parent))
        fingerprint = route_fingerprint(stored)
        save_tip_enrichment(parent, "owner", fingerprint, {"外滩": "留意开放时间"}, conn)

    service = ChatService(RunManager(db), db)
    conversation = ConversationRepository(db).create("owner", "调整行程")

    async def run():
        _, task = await service.submit_message("owner", conversation["id"], REQUEST, related_itinerary_id=parent)

        class ParentState(TypedDict):
            result: str

        async def start_revision(_):
            result, _ = await service.execute_revision_tool(task, parent, "补充当前行程的清单")
            return {"result": result}

        main = StateGraph(ParentState)
        main.add_node("revision", start_revision)
        main.add_edge(START, "revision")
        main.add_edge("revision", END)
        result = await main.compile(checkpointer=InMemorySaver()).ainvoke({}, {"configurable": {"thread_id": "list-test"}})
        return result["result"]

    result_id = asyncio.run(run())
    with get_conn(db) as conn:
        saved = load_itinerary(result_id, conn)
        updated = saved["plan"]["days"][0]
        assert saved["parent_id"] == parent
        assert saved["planner_state"]["food_preference"] == "不吃猪肉"
        assert updated["checkin_spots"] == ["外滩", "豫园"]
        assert updated["local_foods"] and "南翔小笼馒头" not in updated["local_foods"]
        assert updated["timeline"] == stored["days"][0]["timeline"]
        assert updated["transport_legs"] == stored["days"][0]["transport_legs"]
        assert load_tip_enrichment(result_id, "owner", fingerprint, conn)["tips"] == {"外滩": "留意开放时间"}
        reply = conn.execute("SELECT content FROM messages WHERE role='assistant' AND related_itinerary_id=?", (result_id,)).fetchone()[0]
        assert "外滩、豫园" in reply and updated["local_foods"][0] in reply


def test_mixed_change_still_searches_for_a_new_attraction(monkeypatch):
    state = TravelPlanState(query="长沙两天", revision_user_message="列出当地美食，再把宁乡替换成热门景点",
                            revision_base_plan={"days": [{"day": 1, "timeline": []}]})
    result = revision.RevisionSearchIntent(needs_search=True, queries=["长沙热门景点"])
    monkeypatch.setattr(revision, "build_structured_llm", lambda *args, **kwargs: None)
    monkeypatch.setattr(revision, "ainvoke_structured", AsyncMock(return_value=result))
    update = asyncio.run(revision.make_revision_prepare_node()(state))
    assert update["revision_needs_search"]
    assert not update.get("revision_highlight_list")
