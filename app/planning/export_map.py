"""Draw the saved day's points and verified paths on a static map or schematic."""
from __future__ import annotations

import io
import math
import os
import threading
import time
from collections import OrderedDict
from urllib.parse import urlencode
from urllib.request import urlopen

from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError

from app.core.amap_budget import AmapBudgetExhausted, reserve

_BASE_CACHE = OrderedDict()
_BASE_CACHE_LOCK = threading.Lock()
_BASE_CACHE_SECONDS = 1800
_BASE_CACHE_LIMIT = 24


def _position(value):
    try:
        if isinstance(value, dict):
            lng, lat = float(value["lng"]), float(value["lat"])
        else:
            lng, lat = float(value[0]), float(value[1])
        if math.isfinite(lng) and math.isfinite(lat) and -180 <= lng <= 180 and -85 <= lat <= 85:
            return lng, lat
    except (KeyError, TypeError, ValueError, IndexError):
        pass
    return None


def _world(point):
    lng, lat = point
    sin_lat = math.sin(math.radians(lat))
    return ((lng + 180) / 360, 0.5 - math.log((1 + sin_lat) / (1 - sin_lat)) / (4 * math.pi))


def _load_font(size):
    from app.planning.day_export import _font
    return _font(size)


def _static_base(center, zoom, width, height):
    key = os.getenv("AMAP_API_KEY", "").strip()
    if not key:
        return None
    cache_key = (round(center[0], 6), round(center[1], 6), zoom, width, height)
    now = time.monotonic()
    with _BASE_CACHE_LOCK:
        entry = _BASE_CACHE.get(cache_key)
        if entry and now - entry[0] < _BASE_CACHE_SECONDS:
            _BASE_CACHE.move_to_end(cache_key)
            return entry[1].copy()
        _BASE_CACHE.pop(cache_key, None)
    params = urlencode({"key": key, "location": f"{center[0]:.6f},{center[1]:.6f}",
                        "zoom": zoom, "size": f"{width}*{height}", "scale": 1})
    for attempt in range(2):
        try:
            url = "https://restapi.amap.com/v3/staticmap?" + params
            reserve(url)
            with urlopen(url, timeout=7) as response:
                if not response.headers.get("Content-Type", "").lower().startswith("image/"):
                    return None
                data = response.read(4_000_001)
            if len(data) > 4_000_000:
                return None
            image = Image.open(io.BytesIO(data))
            if image.size != (width, height):
                return None
            image = image.convert("RGB")
            with _BASE_CACHE_LOCK:
                _BASE_CACHE[cache_key] = (time.monotonic(), image.copy())
                _BASE_CACHE.move_to_end(cache_key)
                while len(_BASE_CACHE) > _BASE_CACHE_LIMIT:
                    _BASE_CACHE.popitem(last=False)
            return image
        except (OSError, ValueError, UnidentifiedImageError):
            if attempt == 1:
                return None
        except AmapBudgetExhausted:
            return None
    return None


def make_day_map(plan, day, width=1052):
    points = []
    missing = []
    legs = day.get("transport_legs") or []
    named = {row.get("name") for row in day.get("timeline") or []}
    if legs and legs[0].get("from_name") not in named:
        leg = legs[0]
        if pos := _position(leg.get("from_location")):
            points.append((str(leg.get("from_name") or "出发地"), pos, "spot"))
    for row in day.get("timeline") or []:
        if row.get("type") == "note" or not row.get("name"):
            continue
        pos = _position(row.get("location"))
        if pos:
            kind = "meal" if row.get("type") in {"breakfast", "lunch", "dinner", "meal"} else "spot"
            points.append((str(row["name"]), pos, kind))
        else:
            missing.append(str(row["name"]))
    if legs and legs[-1].get("to_name") not in named:
        leg = legs[-1]
        if pos := _position(leg.get("to_location")):
            points.append((str(leg.get("to_name") or "目的地"), pos, "spot"))
    hotel = plan.get("hotel_location") or {}
    if pos := _position(hotel):
        name = str(hotel.get("name") or "住宿")
        matching = next((i for i, (point_name, _, _) in enumerate(points) if point_name == name), None)
        if matching is None:
            points.append((name, pos, "hotel"))
        else:
            points[matching] = (name, pos, "hotel")

    paths = []
    missing_paths = 0
    for leg in legs:
        valid_paths = []
        for raw in leg.get("geometry") or []:
            path = [position for entry in raw if (position := _position(entry))]
            if len(path) >= 2:
                valid_paths.append(path)
        if valid_paths:
            paths.extend(valid_paths)
        else:
            missing_paths += 1
    if not points and not paths:
        return None

    all_points = [p[1] for p in points] + [pos for path in paths for pos in path]
    world = [_world(pos) for pos in all_points]
    xmin, xmax = min(p[0] for p in world), max(p[0] for p in world)
    ymin, ymax = min(p[1] for p in world), max(p[1] for p in world)
    cx, cy = (xmin + xmax) / 2, (ymin + ymax) / 2
    center = (cx * 360 - 180, math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * cy)))))
    map_w, map_h = min(1024, width), 460
    span_x, span_y = max(xmax - xmin, 0.000002), max(ymax - ymin, 0.000002)
    zoom = max(3, min(17, int(math.floor(math.log2(min(map_w * .78 / (256 * span_x), map_h * .75 / (256 * span_y)))))))
    scale = 256 * 2 ** zoom

    def project(pos):
        x, y = _world(pos)
        return round(map_w / 2 + (x - cx) * scale), round(map_h / 2 + (y - cy) * scale)

    base = _static_base(center, zoom, map_w, map_h)
    fallback = base is None
    if fallback:
        base = Image.new("RGB", (map_w, map_h), "#eaf1f5")
        grid = ImageDraw.Draw(base)
        for x in range(0, map_w, 64):
            grid.line((x, 0, x, map_h), fill="#dbe5ea")
        for y in range(0, map_h, 64):
            grid.line((0, y, map_w, y), fill="#dbe5ea")
    overlay = Image.new("RGBA", (map_w * 2, map_h * 2), (0, 0, 0, 0))
    route_draw = ImageDraw.Draw(overlay)
    for path in paths:
        route_draw.line([(x * 2, y * 2) for x, y in map(project, path)], fill="#2864a8", width=8, joint="curve")
    base = Image.alpha_composite(base.convert("RGBA"), overlay.resize((map_w, map_h), Image.Resampling.LANCZOS)).convert("RGB")
    draw = ImageDraw.Draw(base)
    font = _load_font(18)
    markers = []
    marker_labels = []
    spot_number = 0
    for _, pos, kind in points:
        if kind == "spot":
            spot_number += 1
        label = "住" if kind == "hotel" else "餐" if kind == "meal" else str(spot_number)
        marker_labels.append(label)
        original_x, original_y = project(pos)
        x, y = original_x, original_y
        # Keep nearby labels legible while retaining a line to their true position.
        for attempt in range(1, 33):
            if all((x - px) ** 2 + (y - py) ** 2 >= 32 ** 2 for px, py in markers):
                break
            radius = 34 * math.ceil(attempt / 8)
            angle = (attempt - 1) * math.pi / 4
            x = max(16, min(map_w - 16, original_x + round(radius * math.cos(angle))))
            y = max(16, min(map_h - 16, original_y + round(radius * math.sin(angle))))
        if (x, y) != (original_x, original_y):
            draw.line((original_x, original_y, x, y), fill="#536b7e", width=2)
        markers.append((x, y))
        color = "#9b5c36" if kind == "hotel" else "#dceeff" if kind == "meal" else "#2864a8"
        if kind == "meal":
            draw.polygon(((x, y-16), (x+16, y), (x, y+16), (x-16, y)), fill=color, outline="white", width=2)
        elif kind == "hotel":
            draw.rounded_rectangle((x-15, y-15, x+15, y+15), radius=6, fill=color, outline="white", width=2)
        else:
            draw.ellipse((x-14, y-14, x+14, y+14), fill=color, outline="white", width=2)
        draw.text((x, y), label, font=font, fill="#151a20" if kind == "meal" else "white", anchor="mm")
    if map_w != width:
        base = base.resize((width, round(map_h * width / map_w)), Image.Resampling.LANCZOS)
    map_height = base.height
    legend_font = _load_font(20)
    legend_lines = [(f"{label}  {name}", "#9a5935" if kind == "hotel" else "#254e75")
                    for label, (name, _, kind) in zip(marker_labels, points)]
    if missing:
        legend_lines.append(("未标记位置：" + "、".join(missing), "#745f4c"))
    if missing_paths:
        legend_lines.append((f"{missing_paths} 段交通轨迹待核实", "#745f4c"))
    if fallback:
        legend_lines.insert(0, ("路线示意图（底图暂不可用）", "#536b7e"))
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    wrapped = []
    for label, color in legend_lines:
        line = ""
        for char in label:
            if line and measure.textlength(line + char, font=legend_font) > width - 24:
                wrapped.append((line, color))
                line = ""
            line += char
        wrapped.append((line, color))
    line_count = len(wrapped)
    result = Image.new("RGB", (width, map_height + 20 + 30 * line_count), "white")
    result.paste(base, (0, 0))
    draw = ImageDraw.Draw(result)
    y = map_height + 10
    for label, color in wrapped:
        draw.text((12, y), label, font=legend_font, fill=color)
        y += 30
    return result
