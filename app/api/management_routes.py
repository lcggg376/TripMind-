"""User-managed travel records for a saved itinerary."""
from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from app.core.auth import decode_token
from app.core.database import get_conn
from app.core.memory import load_itinerary, update_plan_json

router = APIRouter()
Category = Literal["places", "transport", "dining", "reservations", "expenses", "packing"]


class ManagementItem(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=200)
    day: int | None = Field(default=None, ge=1, le=100)
    detail: str = Field(default="", max_length=2000)
    amount: str = Field(default="", max_length=80)
    packed: bool = False


class ManagementUpdate(BaseModel):
    items: list[ManagementItem] = Field(max_length=300)


@router.put("/api/plan/{plan_id}/management/{category}")
def update_management(plan_id: str, category: Category, request: ManagementUpdate,
                      authorization: str | None = Header(default=None)):
    user_id = decode_token(authorization[7:]) if authorization and authorization.startswith("Bearer ") else None
    if not user_id:
        raise HTTPException(401, "需要登录")
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        owner = conn.execute("SELECT user_id FROM itineraries WHERE id=?", (plan_id,)).fetchone()
        if not owner:
            raise HTTPException(404, "行程不存在")
        if owner["user_id"] != user_id:
            raise HTTPException(403, "无权访问")
        data = load_itinerary(plan_id, conn)
        plan = data["plan"]
        management = dict(plan.get("management") or {})
        management[category] = [item.model_dump() for item in request.items]
        plan["management"] = management
        if not update_plan_json(plan_id, user_id, plan, conn, expected_lock_version=data["lock_version"]):
            raise HTTPException(409, "行程已更新，请刷新后重试")
    return {"plan": plan}
