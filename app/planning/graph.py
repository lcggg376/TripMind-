"""LangGraph 图构建与流水线入口。"""
from __future__ import annotations
from copy import deepcopy

import asyncio
from functools import partial
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.config import get_stream_writer
from langgraph.types import interrupt

from app.planning.schemas import TravelPlanState
from app.planning.transport_schedule import enrich_transport
from app.planning.nodes import (
    attraction_search_node,
    make_candidate_builder_node,
    make_finalize_node,
    make_meal_recommend_node,
    make_planner_node,
    make_reviewer_node,
    make_time_check_node,
    meal_search_node,
    optimize_attractions_node,
    quality_gate_node,
    route_after_quality_gate,
    route_after_planner,
    route_after_review,
    route_after_time_check,
    weather_lookup_node,
)


# ─── 构图 ────────────────────────────────────────────────────


def _with_progress(node_name: str, action):
    """Emit a stable public product event without exposing graph internals."""
    label = _NODE_LABELS.get(node_name, "正在处理")

    async def wrapped(state, config=None):
        writer = get_stream_writer()
        writer(
            {
                "kind": "planning_run.progress",
                "stage": node_name,
                "label": label,
            }
        )
        result = await asyncio.to_thread(action, state)
        if hasattr(result, "__await__"):
            return await result
        return result

    return wrapped


def _require_missing_input(state: TravelPlanState) -> dict[str, Any]:
    response = interrupt(
        {
            "question": "请补充：" + "、".join(state.missing_fields),
            "input_schema": {"type": "string", "minLength": 1},
        }
    )
    return {
        "query": f"{state.query}，{str(response).strip()}",
        "missing_fields": [],
    }

def build_graph(
    model_name: str | None = None,
    profile_hint: str = "",
    memory_writer=None,
    user_id: str | None = None,
    *,
    checkpointer=None,
    interrupt_on_missing: bool = False,
):
    g = StateGraph(TravelPlanState)

    from app.planning import grounded
    improved = grounded.variant() != "A"
    if improved:
        g.add_node("requirements_and_draft", _with_progress("requirements_and_draft", grounded.prepare))

    g.add_node("weather_lookup", _with_progress("weather_lookup", weather_lookup_node))
    async def search_attractions(state):
        result = await (grounded.search(state) if improved else attraction_search_node(state))
        if not improved and any(item.get("polarity") in {"require", "avoid"}
                                and item.get("category") == "attraction_preference"
                                for item in state.effective_constraints):
            from app.planning.named_requirements import ground_named_constraints
            from app.planning.helpers import amap_key
            result.update(await ground_named_constraints(
                state.destination or "", state.effective_constraints, result["pois"], amap_key()
            ))
        if state.guide_sources:
            from app.planning.guide_grounding import ground_sources
            from app.planning.helpers import amap_key
            result["pois"], result["guide_matches"] = await ground_sources(
                state.destination or "", state.guide_sources, result["pois"], amap_key()
            )
        return result

    g.add_node("attraction_search", _with_progress("attraction_search", search_attractions))
    g.add_node("candidate_builder", _with_progress("candidate_builder", grounded.candidates if improved else make_candidate_builder_node(model_name)))
    g.add_node("optimizer", _with_progress("optimizer", partial(grounded.optimize, detailed_graph=True) if improved else optimize_attractions_node))
    g.add_node("quality_gate", _with_progress("quality_gate", grounded.quality if improved else quality_gate_node))
    g.add_node("finalize", _with_progress("finalize", make_finalize_node(None)))
    async def transport(state):
        result = await enrich_transport(state)
        if memory_writer:
            try:
                await asyncio.to_thread(memory_writer, result["final_plan"], state.model_copy(update=result))
            except Exception:
                pass
        return result
    g.add_node("transport_details", _with_progress("transport_details", transport))
    if improved:
        g.add_edge(START, "requirements_and_draft")
        g.add_edge("requirements_and_draft", "weather_lookup")
    else:
        g.add_edge(START, "weather_lookup")
    g.add_edge("weather_lookup", "attraction_search")
    g.add_edge("attraction_search", "candidate_builder")
    g.add_edge("candidate_builder", "optimizer")
    g.add_edge("optimizer", "quality_gate")
    g.add_conditional_edges(
        "quality_gate",
        route_after_quality_gate,
        {"candidate_builder": "candidate_builder", "finalize": "finalize"},
    )
    g.add_edge("finalize", "transport_details")
    g.add_edge("transport_details", END)

    return g.compile(checkpointer=checkpointer)


# ─── 流水线入口 ───────────────────────────────────────────────


# ─── Runtime 进度标签与 Revision 图 ───────────────────────────

# 节点名 → 进度文案。同时充当“哪些事件需要透出”的过滤白名单。
# planner/reviewer 文案在运行时按轮次/通过位动态拼接，这里留占位。
_NODE_LABELS: dict[str, str] = {
    "revision_prepare": "正在理解这次行程调整",
    "revision_highlights": "正在补充每日打卡景点和当地美食",
    "revision_search": "正在查找更合适的景点",
    "weather_lookup":    "🌦 正在读取已确认需求并查询天气",
    "query_rewrite":     "🔎 正在结合用户画像改写查询",
    "intent":            "🧭 正在理解出行意图（目的地 / 日期 / 偏好）",
    "attraction_search": "🗺 正在调用高德搜索景点池",
    "candidate_builder": "🧩 正在生成候选景点旅游语义",
    "optimizer":         "🧮 正在确定性选择并优化景点路线",
    "quality_gate":      "✅ 正在独立复算与校验路线",
    "planner":           "✍️ 正在规划逐日行程",
    "reviewer":          "🔍 正在评审行程",
    "time_check":        "⏱ 正在核查景点开放时间",
    "meal_search":       "🍽 正在搜索周边餐厅",
    "meal_recommend":    "🍴 正在为每天挑选餐厅",
    "spot_tips":         "💡 正在为每个景点生成游玩贴士",
    "finalize":          "📦 正在收敛生成最终行程",
    "transport_details": "正在核对逐段交通与预约到达时间",
}


def _route_after_review_for_modification(state: TravelPlanState) -> str:
    """修改流程专用：reviewer 通过/达最大轮数 → 直接进 meal_search（不走 time_check）。"""
    if state.approved or state.review_round > state.max_review_rounds:
        return "meal_search" if state.revision_requests_restaurants else "finalize"
    return "planner"



def build_runtime_revision_graph(
    model_name: str | None = None,
    *,
    checkpointer=None,
):
    """Checkpointed revision graph using the same interrupt lifecycle as planning."""
    from app.planning.revision import (
        make_revision_prepare_node, revision_search_node, revision_issue_kind,
        revision_choice_node, revision_dates_node, revision_highlights_node,
    )
    graph = StateGraph(TravelPlanState)
    graph.add_node("revision_dates", revision_dates_node)
    graph.add_node("revision_prepare", _with_progress("revision_prepare", make_revision_prepare_node(model_name)))
    graph.add_node("revision_highlights", _with_progress("revision_highlights", revision_highlights_node))
    graph.add_node("revision_search", _with_progress("revision_search", revision_search_node))
    graph.add_node("planner", _with_progress("planner", make_planner_node(model_name)))
    graph.add_node("revision_concern", revision_choice_node)

    def record_transport_choice(state):
        return {**revision_choice_node(state), "transport_choice_answered": True}

    graph.add_node("transport_concern", record_transport_choice)
    graph.add_node("reviewer", _with_progress("reviewer", make_reviewer_node(model_name)))
    graph.add_node("meal_search", _with_progress("meal_search", meal_search_node))
    graph.add_node(
        "meal_recommend",
        _with_progress("meal_recommend", lambda state: make_meal_recommend_node(model_name)(state)),
    )
    graph.add_node("finalize", _with_progress("finalize", make_finalize_node(None)))

    async def present_transport_conflict(state):
        result = await enrich_transport(state)
        conflicts = result["final_plan"].get("transport_conflicts") or []
        if conflicts and not state.transport_choice_answered:
            result.update(modification_concern="\n".join(conflicts), modification_issue="needs_user_choice")
        return result

    def after_prepare(state):
        if state.revision_details_only:
            return "stay_connections"
        if state.revision_highlight_list:
            return "revision_highlights"
        if not state.travel_start_date or not state.travel_end_date or state.travel_end_date < state.travel_start_date:
            return "revision_dates"
        if state.revision_time_only:
            return "transport_details"
        return "revision_search" if state.revision_needs_search else "planner"

    def after_transport(state):
        if (state.final_plan or {}).get("transport_conflicts") and not state.transport_choice_answered:
            return "transport_concern"
        return END

    from app.planning.stay import refresh_stay_connections
    async def stay_connections(state):
        plan = deepcopy(state.final_plan)
        await refresh_stay_connections(plan, state.model_dump())
        return {"final_plan": plan}

    graph.add_node("stay_connections", _with_progress("transport_details", stay_connections))
    graph.add_edge("stay_connections", END)
    graph.add_node("transport_details", _with_progress("transport_details", present_transport_conflict))
    graph.add_edge(START, "revision_prepare")
    graph.add_conditional_edges("revision_dates", lambda s: "revision_prepare" if s.travel_start_date and s.travel_end_date else "revision_dates")
    graph.add_conditional_edges("revision_prepare", after_prepare,
                                {name: name for name in ("revision_dates", "revision_highlights", "stay_connections", "transport_details", "revision_search", "planner")})
    graph.add_edge("revision_highlights", END)
    graph.add_conditional_edges("revision_search", lambda s: "revision_search" if s.revision_needs_search else "planner")
    graph.add_conditional_edges("planner", revision_issue_kind,
                                {"search": "revision_search", "choice": "revision_concern", "review": "reviewer"})
    graph.add_edge("revision_concern", "planner")
    graph.add_conditional_edges(
        "reviewer",
        _route_after_review_for_modification,
        {"planner": "planner", "meal_search": "meal_search", "finalize": "finalize"},
    )
    graph.add_edge("meal_search", "meal_recommend")
    graph.add_edge("meal_recommend", "finalize")
    graph.add_edge("finalize", "transport_details")
    graph.add_conditional_edges("transport_details", after_transport, {END: END, "transport_concern": "transport_concern"})
    graph.add_edge("transport_concern", "revision_prepare")
    return graph.compile(checkpointer=checkpointer)
