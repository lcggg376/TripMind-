"""Resolve named hard constraints in the default planner against map identities."""
from __future__ import annotations

import asyncio

from pydantic import BaseModel, Field

from app.planning import grounded
from app.providers.amap.poi import search_attraction_pois_async


class PlaceNames(BaseModel):
    index: int
    names: list[str] = Field(description="本条约束逐字提到的每个具体景点名称；只有主题或景点类型时返回空数组")


class NamedConstraints(BaseModel):
    constraints: list[PlaceNames]


async def ground_named_constraints(city, constraints, pois, api_key):
    rows = [item for item in constraints if item.get("polarity") in {"require", "avoid"}
            and item.get("category") == "attraction_preference" and item.get("value_text")]
    if not rows:
        return {"pois": pois, "entity_evidence": []}
    texts = [row["value_text"] for row in rows]
    try:
        result = await asyncio.wait_for(grounded.structured(
            NamedConstraints,
            "逐条提取本次已确认的必去、避开景点。每个输入 index 都返回一次。"
            "并列景点全部分别列出，名称必须是输入中的连续原文，不增添同义词。主题偏好不当作地名。",
            [{"index": index, "text": value} for index, value in enumerate(texts)],
        ), timeout=40)
        names = {entry.index: entry.names for entry in result.constraints}
    except Exception:
        names = {}
    pool = list(pois)
    lookups = {}
    evidence = []
    for index, row in enumerate(rows):
        quoted = names.get(index)
        if quoted is None or any(not name.strip() or name not in texts[index] for name in quoted):
            evidence.append({"query": texts[index], "status": "unconfirmed",
                             "constraint_polarity": row["polarity"]})
            continue
        for name in dict.fromkeys(quoted):
            if name not in lookups:
                try:
                    raw = await search_attraction_pois_async(city, api_key, keywords=name, types="", offset=12)
                    # Map search may return an entrance, transit stop or shop whose alias
                    # happens to be the attraction name. A ranking hit is not identity.
                    eligible = [p for p in raw if p.get("id")
                                and not str(p.get("typecode") or "").startswith(("05", "10", "15"))
                                and (not p.get("cityname") or str(p["cityname"]).removesuffix("市") == city.removesuffix("市"))
                                and not (str(p.get("typecode") or "").startswith("06") and
                                         not grounded.same_entity(p.get("name"), name, city))]
                    point, match = grounded.choose_poi(name, [], eligible, city, allow_model_alias=False)
                    if match.get("match_basis") not in {"primary_name_exact", "provider_alias_exact"}:
                        point, match = None, {"query": name, "status": "unresolved"}
                except (OSError, RuntimeError, ValueError):
                    point, match = None, {"query": name, "status": "unavailable"}
                lookups[name] = point, match
            point, match = lookups[name]
            evidence.append({**match, "constraint_polarity": row["polarity"], "constraint_text": texts[index]})
            if point and row["polarity"] == "require":
                # The candidate builder indexes by display name. Keep the verified
                # identity authoritative when general search also returned a namesake.
                pool = [p for p in pool if p.get("id") != point["id"] and p.get("name") != point["name"]]
                pool.append(point)
    return {"pois": pool, "entity_evidence": evidence}


def validate_named_constraints(plan, evidence):
    selected = {s.get("poi_id") for day in plan["days"] for s in day.get("timeline") or []
                if s.get("type") == "attraction"}
    violations = []
    for item in evidence:
        polarity = item.get("constraint_polarity")
        if not polarity:
            continue
        name = item["query"]
        if item["status"] != "resolved":
            reason = f"地图尚未确认“{name}”对应的景点，请补充区域或准确名称。"
        elif polarity == "require" and item["poi_id"] not in selected:
            reason = f"本份行程未排入必去景点“{name}”。"
        elif polarity == "avoid" and item["poi_id"] in selected:
            reason = f"本份行程包含要求避开的景点“{name}”。"
        else:
            continue
        violations.append({"code": "NAMED_CONSTRAINT_UNMET", "poi_name": name, "message": reason})
    if violations:
        messages = [entry["message"] for entry in violations]
        report = plan.get("quality_report") or {}
        plan.update(approved=False, quality_report={**report, "passed": False,
                    "violations": (report.get("violations") or []) + violations},
                    validation_summary={"status": "failed", "hard_violations": messages, "pending_checks": []})
        plan["route_issues"].extend(messages)
        plan["planning_notes"].extend(messages)
