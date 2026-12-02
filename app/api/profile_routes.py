"""Structured travel-memory profile APIs."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from app.core.auth import decode_token
from app.core.database import get_conn
from app.core.travel_memory import MemoryNotFound, MemoryRepository


router = APIRouter(prefix="/api", tags=["profile"])
memories = MemoryRepository()


MemoryCategory = Literal[
    "attraction_preference", "food_preference", "dietary_requirement",
    "travel_pace", "budget_style", "transport_preference",
    "accommodation_preference", "schedule_preference", "companion_context",
    "accessibility_need", "destination_history", "other_travel_preference",
]
MemoryPolarity = Literal["prefer", "avoid", "require", "fact"]
MemoryScope = Literal["global", "destination", "companion", "destination_companion"]


class MemoryCreate(BaseModel):
    category: MemoryCategory
    value_text: str = Field(min_length=1, max_length=500)
    polarity: MemoryPolarity = "fact"
    scope_type: MemoryScope = "global"
    scope_key: dict[str, str] = Field(default_factory=dict)


class MemoryPatch(BaseModel):
    category: MemoryCategory | None = None
    value_text: str | None = Field(default=None, min_length=1, max_length=500)
    polarity: MemoryPolarity | None = None
    scope_type: MemoryScope | None = None
    scope_key: dict[str, str] | None = None


def _require_user(authorization: str | None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "未登录")
    user_id = decode_token(authorization[7:])
    if not user_id:
        raise HTTPException(401, "token 无效或已过期")
    return user_id


@router.get("/profile")
def get_profile(authorization: str | None = Header(default=None)):
    user_id = _require_user(authorization)
    facts = memories.list(user_id, statuses={"active", "candidate"})
    with get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM itineraries WHERE user_id=?", (user_id,)
        ).fetchone()
        city_count = conn.execute(
            "SELECT COUNT(*) FROM manual_city_footprints WHERE user_id=?", (user_id,)
        ).fetchone()[0]
    return {
        "revision": memories.revision(user_id),
        "active_facts": [item for item in facts if item["status"] == "active"],
        "candidate_facts": [item for item in facts if item["status"] == "candidate"],
        "trip_count": int(row["n"] if row else 0),
        "footprint_city_count": city_count,
    }


@lru_cache(maxsize=1)
def _city_catalog():
    path = Path(__file__).resolve().parents[2] / "frontend/assets/footprints/catalog.json"
    return json.loads(path.read_text(encoding="utf-8"))["cities"]


def _footprint_state(conn, owner):
    city_ids = [row[0] for row in conn.execute(
        "SELECT city_id FROM manual_city_footprints WHERE user_id=? ORDER BY city_id", (owner,)
    )]
    cities = _city_catalog()
    return {
        "city_ids": city_ids,
        "province_ids": sorted({cities[c]["province"] for c in city_ids}),
        # This milestone accepts manual marks only. They never count as actual trips.
        "recorded_trip_count": 0,
    }


@router.get("/footprints")
def get_footprints(authorization: str | None = Header(default=None)):
    owner = _require_user(authorization)
    with get_conn() as conn:
        return _footprint_state(conn, owner)


@router.put("/footprints/{city_id}")
def light_city(city_id: str, authorization: str | None = Header(default=None)):
    owner = _require_user(authorization)
    if city_id not in _city_catalog():
        raise HTTPException(422, "请选择目录中的城市")
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO manual_city_footprints(user_id, city_id) VALUES(?, ?) "
            "ON CONFLICT(user_id, city_id) DO NOTHING", (owner, city_id)
        )
        return _footprint_state(conn, owner)


@router.delete("/footprints/{city_id}")
def unlight_city(city_id: str, authorization: str | None = Header(default=None)):
    owner = _require_user(authorization)
    with get_conn() as conn:
        conn.execute("DELETE FROM manual_city_footprints WHERE user_id=? AND city_id=?", (owner, city_id))
        return _footprint_state(conn, owner)


@router.post("/memories", status_code=201)
def create_memory(
    body: MemoryCreate,
    authorization: str | None = Header(default=None),
):
    try:
        return memories.create(
            _require_user(authorization),
            **body.model_dump(),
            status="active",
            source_kind="manual",
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/memories/{fact_id}")
def update_memory(
    fact_id: str,
    body: MemoryPatch,
    authorization: str | None = Header(default=None),
):
    try:
        return memories.replace(
            _require_user(authorization), fact_id, **body.model_dump(exclude_none=True)
        )
    except MemoryNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/memories/{fact_id}/approve")
def approve_memory(
    fact_id: str,
    authorization: str | None = Header(default=None),
):
    try:
        return memories.approve(_require_user(authorization), fact_id)
    except MemoryNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete("/memories/{fact_id}")
def delete_memory(
    fact_id: str,
    authorization: str | None = Header(default=None),
):
    try:
        return memories.delete(_require_user(authorization), fact_id)
    except MemoryNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
