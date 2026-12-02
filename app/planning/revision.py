"""Revision-only preparation: current route, bounded POI discovery and user choices."""
from __future__ import annotations

import asyncio
import re
import os
from copy import deepcopy
from datetime import time
from typing import Any, Literal

from langgraph.types import interrupt
from pydantic import BaseModel, Field

from app.llm.factory import build_structured_llm
from app.planning.candidate_builder import excluded_poi_names
from app.planning.helpers import amap_key, ainvoke_structured, parse_iso_date
from app.planning.schemas import TravelPlanState
from app.planning.revision_dates import TripDateChange, apply_trip_dates, date_only_request
from app.planning.stop_times import (
    apply_stop_times, displayed_stops, explicit_change_evidence, explicit_stop_times, mentions_clock,
    normalized, read_clock, recover_misread_bookings, replace_stop_time, resolve_stop, saved_stop_times,
)
from app.providers.amap.poi import poi_to_spot, search_attraction_pois_async


class RevisionSearchFailure(RuntimeError):
    public_code = "revision_search_failed"
    public_message = "暂时无法查找适合的新景点，请稍后重试；原行程仍然保留。"
    public_retryable = True


class RevisionCandidatesUnavailable(RevisionSearchFailure):
    public_code = "revision_candidates_unavailable"
    public_message = "暂时没有找到能够满足这次要求的景点方案，原行程仍然保留。可以重试，或停止后调整要求。"


class AppointmentChange(BaseModel):
    place: str = Field(max_length=120)
    evidence: str = Field(min_length=1, max_length=300, description="用户本次明确改约、取消预约的原话片段")
    booking_time: time | None = Field(default=None, description="改约后的时刻；明确取消预约时为空")
    arrival_lead_minutes: int | None = Field(default=None, ge=0, le=240)


class StopTimeChange(BaseModel):
    place: str = Field(description="当前行程中的景点或餐馆全名")
    evidence: str = Field(min_length=1, max_length=240, description="用户本轮原话中同时包含地点、出发或到达要求的片段")
    field: Literal["user_departure_time", "user_arrival_deadline"]
    clock: str | None = Field(default=None, description="HH:MM。仅用户明确取消该项时间要求时为空")
    day: int | None = Field(default=None, ge=1, le=30, description="仅用户明确指定第几天时填写")


class RevisionSearchIntent(BaseModel):
    trip_dates: TripDateChange | None = Field(default=None, description="本轮明确修改整趟行程的日期范围。单个景点、住宿、预约、询问天气的日期均不属于改期。")
    refresh_weather: bool = Field(default=False, description="本轮要求查询或完善实际出行日期的天气")
    lodging_query: str | None = Field(default=None, max_length=100, description="要补充或更换住宿时填写用户给出的酒店全名或住宿类型，例如民宿。泛指住处填住宿。")
    details_only: bool = Field(default=False, description="只需补天气、共享住宿、住宿接驳或当地菜品，不改变游览地点、顺序和时间")
    needs_search: bool = False
    highlight_list: Literal["spots", "foods", "both"] | None = Field(default=None, description="纯清单修改：只标注已排的热门景点、只列当地菜品、或两类都要。还有其他要求时为空")
    requests_restaurants: bool = Field(default=False, description="本次明确要求寻找具体餐馆、门店或重新选择用餐地点")
    queries: list[str] = Field(default_factory=list, max_length=6)
    explicit_places: list[str] = Field(default_factory=list, max_length=12)
    excluded_places: list[str] = Field(default_factory=list, max_length=12)
    travel_start_endpoint: str | None = Field(default=None, description="仅用户明确修改出发地时填写原文名称，明确取消时填空串")
    travel_end_endpoint: str | None = Field(default=None, description="仅用户明确修改终点时填写原文名称，明确取消时填空串")
    start_endpoint_day: int | None = Field(default=None, ge=-1, le=30, description="明确指定接驳对应的行程日，0为每天，-1为末日")
    end_endpoint_day: int | None = Field(default=None, ge=-1, le=30, description="明确指定接驳对应的行程日，0为每天，-1为末日")
    transport_preference: Literal["auto", "metro", "transit", "driving", "walking", "less_walking"] | None = None
    strict_transport: bool | None = None
    appointment_changes: list[AppointmentChange] = Field(default_factory=list, max_length=6)
    stop_time_changes: list[StopTimeChange] = Field(default_factory=list)
    endpoint_departure_time: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    endpoint_arrival_deadline: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def current_revision_base(base: dict[str, Any], notes: str):
    """Project the displayed saved timeline, never the stale planner route."""
    plan = base["plan"]
    checkpoint = base.get("planner_state") or {}
    route, current = [], {}
    for index, day in enumerate(plan.get("days") or [], 1):
        spots = []
        for item in day.get("timeline") or []:
            if item.get("type") != "attraction" or not item.get("name"):
                continue
            start = str(item.get("start_time") or item.get("start") or "09:00")
            period = item.get("period") or ("morning" if start < "12:00" else "afternoon" if start < "18:00" else "evening")
            spots.append({"name": item["name"], "start_time": start,
                          "end_time": item.get("end_time") or item.get("end") or "11:00",
                          "period": period, "reason": item.get("reason") or ""})
            current[item["name"]] = {**item, "open_time": item.get("open_time") or item.get("open")}
        route.append({"day": day.get("day", index), "theme": day.get("theme", ""), "spots": spots})
    old_names = {s["name"] for d in checkpoint.get("route") or [] for s in d.get("spots") or []}
    removed = {name for name in old_names - current.keys() if name not in notes}
    pois = {p["name"]: dict(p) for p in checkpoint.get("pois") or [] if p.get("name") not in removed}
    for name, item in current.items():
        # Preserve authoritative POI details while applying current manual changes.
        pois[name] = {**pois.get(name, {}), **{k: v for k, v in item.items() if v is not None}}
    return route, list(pois.values()), sorted(removed)


_HIGHLIGHT_TOPIC = r"(?:热门打卡景点|热门景点|网红(?:打卡)?景点|打卡景点|当地美食|特色美食|当地小吃|地方菜品)"
_HIGHLIGHT_LIST = re.compile(
    r"(?:行程(?:需|需要)?优化[:：]?)?(?:[①1][.、]?)?(?:请)?(?:帮我)?"
    r"(?:在(?:你提供的|现有的?|已有的?|当前的?|这份)?行程[里中上])?"
    r"(?:说明|标出|标注|列出|展示|补充)(?:一下)?(?:每天的?|当天的?)?"
    + _HIGHLIGHT_TOPIC + r"(?:(?:[、，,和及]|以及)" + _HIGHLIGHT_TOPIC + r")*(?:这些信息|的信息|清单|名单)?[。！!]?"
)


def _explicit_highlight_list(text):
    """Match requests that only ask to label existing stops or list dishes."""
    if not _HIGHLIGHT_LIST.fullmatch("".join(text.split())):
        return None
    spots = "景点" in text
    foods = any(term in text for term in ("美食", "小吃", "菜品"))
    if spots and foods:
        return "both"
    return "spots" if spots else "foods"


async def revision_highlights_node(state):
    from app.planning.highlight_lookup import complete_requested_highlights

    scope = state.revision_highlight_list
    plan = deepcopy(state.final_plan or state.revision_base_plan)
    await complete_requested_highlights(plan, state.model_dump(), want_spots=scope != "foods", want_foods=scope != "spots")
    return {"final_plan": plan}


def make_revision_prepare_node(model_name=None):
    async def prepare(state: TravelPlanState):
        notes = state.revision_user_message or state.modification_notes or ""
        turns = notes.split("【用户补充】")
        latest = turns[-1].strip()
        displayed = state.final_plan or state.revision_base_plan or {}
        date_request = date_only_request(latest)
        if date_request:
            dates = await apply_trip_dates(state, displayed, date_request)
            if len(displayed.get("days") or []) == dates["days"]:
                return {**dates, "revision_time_only": True, "revision_details_only": False,
                        "revision_highlight_list": None, "final_plan": dates["revision_base_plan"]}
            return {**dates, "revision_time_only": False, "revision_details_only": False,
                    "revision_highlight_list": None, "revision_needs_search": False}
        if displayed.get("days") and len(turns) == 1 and (scope := _explicit_highlight_list(latest)):
            return {"revision_highlight_list": scope}
        stops = displayed_stops(state)
        requirements = state.stop_time_requirements
        recovered = {}
        if requirements is None:
            # An older paused checkpoint can contain the user's earlier answers only as text.
            requirements = saved_stop_times(displayed)
            previous_answers = []
            for earlier in turns[:-1]:
                historical, _ = explicit_stop_times(earlier, stops)
                previous_answers.extend(historical)
                for r in historical:
                    requirements = replace_stop_time(requirements, r.place, r.poi_id, r.day, r.field, r.clock)
            recovered = recover_misread_bookings(state, notes, previous_answers)
            displayed = recovered.get("final_plan", displayed)
        explicit_times, remaining = explicit_stop_times(latest, stops)
        for r in explicit_times:
            requirements = replace_stop_time(requirements, r.place, r.poi_id, r.day, r.field, r.clock)
        resume = normalized(latest).strip("。.!！") in {"继续", "继续安排", "提交并继续", "按我刚填的时间继续", "按刚才的时间继续"}
        waiting_for_transport = bool((state.final_plan or {}).get("transport_conflicts"))
        only_times = (bool(explicit_times) and not remaining) or (resume and bool(requirements) and waiting_for_transport)
        if displayed.get("days") and only_times and (state.final_plan or len(turns) == 1):
            plan = deepcopy(displayed)
            apply_stop_times(plan["days"], requirements)
            return {**recovered, "revision_time_only": True, "stop_time_requirements": requirements, "final_plan": plan,
                    "modification_issue": "none", "modification_concern": None, "revision_needs_search": False}

        llm = build_structured_llm(RevisionSearchIntent, provider="deepseek", model=model_name or os.getenv("PLANNING_AGENT_MODEL"),
                                   temperature=0, thinking=True)
        result = await ainvoke_structured(llm, [("system",
            "明确改整趟旅行日期时提取 trip_dates，省略年份时按原行程年份理解；其他日期不要写入。"
            "补充天气、推荐同一间民宿、完善住处到景点的交通属于行程资料，填对应的refresh_weather、lodging_query和details_only。"
            "这些要求由天气查询、住宿地图搜索和交通服务处理。住处不加入景点搜索词。"
            "分析用户是在已有行程上补充说明，还是要改动路线。仅要求列出已有行程中的网红打卡点、当地菜品或小吃时，"
            "在highlight_list填写spots、foods或both，不搜新地点，也不找餐馆。若还要求增删或更换地点、调整时刻、饮食约束、推荐具体店铺"
            "或采用新攻略，则highlight_list留空。需要新增或替换景点时才搜索新景点；仅改时间或顺序不需要。"
            "生成最多6条具体地点或类型搜索词，不返回整段要求。explicit_places、excluded_places只能引用用户原话中"
            "实际出现的地点名称，严禁把你推荐的地点当成用户点名。热门要求可提出城市代表地标搜索词。"
            "本轮有明确的景点或餐馆离开时刻、最迟到达或取消这些要求时写入stop_time_changes。"
            "这些不属于整个行程的起终点修改，也不是预约。询问、举例、预测、建议的时刻不是用户承诺。"),
            ("human", f"城市：{state.destination}\n当前行程日期：{state.travel_start_date} 至 {state.travel_end_date}\n用户原话：{latest}\n当前地点："
             + "、".join(next(iter(visits.values()))[0] for visits in stops.values()))])
        detail_updates = {}
        if result.trip_dates and normalized(result.trip_dates.evidence) in normalized(latest) and result.trip_dates.evidence.strip():
            detail_updates = await apply_trip_dates(state, displayed, result.trip_dates)
            displayed = detail_updates["revision_base_plan"]
        if result.refresh_weather or result.lodging_query or result.details_only:
            plan = deepcopy(displayed)
            if result.refresh_weather and not detail_updates and state.travel_start_date and state.travel_end_date:
                from app.planning.helpers import refresh_plan_weather
                detail_updates.update(await refresh_plan_weather(plan, state.destination, state.travel_start_date, state.travel_end_date))
                plan.update(detail_updates)
            if result.lodging_query:
                from app.planning.stay import recommend_stay
                await recommend_stay(plan, result.lodging_query.strip() or "住宿", state.destination)
            detail_updates["revision_base_plan"] = plan
            if result.details_only and not detail_updates.get("revision_dates_changed") and plan.get("days") and not (result.requests_restaurants or result.needs_search or result.explicit_places or explicit_times
                    or result.appointment_changes or result.stop_time_changes or result.excluded_places or result.travel_start_endpoint
                    or result.travel_end_endpoint or result.transport_preference or result.strict_transport is not None):
                if result.highlight_list:
                    from app.planning.highlight_lookup import complete_requested_highlights
                    await complete_requested_highlights(plan, state.model_dump(), want_spots=result.highlight_list != "foods", want_foods=result.highlight_list != "spots")
                return {**detail_updates, "revision_details_only": True, "final_plan": plan}
        explicit = [name for name in result.explicit_places if name and name in notes]
        excluded = [name for name in result.excluded_places if name and name in notes]
        other_changes = result.model_dump(exclude_defaults=True, exclude={"highlight_list", "explicit_places"})
        if displayed.get("days") and len(turns) == 1 and result.highlight_list and not explicit_times and not other_changes:
            return {"revision_highlight_list": result.highlight_list}
        search = result.needs_search
        queries = list(dict.fromkeys([*explicit, *result.queries]))[:6]
        if search and not queries:
            queries = [f"{state.destination}热门景点", f"{state.destination}城市地标"]
        changes = result.model_dump(include={"travel_start_endpoint", "travel_end_endpoint", "endpoint_departure_time",
                                    "endpoint_arrival_deadline", "transport_preference", "strict_transport",
                                    "start_endpoint_day", "end_endpoint_day"}, exclude_none=True)
        endpoint_notes = normalized(" ".join(remaining))
        for change in result.stop_time_changes:
            evidence = normalized(change.evidence)
            place = resolve_stop(stops, change.place, change.day)
            if (not place or evidence not in normalized(latest) or normalized(change.place) not in evidence
                    or not explicit_change_evidence(change)):
                continue
            clock = read_clock(change.clock)
            if clock is None:
                if change.clock is not None or not re.search(r"取消|不限|不再|不限制|不要求|随意", evidence):
                    continue
            elif not mentions_clock(evidence, clock):
                continue
            requirements = replace_stop_time(requirements, *place, change.day, change.field, clock)
            endpoint_notes = endpoint_notes.replace(evidence, "")
        for field in ("travel_start_endpoint", "travel_end_endpoint"):
            if changes.get(field) and normalized(changes[field]) not in endpoint_notes:
                changes.pop(field)
        if explicit_times or result.stop_time_changes:
            for field in ("endpoint_departure_time", "endpoint_arrival_deadline"):
                if field in changes and not mentions_clock(endpoint_notes, changes[field]):
                    changes.pop(field)
        constraints = list(recovered.get("effective_constraints", state.effective_constraints))
        for change in result.appointment_changes:
            if change.evidence not in latest or change.place not in {p["name"] for p in state.pois}:
                continue
            if not any(word in change.evidence for word in ("预约", "改约", "订位", "预订", "预定")):
                continue
            # Retain unrelated clauses in a combined requirement such as
            # “甲馆必须去，预约 09:45，之后去乙园”.
            retained = []
            for constraint in constraints:
                value = str(constraint.get("value_text") or "")
                if change.place not in value or not any(token in value for token in ("预约", "提前到达", "固定时间")):
                    retained.append(constraint)
                    continue
                clauses = re.split(r"[，,；;。]", value)
                other = [c for c in clauses if not any(token in c for token in ("预约", "提前", "固定时间"))]
                if other:
                    retained.append({**constraint, "value_text": "，".join(other)})
            constraints = retained
            if change.booking_time is not None:
                value = f"{change.place}预约 {change.booking_time:%H:%M}"
                if change.arrival_lead_minutes is not None:
                    value += f"，提前{change.arrival_lead_minutes}分钟到达"
                constraints.append({"category": "schedule_preference", "polarity": "require", "value_text": value})
        if result.appointment_changes:
            changes["effective_constraints"] = constraints
        return {**recovered, **changes, **detail_updates, "revision_details_only": False, "revision_time_only": False, "stop_time_requirements": requirements,
                "revision_requests_restaurants": result.requests_restaurants,
                "revision_needs_search": search, "revision_search_queries": queries,
                "revision_explicit_places": explicit,
                "revision_excluded_names": list(dict.fromkeys([*state.revision_excluded_names, *excluded]))}
    return prepare


async def revision_search_node(state: TravelPlanState):
    if state.revision_search_round >= 2:
        raise RevisionCandidatesUnavailable()
    known = {p["name"] for p in state.pois}
    unknown = [s["name"] for d in state.route for s in d.get("spots", []) if s["name"] not in known]
    queries = list(dict.fromkeys([*state.missing_places, *unknown, *state.revision_search_queries]))[:6]
    if not queries:
        queries = [f"{state.destination}热门景点", f"{state.destination}城市地标"]
    try:
        pages = await asyncio.gather(*(search_attraction_pois_async(
            state.destination or "", amap_key(), keywords=q, types="",
            page=2 if q in state.revision_searched_queries else 1,
        ) for q in queries))
    except Exception as exc:
        raise RevisionSearchFailure() from exc
    discovered = [spot for page in pages for raw in page if (spot := poi_to_spot(raw))]
    excluded = set(state.revision_excluded_names) | excluded_poi_names(
        [*state.pois, *discovered], state.effective_constraints)
    excluded = {name for name in excluded if name}
    # Match explicit abbreviated exclusions against provider-qualified names too.
    eligible = [p for p in [*state.pois, *discovered]
                if not any(name in p["name"] for name in excluded)]
    selected, seen_ids, seen_names = [], set(), set()
    protected = {s["name"] for d in state.route for s in d.get("spots", [])}
    discovered_names = {p["name"] for p in discovered}
    def priority(p):
        if p["name"] in protected or any(n in p["name"] for n in state.revision_explicit_places):
            return 0
        # New search results must not be crowded out by a full old candidate list.
        return 1 if p["name"] in discovered_names else 2
    for poi in sorted(eligible, key=priority):
        poi_id = poi.get("id")
        name_key = "".join(poi["name"].split()).casefold()
        if (poi_id and poi_id in seen_ids) or name_key in seen_names:
            continue
        if poi_id:
            seen_ids.add(poi_id)
        seen_names.add(name_key)
        selected.append(poi)
    return {"pois": selected[:60], "revision_search_round": state.revision_search_round + 1,
            "revision_needs_search": not any(p["name"] in discovered_names for p in selected[:60]), "modification_issue": "none",
            "revision_searched_queries": list(dict.fromkeys([*state.revision_searched_queries, *queries])),
            "modification_concern": None, "missing_places": [],
            "history": state.history + [f"已补充搜索景点，第{state.revision_search_round + 1}轮，验证{len(discovered)}个地点"]}


def revision_issue_kind(state: TravelPlanState) -> str:
    known = {p["name"] for p in state.pois}
    unknown = [s["name"] for d in state.route for s in d.get("spots", []) if s["name"] not in known]
    concern = state.modification_concern or ""
    if unknown or state.modification_issue == "candidate_gap" or re.search(r"候选池|扩充.*景点|未收录|checkpoint", concern, re.I):
        return "search"
    if state.modification_issue == "execution_failed":
        raise RevisionSearchFailure()
    return "choice" if concern or state.modification_issue == "needs_user_choice" else "review"


def revision_choice_node(state: TravelPlanState):
    question = state.modification_concern or "这次调整你更希望保留哪些安排？"
    answer = interrupt({"question": question, "missing_fields": ["modification_notes"],
                        "input_schema": {"type": "string", "minLength": 1}})
    notes = f"{state.modification_notes or ''}\n【用户补充】{str(answer).strip()}"
    return {"modification_concern": None, "modification_issue": "none",
            "modification_notes": notes,
            "revision_user_message": f"{state.revision_user_message}\n【用户补充】{str(answer).strip()}", "route_modify_opinion": f"【用户修改意见】{notes}"}


def revision_dates_node(state: TravelPlanState):
    start, end = state.travel_start_date, state.travel_end_date
    if start and end and end >= start:
        return {}
    answer = interrupt({"question": "这次旅行从哪天开始、哪天结束？", "missing_fields": ["start_date", "end_date"],
                        "input_schema": {"type": "string", "format": "date-range"}})
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", str(answer))
    start = parse_iso_date(dates[0]) if dates else None
    end = parse_iso_date(dates[1]) if len(dates) > 1 else None
    if not start or not end or end < start:
        # Loop within the graph to request a fresh interaction rather than fail a valid Run.
        return {"travel_start_date": None, "travel_end_date": None}
    return {"travel_start_date": start, "travel_end_date": end, "days": (end-start).days+1}
