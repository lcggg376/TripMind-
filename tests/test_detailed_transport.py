import asyncio
import json
from copy import deepcopy
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest

from app.planning import transport, transport_schedule as schedule
from app.planning.optimizer import AttractionSubsetOptimizer, OptimizationFailure
from app.planning.schemas import OptimizerCandidate, TravelPlanState
from app.providers.amap.route_details import choose_option, route_options


samples = json.loads((Path(__file__).parent / "fixtures" / "交通路线回放.json").read_text(encoding="utf-8"))


def point(name, start="10:00", end="11:00", lng=121.4):
    return {"name": name, "type": "attraction", "location": {"lng": lng, "lat": 31.2},
            "start_time": start, "end_time": end}


def test_endpoint_sides_and_identity():
    day = {"date": "2026-12-01", "day": 1, "timeline": [point("甲"), point("乙", lng=121.5)]}
    plan = {"destination": "上海"}
    def edges():
        return [(e["from_name"], e["to_name"]) for e in transport.build_transport_legs(plan, day)]
    assert edges() == [("甲", "乙")]
    original = transport.build_transport_legs(plan, day)[0]["leg_id"]
    plan["transport_start"] = point("酒店")
    assert edges() == [("酒店", "甲"), ("甲", "乙")]
    plan["transport_end"] = point("车站")
    assert edges() == [("酒店", "甲"), ("甲", "乙"), ("乙", "车站")]
    del plan["transport_start"]
    assert edges() == [("甲", "乙"), ("乙", "车站")]
    for field, change in [("date", "2026-12-02"), ("timeline", list(reversed(day["timeline"])))]:
        assert transport.build_transport_legs(plan, {**day, field: change})[0]["leg_id"] != original
    assert transport.build_transport_legs({**plan, "transport_preference": "metro"}, day)[0]["leg_id"] != original


def test_endpoints_apply_to_corresponding_day_and_legacy_brief(monkeypatch):
    hotel, station = point("海滨酒店"), point("高铁站")
    state = TravelPlanState(query="上海", destination="上海", travel_start_endpoint=hotel["name"],
        travel_end_endpoint=station["name"], start_endpoint_day=0, pois=[hotel, station],
        effective_constraints=[{"category":"transport_preference","value_text":"带孩子，希望少走路"}])
    plan = {"destination":"上海","days":[{"day":i,"timeline":[point("景点")]} for i in range(1,4)],"planning_notes":[]}
    plan.update(asyncio.run(schedule._settings(state, plan, transport.TransportBudget())))
    assert plan["transport_preference"] == "less_walking"
    assert [len(transport.build_transport_legs(plan,day)) for day in plan["days"]] == [1,1,2]


def test_complete_choice_and_missing_evidence():
    walk = route_options(samples["walking"], "walking")[0]
    metro = route_options(samples["adjacent"], "transit")[0]
    assert walk["duration_minutes"] == 12 and metro["duration_minutes"] == 25
    assert choose_option([metro, walk], "auto") is walk
    assert choose_option([metro, walk], "less_walking") is metro
    assert metro["station_count"] == 1 and metro["transfers"] == 0
    assert metro["segments"][1]["stations"] == ["甲", "乙"]
    assert metro["segments"][1]["entrance"] == "1号口"
    assert metro["geometry"] != walk["geometry"]
    multi = route_options(samples["interchange"], "transit")[0]
    rides = [s for s in multi["segments"] if s["mode"] == "metro"]
    assert [s["station_count"] for s in rides] == [3, 2]
    assert [s["stations"] for s in rides] == [["甲", "乙", "丙", "换乘站"], ["换乘站", "丁", "终点站"]]
    assert multi["station_count"] == 5 and multi["transfers"] == 1
    assert multi["duration_minutes"] == 55 and multi["walking_distance_m"] == 1600
    broken = deepcopy(samples["adjacent"])
    line = broken["route"]["transits"][0]["segments"][0]["bus"]["buslines"][0]
    del line["via_num"], line["via_stops"]
    incomplete = route_options(broken, "transit")[0]
    assert incomplete["status"] == "partial" and incomplete["station_count"] is None
    assert route_options(samples["empty"], "transit") == []
    assert choose_option([walk], "metro", strict=True) is None


def test_actual_requests_share_retry_cap_and_cache_is_free(monkeypatch):
    day = {"date": "2026-12-01", "timeline": [point("甲"), point("乙", lng=121.5)]}
    leg = transport.build_transport_legs({"destination": "上海"}, day)[0]
    budget = transport.TransportBudget(max_attempts=2)
    calls = []
    async def service(url, *, before_attempt):
        query = parse_qs(urlsplit(url).query)
        assert query["date"] == ["2026-12-01"] and query["time"] == ["11:00"]
        if "/walking?" in url:
            return samples["walking"]  # Existing cache hit skips before_attempt.
        before_attempt()
        calls.append(url)
        return {"status": "0", "info": "CUQPS_HAS_EXCEEDED_THE_LIMIT"}
    monkeypatch.setattr(transport, "amap_key", lambda: "offline")
    monkeypatch.setattr(transport, "http_get_json_async", service)
    result = asyncio.run(transport.query_transport_leg(leg, budget=budget))
    assert result["mode"] == "walking" and result["duration_minutes"] == 12
    assert budget.stats() == {"logical_queries": 2, "cache_hits": 1, "network_attempts": 2}
    assert len(calls) == 2
    assert asyncio.run(transport.query_transport_leg(leg, budget=budget))["mode"] == "walking"
    assert budget.cache_hits == 2 and budget.network_attempts == 2


@pytest.mark.parametrize("duration,lead,outcome,slack", [(12,0,"tight",3),(15,0,"tight",0),
                                    (12,15,"late",-12),(16,0,"late",-1),(None,0,"pending",None)])
def test_booking_arrival(duration, lead, outcome, slack):
    check = schedule.assess_arrival({"departure_time": "09:30", "duration_minutes": duration}, None,
                                     booking=585, lead=lead)
    assert check["status"] == outcome and check.get("slack_minutes") == slack
    assert check["deadline"] == ("09:30" if lead else "09:45")


@pytest.mark.parametrize("seconds", [0, 1])
def test_solver_and_fallback_share_booking_rule(seconds):
    a = OptimizerCandidate(poi_name="甲", duration_min=30, location={"lng":121,"lat":31},
                           fixed_start_min=540, must_visit=True, transfer_minutes_to={"乙":12})
    b = OptimizerCandidate(poi_name="乙", duration_min=30, location={"lng":121.01,"lat":31},
                           fixed_start_min=585, must_visit=True)
    optimizer = AttractionSubsetOptimizer(max_time_seconds=seconds)
    result = optimizer.solve([a,b], days=1, max_per_day=2)
    assert result.quality_report.passed and result.route[0]["spots"][1]["start_time"] == "09:45"
    with pytest.raises(OptimizationFailure):
        optimizer.solve([a,b.model_copy(update={"arrival_lead_minutes":15})], days=1,max_per_day=2)


def test_priority_and_saved_recheck(monkeypatch):
    calls = []
    async def provider(leg, *, budget):
        calls.append((leg["from_name"],leg["to_name"]))
        if len(calls) == 1:
            return {**leg, "status":"verified", "duration_minutes":12}
        return leg
    monkeypatch.setattr(schedule, "query_transport_leg", provider)
    days = [{"date":f"2026-12-0{i}", "day":i,
             "timeline":[point(f"甲{i}",end="13:55"),point(f"乙{i}",start="14:00")]} for i in range(1,4)]
    pool = [{"poi_name":"乙3","fixed_start_min":840}]
    state = TravelPlanState(query="上海", candidate_pool=pool,
            final_plan={"destination":"上海","days":days,"approved":True,"route_issues":["其他提示"]})
    plan = asyncio.run(schedule.enrich_transport(state))["final_plan"]
    assert calls[0] == ("甲3","乙3") and [d["day"] for d in plan["days"]] == [1,2,3]
    assert len(plan["transport_conflicts"]) == 1 and not plan["approved"]
    day = plan["days"][2]
    day["timeline"][0]["end_time"] = day["transport_legs"][0]["departure_time"] = "13:45"
    plan["validation_summary"]["pending_checks"].append({"kind":"opening","name":"馆"})
    schedule.recheck_saved_transport(plan, {"candidate_pool":pool})
    assert plan["route_issues"] == ["其他提示"] and plan["approved"]
    assert day["transport_legs"][0]["arrival_check"]["slack_minutes"] == 3
    assert any(p["kind"] == "opening" for p in plan["pending_checks"])
    schedule.recheck_saved_transport(plan, {"candidate_pool":pool})
    assert len(plan["transport_notes"]) == 1


@pytest.mark.parametrize("closing,expected_count", [(None,3),("09:40-10:10",2)])
def test_delayed_booking_reorders_or_removes_optional_then_rechecks(monkeypatch, closing, expected_count):
    from app.planning import graph
    calls = []
    async def provider(leg, *, budget):
        pair = (leg["from_name"], leg["to_name"])
        calls.append(pair)
        return {**leg, "status":"verified", "duration_minutes":40 if pair == ("可选","预约馆") else 10}
    monkeypatch.setattr(schedule, "query_transport_leg", provider)
    loc = {"lng":121,"lat":31}
    rows = [OptimizerCandidate(poi_name="必去", duration_min=30, fixed_start_min=540, must_visit=True, location=loc),
            OptimizerCandidate(poi_name="可选", duration_min=30, open_time=closing, location=loc),
            OptimizerCandidate(poi_name="预约馆", duration_min=30, fixed_start_min=630, must_visit=True, location=loc)]
    items = [point("必去","09:00","09:30"),point("可选","09:40","10:10"),point("预约馆","10:30","11:00")]
    state = TravelPlanState(query="上海", destination="上海", days=1, travel_start_date=date(2026,12,1), max_per_day=3,
        pois=[{"name":row.poi_name,"location":loc,"open_time":row.open_time} for row in rows],
        candidate_pool=[row.model_dump() for row in rows], core_attractions_only=True,
        route=[{"day":1,"spots":[{**item,"period":"morning"} for item in items]}])
    # Replay the initial proposal through the compiled default graph. The
    # transport node's repair uses the real optimizer and new-edge checks.
    monkeypatch.setenv("PLANNING_VARIANT", "A")
    monkeypatch.setattr(graph, "weather_lookup_node", lambda state: {})
    monkeypatch.setattr(graph, "attraction_search_node", AsyncMock(return_value={}))
    monkeypatch.setattr(graph, "make_candidate_builder_node", lambda model: (lambda state: {}))
    monkeypatch.setattr(graph, "optimize_attractions_node", lambda state: {"route":state.route,"quality_report":{"passed":True}})
    result = asyncio.run(graph.build_graph().ainvoke(state))["final_plan"]
    assert not result.get("transport_conflicts")
    assert ("可选","预约馆") in calls and ("必去","预约馆") in calls
    names = [item["name"] for item in result["days"][0]["timeline"]]
    assert names[:2] == ["必去","预约馆"] and len(names) == expected_count
    assert all(leg["duration_minutes"] == 10 for leg in result["days"][0]["transport_legs"])


def test_revision_resumes_with_explicit_booking_choice_and_default_meals(monkeypatch):
    from app.planning import revision
    from app.planning.graph import _route_after_review_for_modification
    message = "甲馆改约到10:15，出发点改为海滨酒店"
    intent = revision.RevisionSearchIntent(travel_start_endpoint="海滨酒店",
             appointment_changes=[{"place":"甲馆","evidence":"甲馆改约到10:15","booking_time":"10:15"}])
    monkeypatch.setattr(revision, "build_structured_llm", lambda *args, **kwargs: None)
    monkeypatch.setattr(revision, "ainvoke_structured", AsyncMock(return_value=intent))
    state = TravelPlanState(query="上海", approved=True, revision_user_message=message, pois=[point("甲馆")],
            effective_constraints=[{"category":"schedule_preference","polarity":"require","value_text":"甲馆必须去，预约09:45"}])
    delta = asyncio.run(revision.make_revision_prepare_node()(state))
    assert delta["travel_start_endpoint"] == "海滨酒店"
    values = [item["value_text"] for item in delta["effective_constraints"]]
    assert values == ["甲馆必须去", "甲馆预约 10:15"]
    assert _route_after_review_for_modification(state.model_copy(update=delta)) == "finalize"
    assert _route_after_review_for_modification(state.model_copy(update={"revision_requests_restaurants":True})) == "meal_search"


@pytest.mark.parametrize("move_booking", [True, False])
def test_revision_graph_interrupts_for_conflicting_times_and_resumes(monkeypatch, move_booking):
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command
    from app.planning import graph, revision
    new_choice = "把甲馆预约改到10:15" if move_booking else "保留甲馆的原预约"
    first = point("乙园", "09:00", "09:30")
    second = point("甲馆", "09:45", "10:45")
    state = TravelPlanState(query="上海", destination="上海", days=1,
            travel_start_date=date(2026,12,1), travel_end_date=date(2026,12,1),
            effective_constraints=[{"category":"schedule_preference","polarity":"require","value_text":"甲馆预约 09:45"}],
            pois=[first, second], revision_user_message="保留这两个地点和顺序",
            route=[{"day":1,"spots":[first,second]}], revision_base_plan={"days":[{"day":1,"timeline":[first,second]}]})
    monkeypatch.setattr(revision, "build_structured_llm", lambda *a,**kw: object())
    async def intent(llm, messages):
        if move_booking and new_choice in messages[-1][1]:
            return revision.RevisionSearchIntent(appointment_changes=[{"place":"甲馆","evidence":new_choice,"booking_time":"10:15"}])
        return revision.RevisionSearchIntent()
    monkeypatch.setattr(revision,"ainvoke_structured",intent)
    seen = []
    def planner(state):
        seen.append([c["value_text"] for c in state.effective_constraints])
        target = dict(second)
        if move_booking and new_choice in state.revision_user_message:
            target.update(start_time="10:15",end_time="11:15")
        return {"route":[{"day":1,"spots":[first,target]}]}
    monkeypatch.setattr(graph,"make_planner_node",lambda model:planner)
    monkeypatch.setattr(graph,"make_reviewer_node",lambda model:(lambda state:{"approved":True}))
    async def route(leg, *, budget):
        return {**leg,"duration_minutes":27,"status":"verified"}
    monkeypatch.setattr(schedule,"query_transport_leg",route)
    compiled = graph.build_runtime_revision_graph(checkpointer=InMemorySaver())
    config = {"configurable":{"thread_id":"appointment-test"}}
    async def run():
        waiting = await compiled.ainvoke(state, config=config)
        question = waiting["__interrupt__"][0].value["question"]
        assert all(text in question for text in ("乙园","甲馆","27 分钟","09:57","09:45","选择"))
        return await compiled.ainvoke(Command(resume=new_choice), config=config)
    final = asyncio.run(run())
    assert not final.get("__interrupt__")
    plan = final["final_plan"]
    if move_booking:
        assert seen == [["甲馆预约 09:45"], ["甲馆预约 10:15"]]
        assert not plan.get("transport_conflicts")
        assert plan["days"][0]["transport_legs"][0]["arrival_check"]["status"] == "on_time"
    else:
        from app.planning.runtime_worker import itinerary_completion_message
        assert seen == [["甲馆预约 09:45"], ["甲馆预约 09:45"]]
        assert plan["validation_summary"]["status"] == "failed" and not plan["approved"]
        assert plan["transport_conflicts"][0] in itinerary_completion_message("上海", plan)
