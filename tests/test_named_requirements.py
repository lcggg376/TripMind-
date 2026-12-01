import asyncio
from unittest.mock import AsyncMock

from app.planning import graph, named_requirements, nodes
from app.planning.schemas import CandidateAttraction, CandidatePoolProposal, TravelPlanState


def test_default_graph_resolves_named_requirements_by_city_and_provider_id(monkeypatch):
    monkeypatch.setenv("PLANNING_VARIANT", "A")
    must = {"category": "attraction_preference", "polarity": "require",
            "value_text": "必须安排豫园和东方明珠广播电视塔"}
    avoid = {"category": "attraction_preference", "polarity": "avoid", "value_text": "不去上海豫园商城"}
    initial = [{"id": "n", "name": "上海豫园商城", "location": {"lng": 121.49, "lat": 31.24}}]
    monkeypatch.setattr(graph, "weather_lookup_node", AsyncMock(return_value={}))
    monkeypatch.setattr(graph, "attraction_search_node", AsyncMock(return_value={"pois": initial}))
    monkeypatch.setattr(graph, "enrich_transport", AsyncMock(return_value={}))
    monkeypatch.setattr(nodes, "build_structured_llm", lambda *a, **kw: object())
    proposal = CandidatePoolProposal(candidates=[CandidateAttraction(
        poi_name="上海豫园商城", preference_match=.9, representativeness=.9, duration_min=60)])
    monkeypatch.setattr(nodes, "ainvoke_structured", AsyncMock(return_value=proposal))
    monkeypatch.setattr("app.planning.helpers.amap_key", lambda: "fixture")
    extraction = named_requirements.NamedConstraints.model_validate({"constraints": [
        {"index": 0, "names": ["豫园", "东方明珠广播电视塔"]}, {"index": 1, "names": ["上海豫园商城"]}]})
    monkeypatch.setattr(named_requirements.grounded, "structured", AsyncMock(return_value=extraction))
    common = {"cityname": "上海市", "location": "121.49,31.24", "typecode": "110202"}
    vendors = {
        "豫园": [{"id": "B00155MF55", "name": "上海豫园", "alias": "豫园"},
               {"id": "station", "name": "豫园(地铁站)", "alias": "豫园", "typecode": "150500"}],
        "东方明珠广播电视塔": [{"id": "B00150F6D6", "name": "东方明珠广播电视塔", "location": "121.50,31.24"},
                         {"id": "wrong-city", "name": "东方明珠广播电视塔", "cityname": "其他市"}],
        "上海豫园商城": [{"id": "n", "name": "上海豫园商城", "typecode": "060100"}],
    }
    async def search(city, key, *, keywords, **kwargs):
        return [{**common, **row} for row in vendors[keywords]]
    monkeypatch.setattr(named_requirements, "search_attraction_pois_async", search)
    state = TravelPlanState(query="上海一日游", destination="上海", days=1, effective_constraints=[must, avoid])
    result = asyncio.run(graph.build_graph().ainvoke(state))
    assert {p["poi_id"] for p in result["candidate_pool"] if p["must_visit"]} == {"B00155MF55", "B00150F6D6"}
    assert not any(p["poi_id"] == "n" for p in result["candidate_pool"])
    assert {p["poi_id"] for p in result["final_plan"]["days"][0]["timeline"]} == {"B00155MF55", "B00150F6D6"}
    assert result["final_plan"]["quality_report"]["passed"]


def test_unresolved_or_different_poi_never_passes_named_validation():
    plan = {"days": [{"timeline": [{"type": "attraction", "poi_id": "station", "name": "甲塔"}]}],
            "approved": True, "quality_report": {"passed": True}, "route_issues": [], "planning_notes": []}
    named_requirements.validate_named_constraints(plan, [
        {"constraint_polarity": "require", "query": "甲塔", "status": "resolved", "poi_id": "tower"},
        {"constraint_polarity": "require", "query": "乙园", "status": "unresolved"},
    ])
    assert plan["approved"] is False
    assert not plan["quality_report"]["passed"] and plan["validation_summary"]["status"] == "failed"
    assert "甲塔" in plan["route_issues"][0] and "乙园" in plan["route_issues"][1]
