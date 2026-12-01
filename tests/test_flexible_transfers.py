import asyncio
from copy import deepcopy

from app.planning import transport_schedule as schedule
from app.planning.schemas import TravelPlanState
from app.planning.transport import build_transport_legs


def stop(name, start, end, **details):
    return {"type": "attraction", "name": name, "start_time": start, "end_time": end, **details}


def plan_with_times(monkeypatch, days, durations):
    calls = []

    async def lookup(leg, *, budget):
        calls.append((leg["from_name"], leg["departure_time"]))
        duration = durations[leg["from_name"]]
        if isinstance(duration, dict):
            duration = duration[leg["departure_time"]]
        return {**leg, "duration_minutes": duration, "status": "verified" if duration is not None else "pending"}

    monkeypatch.setattr(schedule, "query_transport_leg", lookup)
    route = [{"day": i, "spots": day} for i, day in enumerate(days, 1)]
    plan = {"destination": "长沙", "approved": True,
            "days": [{"day": i, "date": f"2026-12-0{i}", "timeline": day} for i, day in enumerate(days, 1)]}
    result = asyncio.run(schedule.enrich_transport(TravelPlanState(query="长沙", route=route, final_plan=plan)))
    return result, calls


def test_changsha_fixed_departure_moves_flexible_visits_and_queries_at_new_times(monkeypatch):
    days = [[stop("五一广场", "10:00", "11:30", user_departure_time="11:30"),
             stop("坡子街", "11:40", "12:40"),
             stop("文和友", "13:30", "14:30", user_departure_time="14:30"),
             stop("黄兴南路", "14:45", "15:45"),
             stop("渔人码头", "18:00", "19:00", user_arrival_deadline="18:00")]]
    result, calls = plan_with_times(monkeypatch, days, {"五一广场": 21, "坡子街": 25, "文和友": 24, "黄兴南路": 63})
    plan = result["final_plan"]
    assert plan["approved"] and not plan.get("transport_conflicts")
    assert calls == [("五一广场", "11:30"), ("坡子街", "12:51"), ("文和友", "14:30"), ("黄兴南路", "15:54")]
    day = plan["days"][0]
    assert [(s["start_time"], s["end_time"]) for s in day["timeline"]][1:4] == [
        ("11:51", "12:51"), ("13:30", "14:30"), ("14:54", "15:54")]
    assert day["transport_legs"][0]["arrival_check"] == {"status": "on_time", "arrival": "11:51", "message": "预计 11:51 到"}
    assert [leg["leg_id"] for leg in day["transport_legs"]] == [leg["leg_id"] for leg in build_transport_legs(plan, day)]
    assert result["route"][0]["spots"][1]["start_time"] == "11:51"


def test_adjust_short_flexible_visits_before_explicit_arrival_requirements(monkeypatch):
    days = [[stop("岳麓书院", "09:40", "10:30", open_time="09:40-18:00"),
             stop("岳麓山", "10:40", "12:40", user_arrival_deadline="10:40"),
             stop("麓山南路", "13:00", "14:00", user_arrival_deadline="13:00"),
             stop("橘子洲", "14:30", "15:30", user_arrival_deadline="14:30")]]
    result, calls = plan_with_times(monkeypatch, days, {"岳麓书院": 14, "岳麓山": 24, "麓山南路": 44})
    plan = result["final_plan"]
    assert not plan.get("transport_conflicts")
    assert [row["end_time"] for row in plan["days"][0]["timeline"]] == ["10:26", "12:36", "13:46", "15:30"]
    assert len(calls) == 6


def test_hard_anchors_give_concrete_choice_and_wait_for_opening(monkeypatch):
    days = [[stop("甲", "09:00", "10:00", user_departure_time="10:00"),
             stop("乙", "10:05", "10:35", open_time="09:00-10:45；13:00-17:00"),
             stop("丙", "13:40", "14:30", booking_time="13:40", arrival_lead_minutes=10)]]
    result, _ = plan_with_times(monkeypatch, days, {"甲": 20, "乙": 12})
    plan = result["final_plan"]
    assert len(plan["transport_conflicts"]) == 1
    assert all(t in plan["transport_conflicts"][0] for t in ("第1天", "13:30", "13:42", "13:18"))
    assert plan["days"][0]["timeline"][1]["start_time"] == "13:00"


def test_shifted_departure_with_slower_service_keeps_verified_conflict(monkeypatch):
    days = [[stop("公园", "09:00", "10:00"), stop("场馆", "10:10", "11:10", booking_time="10:10")]]
    result, calls = plan_with_times(monkeypatch, days, {"公园": {"10:00": 20, "09:50": 32}})
    plan = result["final_plan"]
    assert calls == [("公园", "10:00"), ("公园", "09:50")]
    assert plan["days"][0]["timeline"][0]["end_time"] == "10:00"
    assert len(plan["transport_conflicts"]) == 1


def test_historical_read_clears_old_draft_deadline_without_editing_timeline():
    day = {"day": 1, "timeline": [stop("甲", "10:00", "11:30"), stop("乙", "11:40", "12:40")]}
    plan = {"days": [day], "approved": False, "approved_before_transport": True,
            "transport_conflicts": ["旧冲突"], "route_issues": ["旧冲突"]}
    day["transport_legs"] = [{**build_transport_legs(plan, day)[0], "duration_minutes": 21, "status": "verified"}]
    before = deepcopy(day["timeline"])
    schedule.recheck_saved_transport(plan, {})
    assert day["timeline"] == before
    assert not plan.get("transport_conflicts") and plan["approved"] and plan["route_issues"] == []


def test_independent_limits_survive_user_edits_without_copying_user_deadline(monkeypatch):
    stops = [stop("甲", "10:00", "11:30", user_departure_time="11:30"),
             stop("乙", "12:00", "13:00", user_arrival_deadline="11:45", arrival_deadline="12:00"),
             stop("丙", "14:00", "15:00", user_arrival_deadline="14:00")]
    result, _ = plan_with_times(monkeypatch, [stops], {"甲": 21, "乙": 20})
    plan = result["final_plan"]
    day = plan["days"][0]
    assert day["timeline"][1]["arrival_deadline"] == "12:00"
    assert "arrival_deadline" not in day["timeline"][2]
    assert "11:45" in plan["transport_conflicts"][0]
    day["timeline"][1]["user_arrival_deadline"] = "12:15"
    schedule.recheck_saved_transport(plan, {})
    assert plan["approved"] and not plan.get("transport_conflicts")
    assert day["transport_legs"][0]["arrival_check"]["deadline"] == "12:00"


def test_first_stop_cannot_leave_before_booking_and_approved_remains_false(monkeypatch):
    stops = [stop("场馆", "13:30", "15:00", booking_time="14:30", user_departure_time="14:00")]
    result, calls = plan_with_times(monkeypatch, [stops], {})
    plan = result["final_plan"]
    assert not calls and not plan["approved"]
    assert len(plan["transport_conflicts"]) == 1
    assert all(s in plan["transport_conflicts"][0] for s in ("场馆", "14:30", "14:00"))
