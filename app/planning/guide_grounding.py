"""Verify note place clues against city-scoped map POIs before optimization."""
from __future__ import annotations

from collections import defaultdict

from app.planning.grounded import choose_poi, same_entity
from app.providers.amap.poi import search_attraction_pois_async


def _in_area(row, area):
    return not area or area in str(row.get("adname") or "") + str(row.get("address") or "")


def _in_city(value, city):
    return not value or str(value).removesuffix("市") == city.removesuffix("市")


async def ground_sources(city, sources, pois, api_key):
    pooled = [dict(p) for p in pois]
    matches = []
    searches = {}
    for source in sources:
        if not source.get("excerpt") or source.get("kind") == "title":
            continue
        clues = list(dict.fromkeys(source.get("places", []) + source.get("highlights", [])))
        for clue in clues:
            if clue not in source["excerpt"]:
                continue
            ref = {"source_id": source["id"], "clue": clue, "status": "unresolved"}
            matches.append(ref)
            hints = (source.get("location_hints") or {}).get(clue) or {}
            area = hints.get("area", "")
            if not _in_city(hints.get("city"), city):
                ref["status"] = "different_city"
                continue
            candidates = [p for p in pooled if same_entity(p.get("name"), clue, city)
                          and _in_city(p.get("cityname"), city) and _in_area(p, area)]
            if not candidates:
                cache_key = (clue, area)
                if cache_key not in searches and len(searches) < 12:
                    try:
                        raw = await search_attraction_pois_async(city, api_key, keywords=clue, types="", offset=8)
                        candidates_raw = [r for r in raw if _in_city(r.get("cityname"), city) and _in_area(r, area)]
                        point, evidence = choose_poi(clue, [], candidates_raw, city, allow_model_alias=False)
                        searches[cache_key] = point if evidence.get("match_basis") in {
                            "primary_name_exact", "provider_alias_exact"
                        } else None
                    except (OSError, RuntimeError, ValueError):
                        searches[cache_key] = None
                point = searches.get(cache_key)
                if point:
                    same = next((p for p in pooled if point.get("id") and p.get("id") == point["id"]), None)
                    if same is None:
                        pooled.append(dict(point))
                        same = pooled[-1]
                    candidates = [same]
            if len(candidates) != 1:
                continue
            poi = candidates[0]
            ids = poi.setdefault("guide_source_ids", [])
            if source["id"] not in ids:
                ids.append(source["id"])
            ref.update(name=poi["name"], poi_id=poi.get("id"), status="verified")
    return pooled, matches


def adopted_places(matches, days):
    by_name = defaultdict(list)
    for row in matches:
        if row.get("status") == "verified":
            by_name[row["name"]].append(row)
    output = []
    for day in days:
        for spot in day.get("timeline", []):
            if spot.get("type") != "attraction":
                continue
            rows = by_name.get(spot.get("name"), [])
            poi_id = spot.get("poi_id") or spot.get("id")
            if poi_id:
                rows = [row for row in rows if row.get("poi_id") == poi_id]
            elif len({row.get("poi_id") for row in rows}) > 1:
                continue
            if rows:
                output.append({"day": day["day"], "name": spot["name"],
                               "source_ids": list(dict.fromkeys(row["source_id"] for row in rows))})
    return output


def plan_guides(state, days):
    return {"guide_sources": state.guide_sources, "guide_adoptions": adopted_places(state.guide_matches, days),
            "guide_matches": state.guide_matches, "guide_notices": state.guide_notices}
