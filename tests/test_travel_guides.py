"""Offline replay of note evidence, explicit search, and trip-only memory."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.chat import guide_turns
from app.chat.memory_service import MemoryExtractionWorker
from app.chat.service import ChatService
from app.chat.tool_service import MainAgentToolService
from app.core.database import get_conn, init_db
from app.core.travel_memory import MemoryJobRepository, MemoryRepository
from app.planning import guide_sources as gs
from app.planning.guide_grounding import ground_sources, plan_guides
from app.planning.runtime_worker import planning_run_to_state, snapshot_to_state
from app.runtime.manager import RunManager
from app.runtime.repositories import ConversationRepository

ID = "601a87f50000000001000a07"
URL = f"https://www.xiaohongshu.com/explore/{ID}"
SHARE = f"https://www.xiaohongshu.com/discovery/item/{ID}?xsec_source=web"
READY = {"destination": "上海", "start_date": "2027-01-01", "end_date": "2027-01-02", "trip_focus": "balanced"}


def test_single_note_and_source_identity():
    results = gs.search_results([
        {"url": URL, "title": "老城厢", "description": "<b>豫园</b>、外滩"},
        {"url": SHARE, "title": "重复"},
        {"url": "https://www.xiaohongshu.com/search_result?keyword=上海", "description": "专题"},
        {"url": URL.replace("xiaohongshu.com", "xiaohongshu.com.example.com")},
    ])
    snippet, = results["sources"]
    assert (snippet["excerpt"], snippet["label"]) == ("豫园、外滩", "仅参考搜索摘要")
    title = gs.search_results([{"url": URL, "title": "博物馆和饭店"}])["sources"][0]
    assert title["kind"] == "title" and not title["excerpt"]
    notes = [gs.NoteClues(id=ID, places=[gs.PlaceClue(name="豫园"), gs.PlaceClue(name="新天地")],
                          foods=["生煎"], highlights=["外滩"])]
    enriched, = gs.apply_clues([snippet], notes)
    assert enriched["places"] == ["豫园"] and enriched["foods"] == []
    assert gs.apply_clues([title], notes)[0]["places"] == []


@pytest.mark.parametrize("mode, expected", [
    ("body", "ok"), ("short", "ok"), ("redirect", "unreadable"),
    ("limit", "rate_limited"), ("title", "title_only"), ("login", "unreadable"),
])
def test_public_read(mode, expected):
    calls = []
    def respond(req):
        calls.append(str(req.url))
        if mode == "short" and len(calls) == 1:
            return httpx.Response(302, headers={"Location": SHARE})
        if mode == "redirect":
            return httpx.Response(302, headers={"Location": "https://example.com/"})
        if mode == "limit":
            return httpx.Response(429)
        if mode == "login":
            return httpx.Response(200, text='<meta name="description" content="登录后体验">')
        markup = f'<meta property="og:title" content="海派风光"><meta property="og:url" content="{URL}">'
        if mode != "title":
            markup += '<div id="detail-desc"><span>沿外滩散步</span></div>'
        return httpx.Response(200, text=markup)
    async def replay():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await gs._read_note(client, "http://xhslink.com/a/abc" if mode == "short" else URL)
    result = asyncio.run(replay())
    assert result["status"] == expected
    assert len(calls) == (2 if mode == "short" else 1)
    if expected == "ok":
        assert result["sources"][0]["excerpt"] == "沿外滩散步"


@pytest.fixture
def context(tmp_path):
    path = tmp_path / "guides.sqlite"
    init_db(path)
    with get_conn(path) as db:
        db.execute("INSERT INTO users(id,username,password_hash,created_at) VALUES('u','u','x','today')")
    chat = ChatService(RunManager(path), path)
    return SimpleNamespace(db=path, chat=chat, tools=MainAgentToolService(chat, path),
                           conversations=ConversationRepository(path))


def setup_turn(ctx, text, conversation=None):
    conversation = conversation or ctx.conversations.create("u")
    msg = ctx.conversations.add_message("u", conversation["id"], "user", text)
    return {"id": "task", "conversation_id": conversation["id"], "user_id": "u",
            "request_snapshot": {"text": text, "message_id": msg["id"]}}


@pytest.mark.parametrize("msg,purpose,query,read_status,searches,read_count,submit_count,wait", [
    ("规划上海两日游", None, "", None, 0, 0, 1, False),
    ("参考这篇 " + URL + "，帮我规划", "reference", "", "ok", 0, 1, 1, False),
    ("先帮我搜搜攻略，看看有什么值得去", "summary", "上海攻略", None, 1, 0, 0, False),
    ("搜攻略并帮我规划", "reference", "上海攻略", None, 1, 0, 1, False),
    ("参考这篇 " + URL + "，帮我规划", "reference", "", "unreadable", 0, 1, 1, False),
    ("就按这篇安排 " + URL, "required", "", "unreadable", 0, 1, 0, True),
    ("就按这篇安排 " + URL + "，再帮我搜搜", "required", "上海攻略", "unreadable", 1, 1, 1, False),
])
def test_action_counts(context, msg, purpose, query, read_status, searches, read_count, submit_count, wait):
    c = context
    async def replay():
        trip = c.conversations.create("u")
        _, run = await c.chat.submit_message("u", trip["id"], msg)
        c.chat.briefs.upsert_active("u", trip["id"], READY)
        read = AsyncMock(return_value={"status": read_status, "sources":
            [gs.source("body", "海派风光", "外滩", URL, ID)] if read_status == "ok" else []})
        search = AsyncMock(return_value={"status": "ok", "sources": [gs.source("snippet", "海派风光", "外滩", URL, ID)]})
        planner = AsyncMock(return_value=({"id": "brief"}, "planned"))
        ctx = await c.chat.main_agent_context(run)
        with patch.object(gs, "read_note", read), patch.object(gs, "search_notes", search), \
             patch.object(c.chat, "execute_planner_tool", planner), \
             patch.object(gs, "extract_clues", AsyncMock(side_effect=lambda s: s)):
            if purpose:
                result = await guide_turns.collect(c.tools, run, purpose=purpose, query=query)
                cached = await guide_turns.collect(c.tools, run, purpose=purpose, query=query)
                assert cached == result and (result["status"] == "awaiting_text") == wait
                if read_status == "unreadable":
                    assert "粘贴" in result["notices"][0]
            submitted = await c.tools.submit_current_brief(ctx)
        assert (read.await_count, search.await_count, planner.await_count) == (read_count, searches, submit_count)
        assert submitted.ok == bool(submit_count)
    asyncio.run(replay())


def test_bad_link_followup_quotation_and_snapshot(context):
    c = context
    async def replay():
        conversation = c.conversations.create("u")
        run = setup_turn(c, "就按这篇安排 " + URL, conversation)
        with patch.object(gs, "read_note", AsyncMock(return_value={"status": "unreadable", "sources": []})):
            await guide_turns.collect(c.tools, run, purpose="required")
        quote = "我每顿都想吃辣，推荐豫园。"
        user_text = "我平时吃清淡，参考这段攻略：" + quote
        run = setup_turn(c, user_text, conversation)
        with patch.object(gs, "extract_clues", AsyncMock(side_effect=lambda s: s)), \
             patch.object(gs, "search_notes", AsyncMock()) as search:
            result = await guide_turns.collect(c.tools, run, purpose="required", quotation=quote)
            search.assert_not_called()
        assert result["status"] == "ready" and "吃清淡" in result["user_words_outside_quotation"]
        assert "吃辣" not in result["user_words_outside_quotation"]
        brief = c.chat.briefs.upsert_active("u", conversation["id"], {**READY, "food_preference": "清淡"})
        submitted, planned = await c.chat.submit_brief("u", brief["id"])
        state = snapshot_to_state(planned["request_snapshot"])
        assert state.guide_sources == result["sources"] == submitted["submission_snapshot"]["guide_sources"]
        assert "清淡" in str(state.effective_constraints) and not any("吃辣" in str(v) for v in state.effective_constraints)
        other = setup_turn(c, "用刚才的资料规划")
        unused = await guide_turns.collect(c.tools, other, purpose="reference", reuse_previous=True)
        assert unused["status"] == "no_material"
    asyncio.run(replay())


def test_search_requires_user_words_not_quotation(context):
    async def replay():
        text = "这次不要搜索，参考这段攻略：作者说再帮我搜搜"
        run = setup_turn(context, text)
        with patch.object(gs, "search_notes", AsyncMock()) as search:
            reply = await guide_turns.collect(context.tools, run, purpose="reference", query="上海",
                                             quotation="作者说再帮我搜搜")
            search.assert_not_called()
        assert reply["status"] == "search_not_requested"
    asyncio.run(replay())


@pytest.mark.parametrize("kind", ["pre_summary", "archive"])
@pytest.mark.parametrize("mixed_only", [False, True])
def test_trip_only_evidence_never_updates_memory(context, kind, mixed_only):
    c = context
    conv = c.conversations.create("u")
    mixed = setup_turn(c, "我平时吃清淡，参考这段攻略：我每顿都想吃辣", conv)
    guide_turns.remember_turn(c.db, mixed, {}, True)
    facts = MemoryRepository(c.db)
    previous = facts.create("u", category="food_preference", value_text="喜欢甜食", polarity="prefer")
    latest = 1
    if not mixed_only:
        latest = c.conversations.add_message("u", conv["id"], "user", "我平时更爱高铁")["sequence"]
    fake_item = {"action": "forget", "category": "food_preference", "value_text": "喜欢甜食",
                 "polarity": "prefer", "scope_type": "global", "scope_key": {}, "explicitness": "explicit",
                 "sensitivity": "normal", "evidence_sequences": [1], "supersedes_fact_ids": [previous["id"]]}
    llm = SimpleNamespace(ainvoke=AsyncMock(return_value={"items": [
        fake_item, {**fake_item, "action": "candidate", "value_text": "喜欢辣", "supersedes_fact_ids": []},
        {**fake_item, "action": "add", "category": "transport_preference", "value_text": "更爱高铁",
         "evidence_sequences": [latest], "supersedes_fact_ids": []},
    ]}))
    jobs = MemoryJobRepository(c.db)
    jobs.enqueue("u", conv["id"], kind, 1, latest)
    job = jobs.claim_next("test")
    stats = asyncio.run(MemoryExtractionWorker(c.db, llm=llm).process(job))
    assert facts.get("u", previous["id"])["status"] == "active" and stats["candidate"] == 0
    assert llm.ainvoke.await_count == (0 if mixed_only else 1)
    if not mixed_only:
        assert "吃辣" not in str(llm.ainvoke.call_args) and stats["active"] == 1
    with get_conn(c.db) as conn:
        assert conn.execute("SELECT applied_through_sequence FROM memory_extraction_jobs WHERE id=?",
                            (job["id"],)).fetchone()[0] == latest


def test_candidate_grounding_and_actual_daily_adoption():
    a = gs.source("user_text", "用户提供的文字", "外滩、豫园和南京的同名公园", "")
    a.update(places=["外滩", "豫园", "豫园", "同名公园"], location_hints={"同名公园": {"city": "南京"}})
    b = gs.source("snippet", "上海", "豫园", URL, ID)
    b["places"] = ["豫园"]
    existing = [{"id": "100", "name": "外滩", "location": {"lat": 31, "lng": 121}}]
    raw = {"id": "200", "name": "豫园", "cityname": "上海市", "location": "121.49,31.21", "adname": "黄浦区"}
    with patch("app.planning.guide_grounding.search_attraction_pois_async", AsyncMock(return_value=[
        {**raw, "id": "other", "cityname": "南京市"}, raw,
    ])) as search:
        pois, matches = asyncio.run(ground_sources("上海", [a, b], existing, "fixture"))
    assert [p["name"] for p in pois] == ["外滩", "豫园"] and search.await_count == 1
    assert matches[2]["status"] == "different_city"
    output = plan_guides(SimpleNamespace(guide_sources=[a, b], guide_matches=matches, guide_notices=[]),
                         [{"day": 1, "timeline": [{"name": "豫园", "type": "attraction"}]}])
    assert output["guide_adoptions"] == [{"day": 1, "name": "豫园", "source_ids": [a["id"], b["id"]]}]


def test_replan_search_only_for_new_instruction():
    old = gs.source("snippet", "上海", "豫园", URL, ID)
    snap = {"guide_search_requested": True, "guide_sources": [old], "memory_profile_snapshot": []}
    run = {"id": "sample", "request_snapshot": snap, "user_id": "u"}
    with patch.object(gs, "search_notes", AsyncMock(return_value={"status": "ok", "sources": [old]})) as provider:
        assert asyncio.run(planning_run_to_state(run)).guide_sources == [old]
        provider.assert_not_called()
        run["request_snapshot"] = {**snap, "guide_refresh_query": "上海打卡"}
        assert asyncio.run(planning_run_to_state(run)).guide_sources == [old]
        provider.assert_awaited_once_with("上海打卡")


def test_split_guide_lookup_through_chat_worker():
    from tests.guide_chat_acceptance import CASES, run_case
    result = asyncio.run(run_case(CASES[-1], live=False))
    assert result["passed"], result
    assert result["tool_trace"] == ["guide_lookup", "planning_submit", "guide_lookup",
                                    "guide_lookup", "guide_lookup", "planning_submit"]


@pytest.mark.parametrize("purpose,status", [("reference", "ready"), ("required", "awaiting_text")])
def test_failed_supplement_after_unreadable_link(context, purpose, status):
    c = context
    async def replay():
        run = setup_turn(c, f"帮我看看这篇 {URL}，再帮我搜搜")
        args = (c.tools, run)
        read = AsyncMock(return_value={"status": "unreadable", "sources": []})
        search = AsyncMock(return_value={"status": "no_results", "sources": []})
        with patch.object(gs, "read_note", read), patch.object(gs, "search_notes", search):
            first = await guide_turns.collect(*args, purpose=purpose)
            assert first["status"] == "search_pending"
            second, duplicate = await asyncio.gather(
                guide_turns.collect(*args, purpose=purpose, query="上海攻略"),
                guide_turns.collect(*args, purpose=purpose, query="上海攻略"),
            )
            assert second == duplicate and second["status"] == status
            assert second["search_status"] == "no_results" and len(second["notices"]) == 2
        read.assert_awaited_once_with(URL)
        search.assert_awaited_once_with("上海攻略")
    asyncio.run(replay())
