"""Build a travel journal from the same saved itinerary shown in the detail view."""
from __future__ import annotations

import io
import math
import os
import shutil
import subprocess
from datetime import date, timedelta
from html import escape
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore

from PIL import Image

from app.planning.day_export import MODES, day_information, leg_details, stop_details
from app.planning.export_map import _position, _world

ASSETS = Path(__file__).with_name("journal_assets")
SLOTS = BoundedSemaphore(2)
SKETCHES = {"坡子街美食城": (0, "坡子街"), "五一广场": (1, "五一广场"),
            "文和友(海信广场)": (2, "文和友"), "杜甫江阁": (3, "杜甫江阁")}
DETAIL_TITLES = {"route": "地点与交通", "supplies": "食宿与随行清单"}


def h(value):
    return escape("" if value is None else str(value))


def paragraphs(values):
    return "".join(f"<p>{h(v)}</p>" for v in values if v is not None and v != "")


def day_date(plan, day, number):
    if day.get("date"):
        return str(day["date"])
    try:
        return (date.fromisoformat(plan["start_date"]) + timedelta(days=number - 1)).isoformat()
    except (KeyError, ValueError, TypeError, OverflowError):
        return ""


def stop_name(item):
    return item.get("name") or item.get("title") or "未命名安排"


def clock_range(item):
    start = item.get("start_time") or item.get("start")
    end = item.get("end_time") or item.get("end")
    return "–".join(str(t) for t in (start, end) if t) or {
        "breakfast": "早餐", "lunch": "午餐", "dinner": "晚餐"}.get(item.get("type"), "时间待定")


def position(value):
    if isinstance(value, str):
        value = value.split(",")
    return _position(value)


def route_figure(plan, stops, legs, number):
    stay = plan.get("hotel_location") or {}
    hotel = plan.get("hotel") or (stay.get("name") if isinstance(stay, dict) else None)
    endpoints = {}
    paths = []
    missing_legs = 0
    for leg in legs:
        for side in ("from", "to"):
            point = position(leg.get(side + "_location"))
            if point and leg.get(side + "_name"):
                endpoints[leg[side + "_name"]] = point
        before = len(paths)
        for raw in leg.get("geometry") or []:
            segment = [p for entry in raw if (p := position(entry))]
            if len(segment) >= 2:
                paths.append(segment)
        missing_legs += len(paths) == before
    markers = []
    missing_stops = 0
    for index, item in enumerate(stops, 1):
        name = stop_name(item)
        point = position(item.get("location")) or endpoints.get(name)
        if name == hotel:
            point = point or position(stay)
        if point:
            markers.append((name, point, str(index), name == hotel))
        else:
            missing_stops += 1
    if hotel and (point := position(stay)):
        endpoints.setdefault(hotel, point)
    marked = {name for name, *_ in markers}
    for name, point in endpoints.items():
        if name not in marked:
            markers.append((name, point, "宿" if name == hotel else "·", name == hotel))

    points = [_world(p) for p in chain((m[1] for m in markers), *paths)]
    figure = ["<figure><h2>当天路线</h2>"]
    if points:
        xs, ys = zip(*points)
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        scale = min(228 / max(max(xs) - min(xs), 1e-7), 195 / max(max(ys) - min(ys), 1e-7))

        def project(p):
            x, y = _world(p)
            return round(145 + (x - cx) * scale), round(129 + (y - cy) * scale)

        grid = f"grid-{number}"
        figure.append(f'<svg viewBox="0 0 290 258" role="img" aria-label="已保存的地点和交通轨迹">'
                      f'<defs><pattern id="{grid}" width="29" height="29" patternUnits="userSpaceOnUse">'
                      '<path d="M29 0H0V29" fill="none" stroke="#d7d0bb" stroke-width=".7"/></pattern></defs>'
                      f'<rect width="290" height="258" fill="url(#{grid})"/><text x="261" y="17" fill="#687261" font-size="11">↑ 北</text>')
        for path in paths:
            coords = " ".join(f"{x},{y}" for x, y in map(project, path))
            figure.append(f'<polyline points="{coords}" fill="none" stroke="#995c43" stroke-width="2" stroke-linejoin="round"/>')
        placed = []
        for name, point, label, is_hotel in markers:
            x, y = a, b = project(point)
            for step in range(48):
                if all(math.hypot(a - u, b - v) >= 23 for u, v in placed):
                    break
                radius = 14 + step // 8 * 10
                a = max(12, min(278, round(x + radius * math.cos(step * math.pi / 4))))
                b = max(12, min(246, round(y + radius * math.sin(step * math.pi / 4))))
            placed.append((a, b))
            figure.append(f'<g><title>{h(name)}</title><line x1="{x}" y1="{y}" x2="{a}" y2="{b}" stroke="#837761"/>')
            if is_hotel:
                figure.append(f'<rect x="{a-10}" y="{b-10}" width="20" height="20" rx="4" fill="#875d37"/>')
            else:
                figure.append(f'<circle cx="{a}" cy="{b}" r="10" fill="#356757"/>')
            figure.append(f'<text x="{a}" y="{b+4}" text-anchor="middle" font-size="12" fill="white">{label}</text></g>')
        figure.append("</svg><figcaption>编号对应时间线，方形标记住宿，实线为已保存的交通轨迹。</figcaption>")
        if missing_stops or missing_legs:
            missing = [f"{missing_stops} 个地点缺少坐标" if missing_stops else "",
                       f"{missing_legs} 段交通暂无轨迹" if missing_legs else ""]
            figure.append(f'<p class="map-note">{" · ".join(filter(None, missing))}</p>')
    else:
        figure.append('<p class="map-empty">暂无已保存的路线位置</p>')
    if "长沙" in str(plan.get("destination") or ""):
        sketches = []
        for index, item in enumerate(stops, 1):
            entry = SKETCHES.get(stop_name(item))
            if entry:
                offset, label = entry
                sketches.append(f'<div><i class="plate" style="background-position:{offset*100/3:.3f}% center"></i>'
                                f'<small>{index} · {label}</small></div>')
        if sketches:
            figure.append('<div class="sketches">' + "".join(sketches) + "</div>")
    return "".join(figure) + "</figure>"


def sheet(label, body, number=0, section=None):
    accent = ("#995039", "#3e6958", "#46677a")[max(number - 1, 0) % 3]
    page = f";page:{section}-{number}" if section else ""
    return (f'<article class="sheet" style="--accent:{accent}{page}"><header class="folio"><div>'
            f'<b>TripMind</b> 旅行手帐</div><span>{h(label)}</span></header>{body}</article>')


def cover(plan, days, city):
    title = f"{city} · {len(days)} 日"
    dates = [day_date(plan, day, n) for n, day in days]
    span = " — ".join(dict.fromkeys(filter(None, [plan.get("start_date") or dates[0], plan.get("end_date") or dates[-1]])))
    illustrated = "长沙" in city
    hero = (f'<section class="cover{" illustrated" if illustrated else ""}"><h1>{h(title)}</h1>'
            f'<p>{h(span or "日期待定")}</p></section>')
    if illustrated:
        hero += '<p class="caption">湘江岸边 · 城市速写</p>'
    rows = []
    for (n, day), when in zip(days, dates):
        route = " → ".join(str(stop_name(s)) for s in day.get("timeline") or [] if s.get("type") != "note")
        rows.append(f'<section class="day-row"><div class="day-tag">Day<b>{n:02}</b></div><div>'
                    f'<h3>{h(day.get("theme") or f"第 {n} 天")}</h3><p>{h(route or "暂无已安排地点")}</p>'
                    f'</div><time>{h(when[5:] if len(when) == 10 else when)}</time></section>')
    stay = day_information(plan, days[0][1], days[0][0])["住宿"]
    return sheet("全程总览", hero + '<h2 class="rule-title">全程行程一览</h2>' + "".join(rows)
                 + '<div class="notes"><div><h3>住宿</h3>' + paragraphs(stay[:2]) +
                 '</div><div><h3>出行日期</h3>' + paragraphs([span or "日期待定"]) + '</div></div>')


def day_sheets(plan, number, day, city):
    rows = day.get("timeline") or []
    stops = [row for row in rows if row.get("type") != "note"]
    legs = day.get("transport_legs") or []
    ref = day_information(plan, day, number)
    date_text = day_date(plan, day, number)
    label = f"{city} / 第 {number} 天"
    intro = (f'<header class="day-head"><small>Day {number:02} <time>{h(date_text)}</time></small>'
             f'<h1>{h(day.get("theme") or label)}</h1></header>')
    timeline = []
    stop_index = 0
    unused = list(legs)
    for item in rows:
        if item.get("type") == "note":
            timeline.append(f'<li class="aside">{h(item.get("content") or item.get("notes"))}</li>')
            continue
        stop_index += 1
        name = stop_name(item)
        leg = next((leg for leg in unused if leg.get("from_name") == name), None)
        travel = ""
        if leg:
            unused.remove(leg)
            mode = MODES.get(leg.get("mode"), leg.get("mode") or "")
            mins = leg.get("duration_minutes")
            duration = f"{mode}约 {mins} 分钟" if mins is not None else "交通待核实"
            travel = f'<span class="leg">至{h(leg.get("to_name"))} · {h(duration)}</span>'
        timeline.append(f'<li class="stop"><b>{stop_index}</b><time>{h(clock_range(item))}</time><h3>{h(name)}</h3>'
                        + paragraphs([item.get("address")]) + travel + "</li>")
    departure = ""
    if legs and legs[0].get("from_name") and (not stops or legs[0]["from_name"] != stop_name(stops[0])):
        departure = f'<p class="departure">从 {h(legs[0]["from_name"])} 出发</p>'
    notes = ('<div class="notes"><div><h3>当天天气</h3>' + paragraphs(ref["天气"][:2])
             + '</div><div><h3>住宿</h3>' + paragraphs(ref["住宿"][:2]) + '</div></div>')
    map_html = route_figure(plan, stops, legs, number)
    overview = (intro + '<div class="route-layout">' + map_html + '<section class="timeline"><h2>当天时间线</h2>'
                + departure + '<ol>' + ("".join(timeline) or "<li>当天暂无已安排地点</li>") + '</ol></section></div>' + notes)
    if day.get("checkin_spots"):
        overview += paragraphs(["热门打卡景点 · " + "、".join(map(str, day["checkin_spots"]))])

    def detail_title(value):
        return f'<header class="detail-head"><h1>{value}</h1><small>Day {number:02} · {h(date_text or "日期待定")}</small></header>'

    places = [f'<h3>{i}　{h(stop_name(item))}　<time>{h(clock_range(item))}</time></h3>'
              + paragraphs(stop_details(item)) for i, item in enumerate(stops, 1)]
    transport = [f'<h3>{h(leg.get("from_name") or "出发地")} → {h(leg.get("to_name") or "目的地")}</h3>'
                 + paragraphs(leg_details(leg)) for leg in legs]
    details = detail_title(DETAIL_TITLES["route"])
    for category, actual, empty in (("地点", places, "暂无地点安排"), ("交通", transport, "暂无交通安排")):
        details += f'<section class="detail"><h2>{category}</h2>' + (
            "".join(actual) + paragraphs(ref[category]) or paragraphs([empty])) + '</section>'
    supplies = detail_title(DETAIL_TITLES["supplies"])
    for category in ("住宿", "餐饮", "天气", "预订", "费用", "行李清单"):
        supplies += f'<section class="detail"><h2>{category}</h2>{paragraphs(ref[category])}</section>'
    if plan.get("notes"):
        supplies += '<section class="detail"><h2>旅行备注</h2>' + paragraphs([plan["notes"]]) + '</section>'
    return sheet(label, overview, number) + sheet(label, details, number, "route") + sheet(label, supplies, number, "supplies")


def journal_html(plan, days, whole_trip):
    city = str(plan.get("destination") or "旅行")
    body = cover(plan, days, city) if whole_trip else ""
    body += "".join(day_sheets(plan, n, d, city) for n, d in days)
    # Running headings keep long station lists identifiable across printed pages.
    headers = "".join(
        f'@page {key}-{n} {{ @top-right {{ content:"第 {n} 天 · {title}";'
        'font:8pt sans-serif;color:#58665a } }'
        for n, _ in days for key, title in DETAIL_TITLES.items())
    return ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
            'style-src file: \'unsafe-inline\'; img-src file:">'
            f'<title>{h(city)} · 旅行手帐</title><link rel="stylesheet" href="{ASSETS.as_uri()}/journal.css"><style>{headers}</style>'
            f'</head><body><main>{body}</main></body></html>')


def render_journal(plan, days, fmt, *, whole_trip):
    if fmt not in ("pdf", "png") or not days:
        raise ValueError("请选择有效的导出格式和日期")
    node = shutil.which(os.getenv("TRIPMIND_NODE") or "node")
    if not node:
        raise RuntimeError("旅行手帐导出需要在服务端安装 Node.js")
    if not SLOTS.acquire(timeout=5):
        raise RuntimeError("当前导出任务较多，请稍后重试")
    try:
        with TemporaryDirectory(prefix="tripmind-journal-") as tmp:
            directory = Path(tmp)
            (directory / "journal.html").write_text(journal_html(plan, days, whole_trip), encoding="utf-8")
            try:
                result = subprocess.run([node, str(ASSETS / "render.cjs"), fmt, tmp], capture_output=True,
                                        timeout=100, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError("手帐生成超时，请重试或分天导出") from exc
            if result.returncode == 2:
                raise ValueError("行程超过长图尺寸上限，请选择整趟 PDF 或分天导出 PNG")
            if result.returncode:
                if b"RENDERER_UNAVAILABLE" in result.stderr:
                    raise RuntimeError("旅行手帐渲染器尚未就绪，请在服务端安装 Playwright 和 Chromium")
                raise RuntimeError("旅行手帐生成失败，请稍后再试")
            if fmt == "pdf":
                return (directory / "journal.pdf").read_bytes()
            tiles = sorted(directory.glob("tile-*.png"))
            if not tiles:
                raise RuntimeError("旅行长图生成失败，请重试")
            if len(tiles) == 1:
                return tiles[0].read_bytes()
            sizes = []
            for path in tiles:
                with Image.open(path) as tile:
                    sizes.append(tile.size)
            with Image.new("RGB", (sizes[0][0], sum(height for _, height in sizes))) as merged:
                offset = 0
                for path in tiles:
                    with Image.open(path) as tile:
                        merged.paste(tile, (0, offset))
                        offset += tile.height
                with io.BytesIO() as buffer:
                    merged.save(buffer, "PNG")
                    return buffer.getvalue()
    finally:
        SLOTS.release()
