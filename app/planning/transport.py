"""Directed, date-specific itinerary legs for both planning and interactive lookups."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlencode

from app.core.amap_budget import AmapBudgetExhausted
from app.core.http import http_get_json_async
from app.planning.helpers import amap_key, haversine_km
from app.providers.amap.route_details import choose_option, route_options


class BudgetExhausted(Exception):
    pass


class MapNotConfigured(Exception):
    pass


@dataclass
class TransportBudget:
    max_attempts: int = 36
    max_seconds: float = 30
    started: float = field(default_factory=time.monotonic)
    logical_queries: int = 0
    cache_hits: int = 0
    network_attempts: int = 0

    @classmethod
    def configured(cls):
        return cls(int(os.getenv("TRANSPORT_MAX_ATTEMPTS", "36")), float(os.getenv("TRANSPORT_MAX_SECONDS", "30")))

    def remaining(self):
        return self.max_seconds - (time.monotonic() - self.started)

    def reserve(self):
        if self.network_attempts >= self.max_attempts or self.remaining() <= 0:
            raise BudgetExhausted()
        self.network_attempts += 1

    def stats(self):
        return {k: getattr(self, k) for k in ("logical_queries", "cache_hits", "network_attempts")}


def location(value):
    try:
        if isinstance(value, str):
            lng, lat = map(float, value.split(","))
        else:
            lng, lat = float(value["lng"]), float(value["lat"])
        if math.isfinite(lng) and math.isfinite(lat) and -180 <= lng <= 180 and -90 <= lat <= 90:
            return {"lng": lng, "lat": lat}
    except (TypeError, AttributeError, ValueError, KeyError):
        pass
    return None


def _point_id(point):
    return point.get("poi_id") or point.get("id") or point["name"]


def day_endpoint(plan, day, key):
    point = day.get(key, plan.get(key)) or {}
    if isinstance(point, dict) and point.get("name"):
        scope = point.get("day")
        if scope == -1:
            scope = len(plan.get("days") or [])
        if not scope or day.get("day") == scope:
            return point
    hotel = plan.get("hotel_location") or {}
    if key == "transport_start" and hotel.get("name") and location(hotel):
        return {"name": hotel["name"], "poi_id": hotel.get("poi_id"), "location": location(hotel)}
    return {}


def build_transport_legs(plan: dict, day: dict) -> list[dict]:
    points = [p for p in day.get("timeline") or [] if isinstance(p, dict) and p.get("type") != "note" and p.get("name")]
    if not points:
        return []
    origin = day_endpoint(plan, day, "transport_start")
    destination = day_endpoint(plan, day, "transport_end")
    if location(origin.get("location")) and origin.get("name") != points[0]["name"] and _point_id(origin) != _point_id(points[0]):
        points.insert(0, origin)
    if location(destination.get("location")) and _point_id(destination) != _point_id(points[-1]):
        points.append(destination)
    legs = []
    for left, right in zip(points, points[1:]):
        deadlines = [value for value in (right.get("arrival_deadline"), right.get("user_arrival_deadline")) if value]
        deadline = min(deadlines, default=None)
        fields = {
            "city": plan.get("destination"), "date": day.get("date"),
            "departure_time": left.get("end_time") or left.get("departure_time"),
            "target_time": right.get("start_time") or deadline,
            "booking_time": right.get("booking_time") or deadline,
            "arrival_deadline": deadline,
            "arrival_lead_minutes": right.get("arrival_lead_minutes", 0),
            "from_name": left["name"], "to_name": right["name"],
            "from_id": _point_id(left), "to_id": _point_id(right),
            "from_location": location(left.get("location")), "to_location": location(right.get("location")),
            "preference": plan.get("transport_preference") or "auto", "strict_transport": bool(plan.get("strict_transport")),
        }
        digest = hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        hotel = (plan.get("hotel_location") or {}).get("name")
        legs.append({**fields, "lodging_connection": bool(hotel and hotel in (left["name"], right["name"])),
                     "leg_id": digest[:32], "status": "pending", "mode": None,
                     "duration_minutes": None, "station_count": None, "transfers": None, "segments": [], "geometry": []})
    return legs


async def _request(path, params, budget):
    # HTTP cache identities include date, time and routing strategy. The callback
    # is invoked on every HTTP attempt, including HTTP retries, but never on hits.
    budget.logical_queries += 1
    url = "https://restapi.amap.com/v3/" + path + "?" + urlencode(params)
    for retry in range(2):
        if budget.remaining() <= 0:
            raise BudgetExhausted()
        attempted = False

        def before_attempt():
            nonlocal attempted
            if not params.get("key"):
                raise MapNotConfigured()
            budget.reserve()
            attempted = True

        try:
            data = await asyncio.wait_for(http_get_json_async(url, before_attempt=before_attempt), budget.remaining())
        except AmapBudgetExhausted as exc:
            # The separate deployment-wide quota rejected this reservation before the HTTP call.
            if attempted:
                budget.network_attempts -= 1
            raise BudgetExhausted() from exc
        except asyncio.TimeoutError as exc:
            raise BudgetExhausted() from exc
        if not attempted:
            budget.cache_hits += 1
        if data.get("infocode") not in {"10004", "10021"} and data.get("info") != "CUQPS_HAS_EXCEEDED_THE_LIMIT":
            return data
        if retry == 0 and budget.remaining() > 0.35 and budget.network_attempts < budget.max_attempts:
            await asyncio.sleep(.35)
        else:
            break
    return data


def _coordinate(loc):
    return f"{loc['lng']:.6f},{loc['lat']:.6f}"


async def query_transport_leg(leg: dict, *, budget=None) -> dict:
    budget = budget or TransportBudget.configured()
    base = dict(leg)
    base.pop("walking_alternative_minutes", None)
    base.pop("reason", None)
    if not all((leg.get("from_location"), leg.get("to_location"), leg.get("city"))):
        return {**base, "status": "pending", "reason": "地点坐标或城市待确认"}
    try:
        key = amap_key()
    except RuntimeError:
        key = ""  # Valid local cache entries remain usable without a credential.
    preference = leg.get("preference") or "auto"
    strict = bool(leg.get("strict_transport"))
    modes = ["walking", "transit"]
    if preference in {"metro", "transit", "less_walking"}:
        modes.reverse()
    if preference == "driving":
        modes.insert(0, "driving")
    if strict and preference in {"metro", "transit", "walking", "driving"}:
        modes = ["transit" if preference == "metro" else preference]
    options, reason = [], None
    for mode in modes:
        params = {"origin": _coordinate(leg["from_location"]), "destination": _coordinate(leg["to_location"]),
                  "key": key, "output": "JSON", "city": leg["city"]}
        # The exact request includes the departure context even for walking,
        # where the provider returns a distance-based estimate.
        if leg.get("date"):
            params["date"] = leg["date"]
        if leg.get("departure_time"):
            params["time"] = leg["departure_time"]
        path = "direction/" + ("transit/integrated" if mode == "transit" else mode)
        if mode == "transit":
            params.update(cityd=leg["city"], strategy="3" if preference == "less_walking" else "0", extensions="all")
        try:
            result = await _request(path, params, budget)
            options.extend(route_options(result, mode))
            if str(result.get("status")) != "1":
                reason = "地图服务暂时不可用"
        except BudgetExhausted:
            reason = "本次交通查询已到上限"
            # The next mode may already be cached, even at the attempt cap.
        except MapNotConfigured:
            reason = "地图服务未配置"
        except (OSError, RuntimeError, ValueError):
            reason = "地图服务暂时不可用"
    chosen = choose_option(options, preference, strict)
    if not chosen:
        if (not reason and strict and preference in {"metro", "transit"} and leg.get("lodging_connection")
                and haversine_km(leg["from_location"], leg["to_location"]) <= 1):
            walk = await query_transport_leg({**leg, "preference": "walking"}, budget=budget)
            if walk["status"] == "verified" and walk.get("duration_minutes") is not None:
                base["walking_alternative_minutes"] = walk["duration_minutes"]
        return {**base, "status": "pending" if reason else "unavailable", "reason": reason or "该时段没有符合要求的路线"}
    result = {**base, **chosen, "source": "高德地图", "checked_at": datetime.now(timezone.utc).isoformat()}
    if chosen["mode"] in {"metro", "transit"} and not leg.get("departure_time"):
        result.update(status="partial", reason="出发时刻待确认，班次需复核")
    return result


async def resolve_endpoint(name, city, pois, budget):
    if not name:
        return None
    matches = [p for p in pois if p.get("name") == name and location(p.get("location"))]
    if not matches:
        try:
            data = await _request("place/text", {"keywords": name, "city": city, "citylimit": "true",
                                  "offset": 5, "key": amap_key(), "output": "JSON"}, budget)
        except (BudgetExhausted, MapNotConfigured, RuntimeError, OSError, ValueError):
            return None
        matches = [p for p in data.get("pois", []) if p.get("name") == name and location(p.get("location"))]
    if len(matches) != 1:
        return None
    poi = matches[0]
    return {"name": name, "poi_id": _point_id(poi), "location": location(poi["location"])}
