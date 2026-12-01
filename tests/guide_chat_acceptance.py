"""Replay guide requests through the production chat entry and its ReAct worker.

python -m tests.guide_chat_acceptance                 # deterministic model
python -m tests.guide_chat_acceptance --live          # configured main chat model
"""
import argparse
import asyncio
import json
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from langchain_core.messages import AIMessage

from app.chat.guide_turns import _past
from app.chat.react_graph import build_main_agent_graph
from app.chat.service import ChatService
from app.chat.tools import build_main_agent_tools
from app.chat.tool_service import MainAgentToolService
from app.core.database import get_conn, init_db
from app.planning import guide_sources as guides
from app.runtime.manager import RunManager
from app.runtime.worker import GraphRuntimeWorker
from tests.test_main_agent_tools import ToolCapableFakeModel

NOTE_ID = "601a87f50000000001000a07"
URL = f"https://www.xiaohongshu.com/explore/{NOTE_ID}"
CASES = [
    ("普通规划", "根据已有需求生成上海行程", "", False, False, 0, 1),
    ("参考单篇", f"参考这篇 {URL} 帮我规划", "reference", False, True, 0, 1),
    ("只看攻略", "先帮我搜搜上海攻略，看看有什么值得去", "summary", True, False, 1, 0),
    ("搜索并规划", "搜上海小红书攻略并帮我规划", "reference", True, False, 1, 1),
    ("一般参考坏链", f"参考这篇 {URL} 生成行程", "reference", False, False, 0, 1),
    ("必须按坏链", f"就按这篇安排 {URL}", "required", False, False, 0, 0),
    ("坏链并补搜", f"就按这篇安排 {URL}，也可以再帮我搜搜并规划", "required", True, False, 1, 1),
    ("分步读取并补搜", f"参考这篇 {URL}，再帮我搜搜上海攻略并规划", "reference", True, True, 1, 1),
]


def tool_call(name, args, suffix=""):
    return AIMessage(content="", tool_calls=[{"id": "call-" + name + suffix, "name": name, "args": args, "type": "tool_call"}])


async def run_case(case, live):
    label, text, purpose, want_search, readable, expected_searches, expected_plans = case
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "replay.db"
        init_db(path)
        with get_conn(path) as conn:
            conn.execute("INSERT INTO users(id,username,password_hash,created_at) VALUES('u','u','x','today')")
        manager = RunManager(path)
        chat = ChatService(manager, path)
        conv = chat.conversations.create("u")
        chat.briefs.upsert_active("u", conv["id"], {
            "destination": "上海", "start_date": "2027-01-02", "end_date": "2027-01-03", "trip_focus": "balanced",
        })
        _, run = await chat.submit_message("u", conv["id"], text)
        responses = []
        split = label == "分步读取并补搜"
        if split:
            responses.extend([
                tool_call("collect_travel_guides", {"purpose": purpose}, "-read"),
                tool_call("submit_current_brief", {}, "-premature"),
                tool_call("collect_travel_guides", {"purpose": purpose}, "-repeat-read"),
            ])
        if purpose:
            responses.append(tool_call("collect_travel_guides", {"purpose": purpose, "query": "上海攻略" if want_search else ""}))
        if split:
            responses.append(tool_call("collect_travel_guides", {"purpose": purpose, "query": "上海攻略"}, "-repeat-search"))
        if expected_plans:
            responses.append(tool_call("submit_current_brief", {}))
        final = "已查看资料。"
        if purpose == "summary":
            final = f"仅参考搜索摘要，提到外滩。[笔记]({URL})"
        elif purpose == "required" and not expected_plans:
            final = "指定笔记打不开，请粘贴关键段落。"
        responses.append(AIMessage(content=final))
        llm = None if live else ToolCapableFakeModel(responses=responses)
        graph = build_main_agent_graph(build_main_agent_tools(MainAgentToolService(chat, path)), llm=llm)
        worker = GraphRuntimeWorker(manager, graph, chat.react_chat_input, stream_messages=True, stream_tools=True,
                                    visible_nodes={"model"}, context_builder=chat.main_agent_context,
                                    finalizer=chat.finalize_react_chat)
        body = guides.source("body", "上海游记", "经过外滩，品尝生煎。", URL, NOTE_ID)
        preview_id = "601a87f50000000001000b08" if split or (purpose == "required" and want_search) else NOTE_ID
        preview = guides.source("snippet", "上海游记", "外滩", URL.replace(NOTE_ID, preview_id), preview_id)
        read = AsyncMock(return_value={"status": "ok" if readable else "unreadable",
                                      "sources": [body] if readable else []})
        search = AsyncMock(return_value={"status": "ok", "sources": [preview]})
        # Isolate the travel graph/provider from the main Agent's choice of tools.
        evidence_at_submit = []
        async def plan(run, brief_id):
            brief = chat.briefs.get(run["user_id"], brief_id)
            evidence_at_submit.append([s["id"] for s in brief["data"].get("guide_sources", [])])
            return {"id": brief_id}, "fixture-itinerary"
        planner = AsyncMock(side_effect=plan)
        with patch.object(guides, "read_note", read), patch.object(guides, "search_notes", search), \
                patch.object(guides, "extract_clues", AsyncMock(side_effect=lambda s: s)), \
                patch.object(chat, "execute_planner_tool", planner):
            await worker(run, asyncio.Event())
        report = _past(path, run)
        trace = [e["payload"]["activity_type"] for e in manager.events.after(run["id"])
                 if e["payload"].get("kind") == "agent.activity.started"]
        replies = [m["content"] for m in chat.conversations.messages("u", conv["id"]) if m["role"] == "assistant"]
        checks = [
            read.await_count == int(URL in text),
            search.await_count == expected_searches,
            planner.await_count == expected_plans,
        ]
        if purpose == "summary":
            checks.append(any(URL in r and "摘要" in r for r in replies))
        if purpose == "required" and not expected_plans:
            checks.append(report.get("status") == "awaiting_text" and any("贴" in r for r in replies))
        if split:
            checks.append(evidence_at_submit == [[NOTE_ID, preview_id]])
        if want_search and purpose == "required":
            checks.append(evidence_at_submit == [[preview_id]])
        return {"case": label, "model": "live" if live else "scripted", "tool_trace": trace,
                "read": read.await_count, "search": search.await_count, "plan": planner.await_count,
                "status": report.get("status"), "submitted_sources": evidence_at_submit,
                "source_kinds": [s["kind"] for s in report.get("sources", [])], "passed": all(checks)}


async def main(live):
    ok = True
    for case in CASES:
        row = await run_case(case, live)
        print(json.dumps(row, ensure_ascii=False))
        ok &= row["passed"]
    return 0 if ok else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    raise SystemExit(asyncio.run(main(parser.parse_args().live)))
