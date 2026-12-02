"""Refresh derived fields after a route edit, without making network requests."""
from __future__ import annotations

from collections import defaultdict, deque

from app.planning.local_highlights import project_highlights
from app.planning.stay import project_stay_and_titles


def legs_of(plan):
    for day in plan.get("days") or []:
        yield from day.get("transport_legs") or []


def progress(plan):
    legs = list(legs_of(plan))
    completed = sum(leg.get("status") in {"verified", "partial"} for leg in legs)
    return {"total": len(legs), "completed": completed, "pending": len(legs) - completed}


def refresh_details(plan, state, previous=None, *, restart=False):
    from app.planning.transport import build_transport_legs
    project_stay_and_titles(plan)

    # Only the persisted version can supply reusable answers on manual edits.
    stored = defaultdict(deque)
    if not restart:
        source = previous if previous is not None else plan
        for i, day in enumerate(source.get("days") or []):
            for leg in day.get("transport_legs") or []:
                stored[day.get("day", i), leg.get("leg_id")].append(leg)
    for i, day in enumerate(plan.get("days") or []):
        expected = build_transport_legs(plan, day)
        current = []
        for leg in expected:
            matches = stored[day.get("day", i), leg["leg_id"]]
            current.append({**matches.popleft(), "lodging_connection": leg["lodging_connection"]} if matches else leg)
        day["transport_legs"] = current
    if plan.get("days"):
        from app.planning.transport_schedule import recheck_saved_transport
        recheck_saved_transport(plan, state or {})
    if "guide_matches" in plan:
        from app.planning.guide_grounding import adopted_places
        plan["guide_adoptions"] = adopted_places(plan["guide_matches"], plan.get("days") or [])
    project_highlights(plan, state or {})
