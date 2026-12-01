"""Parse one AMap option at a time so timetable, instructions and geometry stay together."""
from __future__ import annotations

import math
import re


def number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) and value >= 0 else None
    except (TypeError, ValueError):
        return None


def minutes(seconds):
    value = number(seconds)
    return math.ceil(value / 60) if value is not None else None


def _dict(value):
    return value if isinstance(value, dict) else {}


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _list(value):
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _geometry(steps):
    parts = []
    for step in steps:
        points = []
        for pair in _text(step.get("polyline")).split(";"):
            try:
                lng, lat = map(float, pair.split(","))
            except ValueError:
                continue
            if -180 <= lng <= 180 and -90 <= lat <= 90:
                points.append([lng, lat])
        if len(points) >= 2:
            parts.append(points)
    return parts


def _ride(line):
    origin = _text(_dict(line.get("departure_stop")).get("name"))
    destination = _text(_dict(line.get("arrival_stop")).get("name"))
    raw_stations = line.get("via_stops")
    intermediate = [_text(v.get("name")) for v in _list(raw_stations)]
    declared = number(line.get("via_num"))
    list_known = isinstance(raw_stations, list)
    complete = list_known and bool(intermediate) and all(intermediate) and (
        declared is None or len(intermediate) == declared
    )
    if declared == 0 and not intermediate:
        complete = True
    count = int(declared) + 1 if declared is not None and declared.is_integer() else (
        len(intermediate) + 1 if complete else None
    )
    name = _text(line.get("name"))
    direction = _text(line.get("direction")) or _text(line.get("end_stop"))
    if not direction:
        match = re.search(r"(?:--|开往|往)([^()（）]+)[)）]$", name)
        direction = match.group(1) if match else ""
    line_label = re.split(r"[（(]", name, maxsplit=1)[0]
    is_metro = "地铁" in _text(line.get("type")) or "地铁" in line_label or "轨道交通" in line_label
    return {
        "mode": "metro" if is_metro else "bus",
        "line": name, "direction": direction or None, "from_name": origin or None,
        "to_name": destination or None, "stations": [x for x in [origin, *intermediate, destination] if x],
        "station_count": count, "stations_complete": bool(complete and origin and destination),
        "duration_minutes": minutes(line.get("duration")), "distance_m": number(line.get("distance")),
        "geometry": _geometry([line]),
    }


def route_options(payload, mode):
    if str(payload.get("status")) != "1":
        return []
    route = _dict(payload.get("route"))
    options = []
    for item in _list(route.get("transits" if mode == "transit" else "paths")):
        duration = minutes(item.get("duration"))
        segments = []
        rides = []
        incomplete = False
        if mode == "transit":
            for group in _list(item.get("segments")):
                walk = _dict(group.get("walking"))
                if walk:
                    segments.append({"mode": "walking", "distance_m": number(walk.get("distance")),
                                     "duration_minutes": minutes(walk.get("duration")),
                                     "geometry": _geometry(_list(walk.get("steps")))})
                lines = _list(_dict(group.get("bus")).get("buslines"))
                if lines:
                    segment = _ride(lines[0])
                    for gate in ("entrance", "exit"):
                        segment[gate] = _text(_dict(group.get(gate)).get("name")) or None
                    segments.append(segment)
                    rides.append(segment)
                # Rail / coach / taxi legs are not equivalent to a subway ride.
                for other in ("railway", "taxi", "coach"):
                    part = _dict(group.get(other))
                    if part and any(part.values()):
                        segments.append({"mode": other, "line": _text(part.get("name")) or None,
                                         "duration_minutes": minutes(part.get("time")), "geometry": []})
                        incomplete = True
            if not segments:
                continue
            chosen_mode = "metro" if rides and all(r["mode"] == "metro" for r in rides) and not incomplete else "transit"
            if not rides and not incomplete:
                chosen_mode = "walking"
            walk_distance = number(item.get("walking_distance"))
        else:
            chosen_mode = mode
            segments.append({"mode": mode, "duration_minutes": duration,
                             "distance_m": number(item.get("distance")), "geometry": _geometry(_list(item.get("steps")))})
            walk_distance = number(item.get("distance")) if mode == "walking" else 0
        if duration is None and not any(s.get("line") or s.get("geometry") for s in segments):
            continue
        counts = [r["station_count"] for r in rides]
        complete = duration is not None and not incomplete and all(r["stations_complete"] and r["line"] for r in rides)
        options.append({"mode": chosen_mode, "status": "verified" if complete else "partial",
                        "duration_minutes": duration, "walking_distance_m": walk_distance,
                        "transfers": max(0, len(rides) - 1) if not incomplete else None,
                        "station_count": sum(counts) if counts and None not in counts else None,
                        "segments": segments, "geometry": [path for segment in segments for path in segment["geometry"]]})
    return options


def choose_option(options, preference, strict=False):
    preferred_modes = {"transit": {"transit", "metro"}, "metro": {"metro"},
                       "driving": {"driving"}, "walking": {"walking"}}.get(preference)
    if preferred_modes:
        matching = [o for o in options if o["mode"] in preferred_modes]
        options = matching if matching or strict else options

    def score(option):
        duration = option["duration_minutes"]
        transfers = option["transfers"]
        walk = option["walking_distance_m"]
        return (duration is None, walk if preference == "less_walking" and walk is not None else (
                math.inf if preference == "less_walking" else 0),
                duration if duration is not None else math.inf, transfers if transfers is not None else math.inf)
    return min(options, key=score, default=None)
