"""历史行程 API。"""

from __future__ import annotations

import asyncio
import copy
import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from fastapi.responses import Response, StreamingResponse

from app.api.runtime_availability import require_model_runtime
from app.core.auth import decode_token
from app.core.database import get_conn
from app.core.memory import list_itineraries, list_itineraries_page, load_itinerary
from app.planning.day_themes import project_legacy_day_themes
from app.planning.restaurant_enrichment import route_fingerprint
from app.planning.saved_details import progress, refresh_details
from app.planning.transport import query_transport_leg
from app.planning.transport_schedule import recheck_saved_transport
from app.planning.tip_enrichment import load_tip_enrichment
from app.runtime.container import manager, scheduler
from app.runtime.models import RunKind, concurrency_key
from app.runtime.repositories import utcnow

router = APIRouter(prefix="/api/history", tags=["history"])


def _require_user(authorization: str | None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "未登录")
    user_id = decode_token(authorization[7:])
    if not user_id:
        raise HTTPException(401, "token 无效或已过期")
    return user_id


def _owned_itinerary(plan_id: str, user_id: str, conn):
    row = conn.execute("SELECT user_id FROM itineraries WHERE id=?", (plan_id,)).fetchone()
    if not row:
        raise HTTPException(404, "行程不存在")
    if row["user_id"] != user_id:
        raise HTTPException(403, "无权访问")
    data = load_itinerary(plan_id, conn)
    if not data:
        raise HTTPException(404, "行程不存在")
    return data


def _tip_run_status(plan_id: str, fingerprint: str, conn) -> str | None:
    """Find the newest independent tip run for this immutable route version."""
    rows = conn.execute(
        "SELECT status,request_snapshot_json FROM runs WHERE kind='spot_tips' ORDER BY created_at DESC"
    ).fetchall()
    for row in rows:
        try:
            snapshot = json.loads(row["request_snapshot_json"])
        except (TypeError, json.JSONDecodeError):
            continue
        if snapshot.get("itinerary_id") == plan_id and snapshot.get("route_fingerprint") == fingerprint:
            return str(row["status"])
    return None


def _project_tip_enrichment(data: dict, user_id: str, conn) -> dict:
    """Overlay themes and route-versioned tips without changing persisted JSON."""
    projected = copy.deepcopy(data)
    plan = projected["plan"]
    project_legacy_day_themes(plan)
    fingerprint = route_fingerprint(plan)
    enrichment = load_tip_enrichment(projected["id"], user_id, fingerprint, conn)
    tips = (enrichment or {}).get("tips") or {}
    has_tips = bool(tips)
    for day in plan.get("days") or []:
        for item in day.get("timeline") or []:
            if item.get("type") == "attraction":
                item["tip"] = tips.get(str(item.get("name") or "")) or None
    run_status = _tip_run_status(projected["id"], fingerprint, conn)
    # A historical empty payload came from the former in-graph fallback.  It
    # is not a useful completed enrichment and must remain retryable.
    plan["tip_status"] = "succeeded" if has_tips else (
        "failed" if run_status == "succeeded" else (run_status or "unavailable")
    )
    plan["tip_route_fingerprint"] = fingerprint
    return projected


@router.get("")
def get_history(
    authorization: str | None = Header(default=None),
    limit: int | None = Query(default=None, ge=1, le=20),
    cursor: str | None = Query(default=None),
):
    user_id = _require_user(authorization)
    if limit is None:
        with get_conn() as conn:
            items = list_itineraries(user_id, conn)
        return items
    cursor_parts = None
    if cursor:
        try:
            created_at, itinerary_id = cursor.rsplit("|", 1)
            if not created_at or not itinerary_id:
                raise ValueError
            cursor_parts = (created_at, itinerary_id)
        except ValueError as exc:
            raise HTTPException(400, "历史记录游标无效") from exc
    with get_conn() as conn:
        items, next_cursor = list_itineraries_page(
            user_id, conn, limit=limit, cursor=cursor_parts
        )
    return {
        "items": items,
        "next_cursor": "|".join(next_cursor) if next_cursor else None,
    }


@router.get("/{plan_id}")
def get_itinerary(plan_id: str, authorization: str | None = Header(default=None)):
    user_id = _require_user(authorization)
    with get_conn() as conn:
        data = _owned_itinerary(plan_id, user_id, conn)
        refresh_details(data["plan"], data.get("planner_state"))
        data["transport_progress"] = progress(data["plan"])
        return _project_tip_enrichment(data, user_id, conn)


@router.get("/{plan_id}/export")
def export_itinerary_day(plan_id: str, day: int | None = Query(default=None, ge=1),
                         format: Literal["pdf", "png"] = "pdf",
                         authorization: str | None = Header(default=None)):
    from app.planning.journal import render_journal

    owner = _require_user(authorization)
    with get_conn() as conn:
        data = _owned_itinerary(plan_id, owner, conn)
        refresh_details(data["plan"], data.get("planner_state"))
        plan = _project_tip_enrichment(data, owner, conn)["plan"]
    selected = []
    for index, item in enumerate(plan.get("days") or [], 1):
        try:
            number = int(item.get("day") or index)
        except (ValueError, TypeError):
            number = index
        if day is None or number == day:
            selected.append((number, item))
    if not selected:
        raise HTTPException(404, "找不到这一天的行程" if day is not None else "暂无可导出的行程")
    try:
        content = render_journal(plan, selected, format, whole_trip=day is None)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    scope = "trip" if day is None else f"day-{day}"
    return Response(content, media_type="application/pdf" if format == "pdf" else "image/png",
                    headers={"Content-Disposition": f'attachment; filename="itinerary-{scope}.{format}"',
                             "Cache-Control": "private, no-store"})


@router.delete("/{plan_id}")
def delete_itinerary(plan_id: str, authorization: str | None = Header(default=None)):
    owner = _require_user(authorization)
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _owned_itinerary(plan_id, owner, conn)
        conn.execute("UPDATE runs SET result_itinerary_id=NULL WHERE result_itinerary_id=? AND user_id=?",
                     (plan_id, owner))
        conn.execute("DELETE FROM itineraries WHERE id=? AND user_id=?", (plan_id, owner))
    return {"deleted_id": plan_id}


class TransportStart(BaseModel):
    mode: Literal["continue", "restart"]
    lock_version: int = Field(ge=1)


class TransportStep(BaseModel):
    attempt_id: str = Field(min_length=1, max_length=100)
    lock_version: int = Field(ge=1)


def _check_version(data, version):
    if data["lock_version"] != version:
        raise HTTPException(409, "行程已修改，请重新打开当前版本")


def _store_plan(conn, data):
    conn.execute("UPDATE itineraries SET plan_json=? WHERE id=? AND lock_version=?",
                 (json.dumps(data["plan"], ensure_ascii=False), data["id"], data["lock_version"]))


@router.post("/{plan_id}/weather")
async def refresh_weather(plan_id: str, authorization: str | None = Header(default=None)):
    from app.planning.helpers import parse_iso_date, refresh_plan_weather

    owner = _require_user(authorization)
    with get_conn() as conn:
        original = _owned_itinerary(plan_id, owner, conn)
    plan = original["plan"]
    start, end = parse_iso_date(plan.get("start_date")), parse_iso_date(plan.get("end_date"))
    if not plan.get("destination") or not start or not end or end < start:
        raise HTTPException(422, "请先确定目的地及出行日期")
    weather = await refresh_plan_weather(plan, plan["destination"], start, end)
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        latest = _owned_itinerary(plan_id, owner, conn)
        _check_version(latest, original["lock_version"])
        latest["plan"].update(weather)
        conn.execute("UPDATE itineraries SET plan_json=?,lock_version=lock_version+1 WHERE id=? AND lock_version=?",
                     (json.dumps(latest["plan"], ensure_ascii=False), plan_id, latest["lock_version"]))
        refresh_details(latest["plan"], latest["planner_state"])
        return {"plan": _project_tip_enrichment(latest, owner, conn)["plan"]}


def _transport_response(data, attempt_id, queue):
    return {"plan": data["plan"], **progress(data["plan"]), "lock_version": data["lock_version"],
            "attempt_id": attempt_id, "done": not queue}


@router.post("/{plan_id}/transport/start")
def start_transport(plan_id: str, req: TransportStart, authorization: str | None = Header(default=None)):
    owner = _require_user(authorization)
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        data = _owned_itinerary(plan_id, owner, conn)
        _check_version(data, req.lock_version)
        refresh_details(data["plan"], data["planner_state"], restart=req.mode == "restart")
        queue = [[day_idx, leg_idx, leg["leg_id"]] for day_idx, day in enumerate(data["plan"].get("days") or [])
                 for leg_idx, leg in enumerate(day["transport_legs"]) if leg.get("status") not in {"verified", "partial"}]
        attempt_id = str(uuid.uuid4())
        conn.execute("INSERT OR REPLACE INTO itinerary_transport_attempts "
                     "(itinerary_id,attempt_id,lock_version,queue_json) VALUES(?,?,?,?)",
                     (plan_id, attempt_id, req.lock_version, json.dumps(queue)))
        _store_plan(conn, data)
        return _transport_response(data, attempt_id, queue)


def _load_attempt(conn, plan_id, owner, req):
    conn.execute("BEGIN IMMEDIATE")
    data = _owned_itinerary(plan_id, owner, conn)
    _check_version(data, req.lock_version)
    attempt = conn.execute("SELECT * FROM itinerary_transport_attempts WHERE itinerary_id=? AND attempt_id=? "
                           "AND lock_version=?", (plan_id, req.attempt_id, req.lock_version)).fetchone()
    if not attempt:
        raise HTTPException(409, "本轮交通补查已结束")
    return data, attempt, json.loads(attempt["queue_json"])


def _queued_leg(plan, entry):
    day_idx, leg_idx, fingerprint = entry
    leg = plan["days"][day_idx]["transport_legs"][leg_idx]
    if leg["leg_id"] != fingerprint:
        raise HTTPException(409, "路段已变化，请重新开始补查")
    return leg


@router.post("/{plan_id}/transport/next")
async def next_transport(plan_id: str, req: TransportStep, request: Request,
                         authorization: str | None = Header(default=None)):
    owner = _require_user(authorization)
    with get_conn() as conn:
        data, attempt, queue = _load_attempt(conn, plan_id, owner, req)
        if not queue:
            return _transport_response(data, req.attempt_id, queue)
        if attempt["lease_until"] > time.time():
            raise HTTPException(409, "当前路段正在查询")
        lease = str(uuid.uuid4())
        conn.execute("UPDATE itinerary_transport_attempts SET lease_token=?,lease_until=? WHERE itinerary_id=?",
                     (lease, time.time() + 90, plan_id))
        leg = _queued_leg(data["plan"], queue[0])
    try:
        answer = await query_transport_leg(leg)
        if await request.is_disconnected():
            raise HTTPException(409, "页面已关闭，本段未保存")
        with get_conn() as conn:
            data, attempt, queue = _load_attempt(conn, plan_id, owner, req)
            if attempt["lease_token"] != lease:
                raise HTTPException(409, "当前路段已重新查询")
            target = _queued_leg(data["plan"], queue[0])
            target.clear()
            target.update(answer)
            recheck_saved_transport(data["plan"], data.get("planner_state") or {})
            queue = queue[1:]
            _store_plan(conn, data)
            conn.execute("UPDATE itinerary_transport_attempts SET queue_json=?,lease_token=NULL,lease_until=0 "
                         "WHERE itinerary_id=?", (json.dumps(queue), plan_id))
            return _transport_response(data, req.attempt_id, queue)
    finally:
        with get_conn() as conn:
            conn.execute("UPDATE itinerary_transport_attempts SET lease_token=NULL,lease_until=0 "
                         "WHERE itinerary_id=? AND lease_token=?", (plan_id, lease))


class ReplanRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    search_query: str = Field(default="", max_length=256, description="用户明确要求补搜时填写")


@router.post("/{plan_id}/replan", dependencies=[Depends(require_model_runtime)])
async def replan_itinerary(plan_id: str, req: ReplanRequest, authorization: str | None = Header(default=None)):
    owner = _require_user(authorization)
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        data = _owned_itinerary(plan_id, owner, conn)
        existing = conn.execute("SELECT run_id FROM itinerary_replans WHERE itinerary_id=? AND request_id=?",
                                (plan_id, req.request_id)).fetchone()
        if existing:
            run_id = existing["run_id"]
        else:
            state = data.get("planner_state") or {}
            plan = data["plan"]
            inputs = ("query", "planning_instruction", "effective_constraints", "constraint_coverage",
                      "attraction_preference", "food_preference", "habit_preference", "trip_budget",
                      "trip_focus", "max_per_day", "travel_start_endpoint", "travel_end_endpoint",
                      "endpoint_departure_time", "endpoint_arrival_deadline", "start_endpoint_day", "end_endpoint_day",
                      "transport_preference", "strict_transport")
            snapshot = {key: state[key] for key in inputs if state.get(key) is not None}
            for key in ("transport_preference", "strict_transport", "travel_start_endpoint", "travel_end_endpoint"):
                if key in plan:
                    snapshot[key] = plan[key]
            for source_key, target_key, time_key, snapshot_time, snapshot_day in (
                ("transport_start", "travel_start_endpoint", "departure_time", "endpoint_departure_time", "start_endpoint_day"),
                ("transport_end", "travel_end_endpoint", "arrival_deadline", "endpoint_arrival_deadline", "end_endpoint_day"),
            ):
                endpoint = plan.get(source_key) or {}
                if endpoint.get("name"):
                    snapshot[target_key] = endpoint["name"]
                if endpoint.get(time_key):
                    snapshot[snapshot_time] = endpoint[time_key]
                if endpoint.get("day") is not None:
                    snapshot[snapshot_day] = endpoint["day"]
            snapshot.update(destination=plan.get("destination"), days=len(plan.get("days") or []),
                            travel_start_date=plan.get("start_date") or None, travel_end_date=plan.get("end_date") or None,
                            parent_plan_id=plan_id, replan_source_id=plan_id,
                            guide_sources=plan.get("guide_sources") or state.get("guide_sources") or [],
                            guide_refresh_query=req.search_query.strip())
            if not snapshot.get("query"):
                snapshot["query"] = conn.execute("SELECT query FROM itineraries WHERE id=?", (plan_id,)).fetchone()[0]
            origin = conn.execute("SELECT r.conversation_id FROM runs r JOIN conversations c ON c.id=r.conversation_id "
                                  "WHERE r.result_itinerary_id=? AND r.user_id=? AND c.user_id=? AND c.status='active' "
                                  "ORDER BY r.created_at DESC LIMIT 1", (plan_id, owner, owner)).fetchone()
            if origin:
                conversation = origin["conversation_id"]
            else:
                conversation = str(uuid.uuid4())
                now = utcnow()
                conn.execute("INSERT INTO conversations(id,user_id,title,last_viewed_at,created_at,updated_at) "
                             "VALUES(?,?,?,?,?,?)", (conversation, owner, f"重新规划{plan.get('destination') or '行程'}", now, now, now))
            run_id = str(uuid.uuid4())
            manager.runs.insert(conn, run_id=run_id, user_id=owner, kind=RunKind.TRAVEL_PLAN,
                                concurrency_key=concurrency_key(RunKind.TRAVEL_PLAN, run_id=run_id),
                                request_snapshot=snapshot, conversation_id=conversation)
            conn.execute("INSERT INTO itinerary_replans(itinerary_id,request_id,run_id) VALUES(?,?,?)",
                         (plan_id, req.request_id, run_id))
    run = manager.runs.get(owner, run_id)
    scheduler.notify()
    return {"run_id": run_id, "run": run, "status": run["status"]}


@router.post("/{plan_id}/tips", dependencies=[Depends(require_model_runtime)])
async def retry_itinerary_tips(plan_id: str, authorization: str | None = Header(default=None)):
    """Queue one user-requested retry for the route currently being displayed."""
    user_id = _require_user(authorization)
    with get_conn() as conn:
        data = _owned_itinerary(plan_id, user_id, conn)
        fingerprint = route_fingerprint(data["plan"])
        existing = load_tip_enrichment(plan_id, user_id, fingerprint, conn)
        if (existing or {}).get("tips"):
            return {"status": "succeeded", "cached": True}
        active_status = _tip_run_status(plan_id, fingerprint, conn)
        if active_status in {"queued", "running"}:
            return {"status": active_status, "cached": True}
    run = manager.create(
        user_id=user_id,
        kind=RunKind.SPOT_TIPS,
        itinerary_id=plan_id,
        request_snapshot={"itinerary_id": plan_id, "route_fingerprint": fingerprint},
    )
    await manager.publish_itinerary(
        plan_id,
        {"kind": "itinerary.tip_status_changed", "itinerary_id": plan_id, "status": "queued"},
    )
    scheduler.notify()
    return {"status": "queued", "cached": False, "run": run}


@router.get("/{plan_id}/tips/stream")
async def stream_itinerary_tips(plan_id: str, authorization: str | None = Header(default=None)):
    user_id = _require_user(authorization)
    with get_conn() as conn:
        _owned_itinerary(plan_id, user_id, conn)

    async def events() -> AsyncIterator[str]:
        async with manager.bridge.subscribe(f"itinerary:{plan_id}") as stream:
            async for item in stream:
                payload = json.dumps(item.payload, ensure_ascii=False)
                yield f"event: {item.kind}\ndata: {payload}\n\n"
                # Itinerary streams intentionally stay open after a terminal tip
                # job: the same detail page can receive a later manual retry.
                await asyncio.sleep(0)

    return StreamingResponse(
        events(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
