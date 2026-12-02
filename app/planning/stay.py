"""Resolve one shared lodging recommendation and project older tagged day headings."""
import re

from app.planning.day_themes import build_day_theme
from app.planning.helpers import haversine_km
from app.planning.transport import location


def _stay_from_stop(stop):
    return {"name": stop["name"], "address": stop.get("address") or "",
            "poi_id": stop.get("poi_id") or stop.get("id"), **location(stop["location"])}


def project_stay_and_titles(plan):
    days = plan.get("days") or []
    titles = [str(day.get("theme") or "") for day in days]
    if "hotel" not in plan:
        candidates = {}
        for day, title in zip(days, titles):
            for index, stop in enumerate(day.get("timeline") or []):
                name = stop.get("name") or ""
                mentions = re.search(r"【住宿】([^｜|]*)", title)
                is_stay = (mentions and name in mentions[1]) or (index == 0 and "入住" in title)
                if is_stay and re.search(r"民宿|酒店|旅馆|宾馆|客栈|旅舍", name) and location(stop.get("location")):
                    candidates[name] = stop
        if len(candidates) == 1:
            name, stop = next(iter(candidates.items()))
            plan.update(hotel=name, hotel_location=_stay_from_stop(stop), hotel_suggested=True)
    for day, title in zip(days, titles):
        if re.search(r"【(?:天气|住宿)】", title):
            parts = re.split(r"[｜|]", title)
            clean = [part.strip() for part in parts if part.strip() and "【" not in part]
            day["theme"] = clean[-1] if clean else build_day_theme(day.get("timeline") or [])


async def recommend_stay(plan, query, city):
    from app.planning.helpers import amap_key
    from app.providers.amap.poi import search_attraction_pois_async, poi_to_spot

    project_stay_and_titles(plan)
    generic = query in ("住宿", "住处", "住的地方")
    if plan.get("hotel") and (generic or query in plan["hotel"]):
        if location(plan.get("hotel_location")):
            return
        query, generic = plan["hotel"], False
    try:
        rows = await search_attraction_pois_async(city, amap_key(), keywords=query, types="100000", offset=10)
    except (OSError, ValueError, RuntimeError):
        rows = []
    candidates = [s for row in rows if (s := poi_to_spot(row)) and s["name"] and location(s["location"])
                  and (generic or query in s["name"])]
    if candidates:
        first_stops = []
        for day in plan.get("days") or []:
            anchor = next((location(stop["location"]) for stop in day.get("timeline") or []
                           if stop.get("type") == "attraction" and location(stop.get("location"))), None)
            if anchor:
                first_stops.append(anchor)
        closest = min(candidates, key=lambda spot: (
            spot["name"] != query, sum(haversine_km(spot["location"], anchor) for anchor in first_stops)))
        stay = _stay_from_stop(closest)
        plan.update(hotel=stay["name"], hotel_location=stay, hotel_suggested=True)
        plan.pop("lodging_note", None)
    else:
        plan["lodging_note"] = f"尚未查到符合「{query}」且有坐标的住处，可在住宿栏选择地点。"


async def refresh_stay_connections(plan, state):
    from app.planning.saved_details import refresh_details
    from app.planning.transport import TransportBudget, query_transport_leg

    refresh_details(plan, state)
    hotel = plan.get("hotel")
    if not hotel:
        return
    budget = TransportBudget.configured()
    for day in plan["days"]:
        legs = day["transport_legs"]
        for i, leg in enumerate(legs):
            if leg["lodging_connection"] and leg["status"] not in ("verified", "partial"):
                legs[i] = await query_transport_leg(leg, budget=budget)
    refresh_details(plan, state)
