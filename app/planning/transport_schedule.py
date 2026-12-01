"""Check selected door-to-door routes against the actual times on the itinerary."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import re

from app.planning.candidate_builder import _constraint_flags, candidate_pool_fingerprint
from app.planning.helpers import parse_iso_date
from app.planning.optimizer import DAY_END, period_for_minute
from app.planning.reliability import opening_day
from app.planning.transfer_timing import arrival_deadline
from app.planning.transport import TransportBudget, build_transport_legs, day_endpoint, query_transport_leg, resolve_endpoint


def _minute(value):
    if not value:
        return None
    try:
        hours, minutes = map(int, str(value).split(":"))
        return hours * 60 + minutes if 0 <= hours < 24 and 0 <= minutes < 60 else None
    except ValueError:
        return None


def _clock(value):
    return f"{value // 60:02d}:{value % 60:02d}"


def assess_arrival(leg, scheduled, *, booking=None, lead=0, deadline_only=False):
    target = arrival_deadline(booking, lead) if booking is not None else scheduled
    if target is None:
        return None
    depart, duration = _minute(leg.get("departure_time")), leg.get("duration_minutes")
    if depart is None or duration is None:
        return {"status": "pending", "deadline": _clock(target), "message": "到达时间待核实"}
    arrival = depart + duration
    slack = target - arrival
    deadline_label = "距预约" if booking is not None and not lead and not deadline_only else "距最迟到达时间"
    if slack < 0:
        message = f"预计 {_clock(arrival)} 到，晚于 {_clock(target)} 的到达要求 {-slack} 分钟"
    elif slack <= 5 and booking is not None:
        message = f"预计 {_clock(arrival)} 到，{deadline_label} {slack} 分钟，时间较紧"
    else:
        message = f"预计 {_clock(arrival)} 到"
    return {"status": "late" if slack < 0 else "tight" if booking is not None and slack <= 5 else "on_time",
            "deadline": _clock(target), "arrival": _clock(arrival), "slack_minutes": slack, "message": message}


async def _settings(state, plan, budget):
    old = state.revision_base_plan
    preference = state.transport_preference or old.get("transport_preference")
    strict = old.get("strict_transport", False) if state.strict_transport is None else state.strict_transport
    if not preference:
        # Earlier confirmed briefs stored transport solely as text constraints.
        for item in reversed(state.effective_constraints):
            if item.get("category") != "transport_preference" or item.get("polarity") == "avoid":
                continue
            value = str(item.get("value_text") or "")
            for token, mode in (("少走", "less_walking"), ("少步行", "less_walking"), ("地铁", "metro"),
                                ("公交", "transit"), ("公共交通", "transit"), ("步行", "walking"), ("自驾", "driving")):
                if token in value:
                    preference = mode
                    strict = strict or any(term in value for term in ("只能", "只坐", "必须", "全程只"))
                    break
            if preference:
                break
    settings = {"transport_preference": preference or "auto", "strict_transport": strict}
    for attr, key, time_attr, time_key in [
            ("travel_start_endpoint", "transport_start", "endpoint_departure_time", "departure_time"),
            ("travel_end_endpoint", "transport_end", "endpoint_arrival_deadline", "arrival_deadline")]:
        old_point = old.get(key) or {}
        name = getattr(state, attr)
        if name is None:
            name = old.get(attr) or old_point.get("name")
        if not name:
            continue
        settings[attr] = name
        if old_point.get("name") == name and old_point.get("location"):
            endpoint = dict(old_point)
        else:
            endpoint = await resolve_endpoint(name, state.destination, state.pois, budget)
        if not endpoint:
            plan["planning_notes"].append(f"{name}的位置尚待确认，暂未计算接驳。")
            continue
        explicit_time = getattr(state, time_attr)
        if explicit_time:
            endpoint[time_key] = explicit_time
        scope_field = "start_endpoint_day" if key == "transport_start" else "end_endpoint_day"
        explicit_day = getattr(state, scope_field)
        if explicit_day is not None:
            endpoint["day"] = explicit_day
        elif "day" not in endpoint:
            endpoint["day"] = 1 if key == "transport_start" else -1
        settings[key] = endpoint
    return settings


@dataclass
class _Visit:
    row: dict
    booking: int | None
    lead: int
    independent_deadline: int | None
    departure: int | None
    windows: list
    last_entry: int | None
    closed: bool
    fixed_duration: bool
    earliest_start: int = 0
    day_end: int = 1439

    @property
    def deadline(self):
        deadlines = (self.independent_deadline, _minute(self.row.get("user_arrival_deadline")))
        return min((v for v in deadlines if v is not None), default=None)

    def stay(self):
        start, end = _minute(self.row.get("start_time")), _minute(self.row.get("end_time"))
        return end - start if start is not None and end is not None and end >= start else None

    def limits(self):
        limits = []
        if self.booking is not None:
            limits.append((self.booking - self.lead, "预约"))
        if self.deadline is not None:
            limits.append((self.deadline, "最迟到达"))
        if self.departure is not None:
            limits.append((self.departure - (self.stay() or 0), "指定离开时刻和停留时长"))
        if self.windows:
            limits.append((max(end for _, end in self.windows) - (self.stay() or 0), "开放时段和停留时长"))
        if self.last_entry is not None:
            limits.append((self.last_entry - 1, "停止入场"))
        if self.stay() is not None:
            limits.append((self.day_end - self.stay(), "当天行程结束"))
        return min(limits, key=lambda pair: pair[0]) if limits else (None, None)

    def fits(self, earliest, stay):
        """Find the first opening interval in which the entire visit fits."""
        if self.closed:
            return None
        for lo, hi in self.windows or [(0, 1439)]:
            start = max(earliest, lo, self.earliest_start)
            if start + stay <= min(hi, self.day_end) and (self.last_entry is None or start < self.last_entry):
                return start
        return None


def _visits(day, pool, plan):
    rows = [item for item in day.get("timeline", []) if item.get("type") != "note" and item.get("name")]
    names = [item["name"] for item in rows]
    constraints = plan.get("effective_constraints") or []
    visit_date = parse_iso_date(day.get("date"))
    visits = {}
    for row in rows:
        name = row["name"]
        candidate = pool.get(name)
        if candidate is None:
            candidate = _constraint_flags(name, names, constraints)
        booking = candidate.get("fixed_start_min")
        if booking is None:
            booking = _minute(row.get("booking_time"))
        deadlines = (candidate.get("latest_arrival_min"), _minute(row.get("arrival_deadline")))
        deadline = min((value for value in deadlines if value is not None), default=None)
        calendar = (candidate.get("opening_calendar") or {}).get("days", {}).get(day.get("date"))
        if calendar is None and visit_date:
            calendar = opening_day(row.get("open_time") or candidate.get("open_time"), visit_date)
        calendar = calendar or {}
        duration_fixed = any(name in str(c.get("value_text") or "") and
                             re.search(r"(游览|停留|游玩|参观|体验).{0,12}(分钟|小时|钟头)",
                                       str(c.get("value_text") or "")) for c in constraints)
        visits[name] = _Visit(row, booking,
                             max(candidate.get("arrival_lead_minutes") or 0, row.get("arrival_lead_minutes") or 0),
                             deadline, _minute(row.get("user_departure_time")), calendar.get("intervals") or [],
                             calendar.get("last_entry"), calendar.get("status") == "closed",
                             duration_fixed or bool(candidate.get("duration_min")),
                             candidate.get("earliest_start_min") or 0, DAY_END if candidate.get("duration_min") else 1439)
    endpoint = day_endpoint(plan, day, "transport_end")
    if endpoint and endpoint["name"] not in visits:
        visits[endpoint["name"]] = _Visit(endpoint, None, 0, _minute(endpoint.get("arrival_deadline")),
                                          None, [], None, False, False)
    return visits


def _set_visit(row, start, end):
    row.update(start_time=_clock(start), end_time=_clock(end))
    if "period" in row:
        row["period"] = period_for_minute(start)


def _prepare_visit(visit):
    row = visit.row
    if visit.independent_deadline is not None:
        row["arrival_deadline"] = _clock(visit.independent_deadline)
    if visit.booking is not None:
        row.update(booking_time=_clock(visit.booking), arrival_lead_minutes=visit.lead)
    if visit.departure is None and visit.booking is None:
        return
    stay = visit.stay()
    if stay is None:
        if visit.departure is not None:
            row["end_time"] = _clock(visit.departure)
        return
    start = visit.booking if visit.booking is not None else max(0, visit.departure - stay)
    end = visit.departure if visit.departure is not None else start + stay
    if start < end <= 1439:
        _set_visit(row, start, end)


def _arrival(leg):
    departure = _minute(leg.get("departure_time"))
    duration = leg.get("duration_minutes")
    return departure + duration if departure is not None and duration is not None else None


def _assessment(leg, visit):
    arrival = _arrival(leg)
    if arrival is None:
        return {"status": "pending", "message": "到达时间待核实"}
    if visit and visit.closed:
        return {"status": "late", "message": "目的地当天关闭", "limit_reason": "目的地当天关闭"}
    cutoff, reason = visit.limits() if visit else (None, None)
    if cutoff is not None and (arrival > cutoff or reason in ("预约", "最迟到达")):
        check = assess_arrival(leg, None, booking=cutoff, deadline_only=reason != "预约" or bool(visit.lead))
        check["limit_reason"] = reason
        if check["status"] == "late" and reason not in ("预约", "最迟到达"):
            check["message"] += f"（按{reason}计算）"
        return check
    if visit and visit.windows and visit.stay() is not None and visit.fits(arrival, visit.stay()) is None:
        return {"status": "late", "message": "剩余开放时段无法容纳本次游览", "limit_reason": "开放时段和停留时长"}
    return {"status": "on_time", "arrival": _clock(arrival), "message": f"预计 {_clock(arrival)} 到"}


def _shift_late_visit(visit, arrival):
    if not visit or arrival is None or visit.booking is not None or visit.departure is not None:
        return
    stay = visit.stay()
    if stay is None:
        return
    start = _minute(visit.row["start_time"])
    if arrival <= start:
        return
    shifted = visit.fits(arrival, stay)
    if shifted is not None:
        _set_visit(visit.row, shifted, shifted + stay)


def _earlier_visit(visit, before, latest_end):
    """Use measured idle time, then a small share of an unconstrained attraction visit."""
    if not visit or visit.booking is not None or visit.departure is not None or visit.stay() is None:
        return None
    row = visit.row
    start, stay = _minute(row["start_time"]), visit.stay()
    earliest = _arrival(before) if before else start
    if earliest is None or latest_end < earliest:
        return None
    earliest = max(earliest, visit.earliest_start)
    trim = 0
    if row.get("type") == "attraction" and not visit.fixed_duration:
        trim = min(15, stay // 4, max(0, stay - 30))
    # Start as late as possible without moving ahead of measured arrival or opening.
    for lo, hi in visit.windows or [(0, 1439)]:
        if visit.closed:
            continue
        end = min(latest_end, hi)
        new_start = max(earliest, lo, end - stay)
        if visit.last_entry is not None and new_start >= visit.last_entry:
            continue
        if new_start < end and end - new_start >= stay - trim:
            return new_start, end
    return None


async def _lookup(leg, budget, seen):
    if leg["leg_id"] not in seen:
        seen[leg["leg_id"]] = await query_transport_leg(leg, budget=budget)
    return dict(seen[leg["leg_id"]])


async def _check_days(plan, pool, budget, seen):
    queue = []
    for day in plan["days"]:
        visits = _visits(day, pool, plan)
        for visit in visits.values():
            _prepare_visit(visit)
        legs = build_transport_legs(plan, day)
        day["transport_legs"] = legs
        hard_indices = [i for i, leg in enumerate(legs) if (v := visits.get(leg["to_name"]))
                        and (v.booking is not None or v.deadline is not None or v.departure is not None)]
        for i in range(len(legs)):
            # Process all predecessors of a hard deadline before ordinary sightseeing.
            queue.append((0 if hard_indices and i <= max(hard_indices) else 1, day, i, visits))
    for _, day, i, visits in sorted(queue, key=lambda entry: entry[0]):
        leg = build_transport_legs(plan, day)[i]
        result = await _lookup(leg, budget, seen)
        destination = visits.get(leg["to_name"])
        check = _assessment(result, destination)
        cutoff = _minute(check.get("deadline"))
        if check["status"] == "late" and cutoff is not None:
            origin = visits.get(leg["from_name"])
            earlier = _earlier_visit(origin, day["transport_legs"][i - 1] if i else None,
                                     cutoff - result["duration_minutes"])
            if earlier is not None:
                original = dict(origin.row)
                _set_visit(origin.row, *earlier)
                alternative = await _lookup(build_transport_legs(plan, day)[i], budget, seen)
                if _assessment(alternative, destination)["status"] in ("on_time", "tight"):
                    result = alternative
                else:
                    origin.row.update(original)
        _shift_late_visit(destination, _arrival(result))
        day["transport_legs"][i] = result
    # The routing request only depends on departure. A shifted destination changes
    # the persisted identity, so bind its incoming result to the final timeline.
    for day in plan["days"]:
        for fields, result in zip(build_transport_legs(plan, day), day["transport_legs"]):
            result.update(leg_id=fields["leg_id"], target_time=fields["target_time"])
            seen[fields["leg_id"]] = result
    return _assess_days(plan, pool)


def _fixed_visit_issue(visit):
    """Some anchors contradict each other even without an incoming route."""
    booked, depart = visit.booking, visit.departure
    if booked is not None and depart is not None and booked >= depart:
        return f"预约在 {_clock(booked)} 开始，但要求 {_clock(depart)} 离开。请选择调整预约或离开时刻。"
    stay = visit.stay()
    if stay is not None and visit.windows and (booked is not None or depart is not None):
        start = booked if booked is not None else depart - stay
        if visit.fits(start, stay) != start:
            return "指定时刻无法在开放时段内完成游览。请选择调整游览时段或停留时长。"
    return None


def _assess_days(plan, pool):
    conflicts = []
    for day in plan["days"]:
        pending = False
        visits = _visits(day, pool, plan)
        stop_issues = []
        for name, visit in visits.items():
            issue = _fixed_visit_issue(visit)
            if issue:
                label = f"第{day['day']}天，" if day.get("day") else ""
                stop_issues.append(f"{label}{name}：{issue}")
        if stop_issues:
            conflicts.extend(stop_issues)
            day["transport_stop_conflicts"] = stop_issues
        else:
            day.pop("transport_stop_conflicts", None)
        for leg in day.get("transport_legs", []):
            origin, destination = visits.get(leg["from_name"]), visits.get(leg["to_name"])
            if origin and origin.departure is not None:
                pending = False
            check = _assessment(leg, destination)
            if pending and destination and (destination.booking is not None or destination.deadline is not None):
                check = {"status": "pending", "message": "前序交通耗时尚未确认，到达时间待核实"}
            leg["arrival_check"] = check
            if check["status"] == "late":
                conflicts.append(leg)
            pending |= _arrival(leg) is None
    return conflicts


def _apply_observations(plan, pool):
    pool = {name: deepcopy(candidate) for name, candidate in pool.items()}
    for day in plan["days"]:
        for leg in day["transport_legs"]:
            duration = leg.get("duration_minutes")
            if duration is None:
                continue
            left, right = pool.get(leg["from_name"]), pool.get(leg["to_name"])
            if left and right:
                left.setdefault("transfer_minutes_to", {})[leg["to_name"]] = duration
            elif right and _minute(leg.get("departure_time")) is not None:
                lead = right.get("arrival_lead_minutes", 0) if right.get("fixed_start_min") is not None else 0
                right.setdefault("first_start_by_date", {})[day["date"]] = _minute(leg["departure_time"]) + duration + lead
            elif left:
                end = day_endpoint(plan, day, "transport_end")
                cutoff = _minute(end.get("arrival_deadline"))
                if cutoff is not None and end.get("name") == leg["to_name"]:
                    left.setdefault("last_end_by_date", {})[day["date"]] = cutoff - duration
    return pool


async def _repair(state, plan, pool):
    from app.planning.nodes import optimize_attractions_node
    selected = {spot["name"] for day in plan["days"] for spot in day["timeline"] if spot.get("type") == "attraction"}
    working = state.model_copy(update={"candidate_pool": list(pool.values())})
    # First try moving the actual visits. Only relax optional visits if that fails.
    same_visits = [{**pool[name], "must_visit": True} for name in sorted(selected) if name in pool]
    for candidates in (same_visits, list(pool.values())):
        update = await optimize_attractions_node(working.model_copy(update={"candidate_pool": candidates}))
        if update.get("route") and (update.get("quality_report") or {}).get("passed"):
            return {**update, "candidate_pool": list(pool.values()), "candidate_pool_fingerprint": candidate_pool_fingerprint(list(pool.values()))}
    return None


async def enrich_transport(state):
    from app.planning.nodes import _finalize_impl
    budget = TransportBudget.configured()
    seen = {}
    plan = deepcopy(state.final_plan)
    plan.setdefault("planning_notes", [])
    settings = await _settings(state, plan, budget)
    pool = {p["poi_name"]: p for p in state.candidate_pool}
    update = {}
    for iteration in range(3):
        plan.update(settings)
        conflicts = await _check_days(plan, pool, budget, seen)
        if not conflicts or iteration == 2 or not state.core_attractions_only or not pool or budget.remaining() <= 0:
            break
        pool = _apply_observations(plan, pool)
        repaired = await _repair(state, plan, pool)
        if not repaired or repaired["route"] == state.route:
            break
        update.update(repaired)
        state = state.model_copy(update=repaired)
        plan = _finalize_impl(state)["final_plan"]
    plan["transport_query_stats"] = budget.stats()
    update["final_plan"] = recheck_saved_transport(plan, {"candidate_pool": list(pool.values())})
    route = deepcopy(state.route)
    for itinerary_day, route_day in zip(plan["days"], route):
        spots = {row["name"]: row for row in itinerary_day.get("timeline", []) if row.get("type") == "attraction"}
        for spot in route_day.get("spots", []):
            row = spots.get(spot.get("name"))
            if row:
                spot.update({key: row[key] for key in ("start_time", "end_time", "period") if key in row})
                for key, clock in (("start_min", "start_time"), ("end_min", "end_time")):
                    if key in spot:
                        spot[key] = _minute(spot.get(clock))
    if route != state.route:
        update["route"] = route
    if plan.get("transport_conflicts"):
        update["approved"] = False
    return update


def _conflict_message(day, leg):
    check = leg["arrival_check"]
    origin, destination = leg["from_name"], leg["to_name"]
    duration = leg["duration_minutes"]
    prefix = f"第{day['day']}天，" if day.get("day") else ""
    detail = f"{prefix}{origin} → {destination}预计 {duration} 分钟，{check['message']}。"
    cutoff = _minute(check.get("deadline"))
    latest_departure = cutoff - duration if cutoff is not None else None
    if latest_departure is None or latest_departure < 0:
        return detail + f"请选择更换{destination}的游览时段或调整游览顺序。"
    options = f"按当前路程估算，最晚需 {_clock(latest_departure)} 从{origin}出发。"
    if check.get("limit_reason") in ("预约", "最迟到达"):
        return detail + options + f"请选择提前出发，或调整{destination}的到达要求。"
    return detail + options + "请选择提前出发或调整游览安排。"


def recheck_saved_transport(plan, state):
    """Refresh only transport-owned assessments in the supplied current plan, offline."""
    if not isinstance(plan.get("days"), list):
        return plan
    old_conflicts = plan.pop("transport_conflicts", [])
    old_notes = plan.pop("transport_notes", [])
    pool = {p["poi_name"]: p for p in (state or {}).get("candidate_pool", []) if p.get("poi_name")}
    _assess_days(plan, pool)
    issues, notes = [], []
    pending = []
    for day in plan["days"]:
        issues.extend(day.get("transport_stop_conflicts", []))
        for leg in day.get("transport_legs", []):
            check = leg.get("arrival_check") or {}
            if check.get("status") == "late":
                issues.append(_conflict_message(day, leg))
            elif check.get("status") == "tight":
                notes.append(f"{leg['to_name']}：{check['message']}。")
            if leg.get("status") in {"pending", "partial", "unavailable"} or check.get("status") == "pending":
                pending.append({"kind": "transport", "day": day.get("day"), "from": leg["from_name"],
                                "to": leg["to_name"], "reason": leg.get("reason") or "部分交通信息待核实"})
    plan["route_issues"] = [item for item in plan.get("route_issues", []) if item not in old_conflicts] + issues
    plan["planning_notes"] = [item for item in plan.get("planning_notes", []) if item not in old_notes] + notes
    plan["transport_notes"] = notes
    if old_conflicts and "approved_before_transport" in plan:
        plan["approved"] = plan.pop("approved_before_transport")
    if issues:
        plan["approved_before_transport"] = plan.get("approved", False)
        plan["approved"] = False
        plan["transport_conflicts"] = issues
    summary = dict(plan.get("validation_summary") or {})
    existing = [p for p in summary.get("pending_checks", plan.get("pending_checks", [])) if not isinstance(p, dict) or p.get("kind") != "transport"]
    hard = [v for v in summary.get("hard_violations", []) if v not in old_conflicts]
    summary.update(pending_checks=existing + pending, hard_violations=hard + issues)
    if issues or summary["pending_checks"] or "validation_summary" in plan:
        summary["status"] = "failed" if summary["hard_violations"] else "needs_verification" if summary["pending_checks"] else "supported_checks_passed"
        plan.update(validation_summary=summary, pending_checks=summary["pending_checks"])
    return plan
