"""Bind a user's visit-specific times to the stops on the displayed itinerary."""
from __future__ import annotations

import re
import unicodedata
from copy import deepcopy
from collections import Counter, defaultdict

from app.planning.schemas import StopTimeRequirement


FIELDS = ("user_departure_time", "user_arrival_deadline")
_TIME = r"(?<![\d.])(?:[01]?\d|2[0-3])[:.]([0-5]\d)(?![\d.])"
_DAY = r"(?:第(?P<day>[1-9]\d?|[一二三四五六七八九十])天)?"
_DEPARTURE = re.compile(_DAY + r"(?:从)?(?P<place>.+?)(?:出发|离开)(?:的)?(?:时刻|时间)?(?:改为|改到|为|是|:)?(?P<clock>" + _TIME + r")", re.I)
_ARRIVAL = re.compile(_DAY + r"(?P<place>.+?)(?:的)?(?:到达要求|到达时刻|到达时间|最迟到达时间)(?:改为|改到|为|是|:)?(?P<clock>" + _TIME + r")", re.I)


def normalized(text):
    return "".join(unicodedata.normalize("NFKC", str(text)).split()).casefold()


def read_clock(text):
    matched = re.fullmatch(_TIME, normalized(text))
    if matched:
        hours, minutes = re.split(r"[:.]", matched.group())
        return f"{int(hours):02d}:{minutes}"
    return None


def mentions_clock(evidence, clock):
    return any(read_clock(m.group()) == clock for m in re.finditer(_TIME, normalized(evidence)))


def explicit_change_evidence(change):
    evidence = normalized(change.evidence)
    if re.search(r"[?？]|假如|如果|例如|比如|能不能|可不可以|可以吗|预计|估计", evidence):
        return False
    action = r"出发|离开|离场" if change.field == FIELDS[0] else r"到达|抵达|赶到|到场|到馆|最迟|最晚"
    return bool(re.search(action, evidence))


def displayed_stops(state):
    """Meals can be present on the displayed route but absent from the planner's POIs."""
    plan = state.final_plan or state.revision_base_plan
    stops = defaultdict(dict)
    pois = {p["name"]: p for p in state.pois if p.get("name")}
    for i, day in enumerate((plan or {}).get("days", []) or state.route, 1):
        for point in day.get("timeline", day.get("spots", [])):
            name = point.get("name")
            if name:
                identity = point.get("poi_id") or point.get("id") or pois.get(name, {}).get("id")
                stops[normalized(name)][day.get("day", i)] = (name, identity)
    return stops


def _day_number(value):
    if value is None:
        return None
    if str(value).isdigit():
        return int(value)
    return "一二三四五六七八九十".index(value) + 1


def resolve_stop(stops, name, day):
    matches = stops.get(normalized(name), {})
    if day is not None:
        return matches.get(day)
    return next(iter(matches.values())) if len(matches) == 1 else None


def explicit_stop_times(notes, stops):
    """Parse fully specified form answers without depending on model extraction."""
    requirements, unmatched = [], []
    for clause in re.split(r"[，,；;。\n]+", notes):
        if not clause.strip():
            continue
        for pattern, field in ((_DEPARTURE, FIELDS[0]), (_ARRIVAL, FIELDS[1])):
            match = pattern.fullmatch(normalized(clause))
            if not match:
                continue
            day = _day_number(match["day"])
            point = resolve_stop(stops, match["place"], day)
            if point:
                requirements.append(StopTimeRequirement(place=point[0], poi_id=point[1], day=day,
                                                        field=field, clock=read_clock(match["clock"])))
                break
        else:
            unmatched.append(clause)
    return requirements, unmatched


def _same_point(requirement, name, poi_id, day):
    if requirement.day is not None and requirement.day != day:
        return False
    if requirement.poi_id and poi_id:
        return requirement.poi_id == poi_id
    return normalized(requirement.place) == normalized(name)


def replace_stop_time(requirements, place, poi_id, day, field, clock):
    kept = [r for r in requirements if not (
        r.field == field and _same_point(r, place, poi_id, r.day if day is None else day)
    )]
    if clock is not None:
        kept.append(StopTimeRequirement(place=place, poi_id=poi_id, day=day, field=field, clock=clock))
    return kept


def saved_stop_times(plan, previous=()):
    requirements = []
    previous = [StopTimeRequirement.model_validate(r) for r in previous or []]
    counts = Counter(normalized(item["name"]) for day in plan.get("days", []) for item in day.get("timeline", []) if item.get("name"))
    for index, day in enumerate(plan.get("days", []), 1):
        for item in day.get("timeline", []):
            for field in FIELDS:
                if item.get("name") and (clock := read_clock(item.get(field))):
                    poi_id = item.get("poi_id") or item.get("id")
                    day_number = day.get("day", index)
                    prior = next((r for r in previous if r.field == field and r.clock == clock and
                                  _same_point(r, item["name"], poi_id, day_number)), None)
                    scope = prior.day if prior else day_number if counts[normalized(item["name"])] > 1 else None
                    requirements.append(StopTimeRequirement(place=item["name"], poi_id=poi_id, day=scope,
                                                            field=field, clock=clock))
    return requirements


def apply_stop_times(days, requirements):
    for index, day in enumerate(days, 1):
        for item in day.get("timeline", []):
            if not item.get("name"):
                continue
            for field in FIELDS:
                item.pop(field, None)
            for r in requirements:
                if _same_point(r, item["name"], item.get("poi_id") or item.get("id"), day.get("day", index)):
                    item[r.field] = r.clock


def recover_misread_bookings(state, notes, historical):
    """Older revision checkpoints sometimes converted the form answers into appointments."""
    if not historical or not state.final_plan or re.search(r"预约|预订|预定|订票|改约|票面|订位|场次", notes):
        return {}
    parent = state.revision_base_plan
    constraints = list(state.effective_constraints)
    plan = deepcopy(state.final_plan)
    pool = deepcopy(state.candidate_pool)
    corrected = False
    for r in historical:
        # Match only the exact synthetic record written by the previous extraction code.
        record = {"category": "schedule_preference", "polarity": "require", "value_text": f"{r.place}预约 {r.clock}"}
        if record not in constraints or record in parent.get("effective_constraints", []):
            continue
        other = [c for c in [*constraints, *parent.get("effective_constraints", [])] if c != record]
        if any(normalized(r.place) in normalized(c.get("value_text", "")) and
               re.search(r"预约|固定|订位|开场", str(c.get("value_text", ""))) for c in other):
            continue
        if any(_same_point(r, row.get("name", ""), row.get("poi_id") or row.get("id"), day.get("day"))
               and row.get("booking_time") for day in parent.get("days", []) for row in day.get("timeline", [])):
            continue
        constraints = [c for c in constraints if c != record]
        plan["effective_constraints"] = [c for c in plan.get("effective_constraints", []) if c != record]
        for day in plan.get("days", []):
            for row in day.get("timeline", []):
                if (_same_point(r, row.get("name", ""), row.get("poi_id") or row.get("id"), day.get("day"))
                        and row.get("booking_time") == r.clock and not row.get("arrival_lead_minutes")):
                    row.pop("booking_time")
        hour, minute = map(int, r.clock.split(":"))
        for candidate in pool:
            if (normalized(candidate.get("poi_name", "")) == normalized(r.place)
                    and not candidate.get("evidence_constraint_ids") and not candidate.get("arrival_lead_minutes")
                    and candidate.get("fixed_start_min") == hour * 60 + minute):
                candidate["fixed_start_min"] = None
        corrected = True
    return {"final_plan": plan, "effective_constraints": constraints, "candidate_pool": pool} if corrected else {}
