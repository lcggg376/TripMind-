import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

from app.planning import revision
from app.planning.schemas import TravelPlanState
from app.planning.stop_times import apply_stop_times, saved_stop_times


ANSWERS = (
    "从五一广场出发的时刻：11.30；从文和友(海信广场)出发的时刻：14.30；"
    "渔人码头的到达要求：18.00；岳麓山风景名胜区的到达要求：10.40；"
    "麓山南路小吃街的到达要求：13.00；橘子洲风景名胜区的到达要求：14.30"
)
NAMES = ["五一广场", "文和友（海信广场）", "渔人码头", "岳麓山风景名胜区", "麓山南路小吃街", "橘子洲风景名胜区"]


def plan():
    return {"days": [
        {"day": i + 1, "timeline": [
            {"name": name, "type": "lunch" if name == NAMES[1] else "attraction", "poi_id": str(NAMES.index(name))}
            for name in NAMES[3*i:3*i+3]
        ]} for i in range(2)
    ]}


def test_six_form_answers_survive_new_revision_without_calling_planner(monkeypatch):
    monkeypatch.setattr(revision, "build_structured_llm", lambda *a, **kw: 1 / 0)
    base = plan()
    state = TravelPlanState(query="长沙", revision_base_plan=base, revision_user_message=ANSWERS)
    prepare = revision.make_revision_prepare_node()
    delta = asyncio.run(prepare(state))
    assert delta["revision_time_only"] and len(delta["stop_time_requirements"]) == 6
    assert base == plan()
    times = saved_stop_times(delta["final_plan"])
    assert [(r.field, r.clock) for r in times] == [
        ("user_departure_time", "11:30"), ("user_departure_time", "14:30"),
        ("user_arrival_deadline", "18:00"), ("user_arrival_deadline", "10:40"),
        ("user_arrival_deadline", "13:00"), ("user_arrival_deadline", "14:30"),
    ]
    later = TravelPlanState(query="修改", revision_base_plan=delta["final_plan"], stop_time_requirements=times,
                            revision_user_message="文和友（海信广场）出发时间改为14:15")
    updated = asyncio.run(prepare(later))
    assert len(updated["stop_time_requirements"]) == 6
    assert updated["final_plan"]["days"][0]["timeline"][1]["user_departure_time"] == "14:15"


def test_old_waiting_run_can_continue_without_reentering_times(monkeypatch):
    monkeypatch.setattr(revision, "build_structured_llm", lambda *a, **kw: 1 / 0)
    base = plan()
    displayed = deepcopy(base)
    displayed["transport_conflicts"] = ["到达时间冲突"]
    # The old extractor recorded the departure from the restaurant as a booking.
    name = NAMES[1]
    record = {"category": "schedule_preference", "polarity": "require", "value_text": f"{name}预约 14:30"}
    existing = {"category": "schedule_preference", "polarity": "require", "value_text": f"{NAMES[3]}预约 10:40"}
    base["effective_constraints"] = [existing]
    displayed["effective_constraints"] = [record, existing]
    displayed["days"][0]["timeline"][1]["booking_time"] = "14:30"
    displayed["days"][1]["timeline"][0]["booking_time"] = "10:40"
    state = TravelPlanState(query="长沙", revision_base_plan=base, final_plan=displayed,
                            effective_constraints=[record, existing], revision_user_message=f"保留现在的地点\n【用户补充】{ANSWERS}\n【用户补充】继续")
    update = asyncio.run(revision.make_revision_prepare_node()(state))
    assert update["revision_time_only"]
    corrected = update["final_plan"]
    assert len(saved_stop_times(corrected)) == 6
    assert "booking_time" not in corrected["days"][0]["timeline"][1]
    assert corrected["days"][1]["timeline"][0]["booking_time"] == "10:40"
    assert update["effective_constraints"] == corrected["effective_constraints"] == [existing]


def test_freeform_changes_are_still_planned_and_do_not_relabel_stops_as_endpoints(monkeypatch):
    state = TravelPlanState(query="长沙", revision_base_plan=plan(),
                            revision_user_message="从五一广场出发的时刻：11.30；再加一个博物馆")
    intent = revision.RevisionSearchIntent(needs_search=True, travel_start_endpoint="五一广场", endpoint_departure_time="11:30")
    monkeypatch.setattr(revision, "build_structured_llm", lambda *a, **kw: None)
    monkeypatch.setattr(revision, "ainvoke_structured", AsyncMock(return_value=intent))
    result = asyncio.run(revision.make_revision_prepare_node()(state))
    assert result["revision_needs_search"] and not result["revision_time_only"]
    assert "travel_start_endpoint" not in result and "endpoint_departure_time" not in result
    days = plan()["days"]
    apply_stop_times(days, result["stop_time_requirements"])
    assert days[0]["timeline"][0]["user_departure_time"] == "11:30"
