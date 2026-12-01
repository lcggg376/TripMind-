"""Render a complete saved day to a PDF or a long PNG."""
from __future__ import annotations

import io
import os
import re
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

MODES = {"metro": "地铁", "bus": "公交", "walking": "步行", "driving": "驾车", "taxi": "打车", "transfer": "换乘"}


def _font(size, *, bold=False):
    candidates = [
        os.environ.get("ITINERARY_EXPORT_FONT", ""),
        "C:/Windows/Fonts/NotoSansSC-VF.ttf",
        "C:/Windows/Fonts/msyhbd.ttc" if bold else "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/msyh.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    ]
    for path in candidates:
        if path and Path(path).is_file():
            font = ImageFont.truetype(path, size)
            try:
                font.set_variation_by_name("Bold" if bold else "Regular")
            except (OSError, ValueError, AttributeError):
                pass
            return font
    raise RuntimeError("缺少中文字体，请配置 ITINERARY_EXPORT_FONT")


def _lines(plan, day, number):
    stops = [item for item in day.get("timeline") or []
             if item.get("type") != "note" and item.get("name")]
    route = [str(item["name"]) for item in stops]
    legs = day.get("transport_legs") or []
    if legs and route and legs[0].get("to_name") == route[0]:
        route.insert(0, str(legs[0].get("from_name") or "出发地"))
    if legs and route and legs[-1].get("from_name") == route[-1] and legs[-1].get("to_name"):
        route.append(str(legs[-1]["to_name"]))
    lines = [("title", f"{plan.get('destination') or '旅行'} · 第 {number} 天"),
             ("subtitle", str(day.get("date") or "")),
             ("body", str(day.get("theme") or "")),
             ("heading", "当天路线总览"),
             ("overview", "  →  ".join(route) if route else "当天暂无已安排地点"),
             ("map", ""),
             ("heading", "按时间查看行程")]
    for title, key in (("热门打卡景点", "checkin_spots"), ("当地美食", "local_foods")):
        values = day.get(key) or []
        lines.append(("body", f"{title}：{'、'.join(values) if values else '待补充'}"))
    if plan.get("hotel"):
        lines.append(("body", f"住宿：{plan['hotel']}"))
    emitted = set()

    def add_leg(index, leg):
        emitted.add(index)
        duration = leg.get("duration_minutes")
        lines.append(("leg", f"交通  {leg.get('from_name', '')} → {leg.get('to_name', '')}"))
        detail = MODES.get(leg.get('mode'), leg.get('mode') or '待核实')
        if duration is not None:
            detail += f"  全程约 {duration} 分钟"
        if leg.get("station_count") is not None:
            detail += f"  共 {leg['station_count']} 站"
        if leg.get("transfers"):
            detail += f"  换乘 {leg['transfers']} 次"
        lines.append(("body", detail))
        if leg.get("status") not in ("verified",):
            lines.append(("body", f"交通状态：{leg.get('reason') or '待核实'}"))
        elif leg.get("reason"):
            lines.append(("body", str(leg["reason"])))
        if leg.get("departure_time"):
            lines.append(("body", f"计划 {leg['departure_time']} 出发"))
        if (leg.get("arrival_check") or {}).get("message"):
            lines.append(("body", leg["arrival_check"]["message"]))
        previous_ride = None
        for segment_index, segment in enumerate(leg.get("segments") or [], 1):
            mode = MODES.get(segment.get("mode"), segment.get("mode") or "")
            ride = segment.get("mode") in ("metro", "bus")
            if ride and previous_ride:
                transfer = previous_ride.get("to_name") or segment.get("from_name") or ""
                lines.append(("body", f"换乘 · {transfer}"))
            if ride:
                previous_ride = segment
            route = f"{segment_index}. " + (segment.get("line") or mode)
            if segment.get("direction"):
                route += f"（{segment['direction']}方向）"
            if segment.get("from_name") or segment.get("to_name"):
                origin = segment.get("from_name", "")
                destination = segment.get("to_name", "")
                route += f"  {origin}{'上车' if ride and origin else ''} → {destination}{'下车' if ride and destination else ''}"
            if segment.get("station_count") is not None:
                route += f"  {segment['station_count']} 站"
            if segment.get("duration_minutes") is not None:
                route += f"  约 {segment['duration_minutes']} 分钟"
            if segment.get("distance_m") is not None:
                route += f"  {segment['distance_m']:g} 米"
            lines.append(("body", route))
            if segment.get("stations"):
                lines.append(("body", "途经：" + " → ".join(segment["stations"])))
            if ride and (not segment.get("stations") or segment.get("stations_complete") is False):
                lines.append(("body", "完整站序待核实"))
            if segment.get("entrance") or segment.get("exit"):
                lines.append(("body", "  ".join(filter(None, [f"{segment['entrance']}进站" if segment.get("entrance") else "", f"{segment['exit']}出站" if segment.get("exit") else ""]))))

    if legs and stops and legs[0].get("to_name") == stops[0].get("name"):
        add_leg(0, legs[0])
    for item in day.get("timeline") or []:
        if item.get("type") == "note":
            lines.append(("body", f"备注：{item.get('content') or item.get('notes') or ''}"))
            continue
        name = str(item.get("name") or item.get("title") or "未命名安排")
        start, end = item.get("start_time") or item.get("start") or "", item.get("end_time") or item.get("end") or ""
        timing = f"{start}–{end}" if start and end else start or end
        if not timing:
            timing = {"breakfast": "早餐", "lunch": "午餐", "dinner": "晚餐"}.get(item.get("type"), "时间待定")
        lines.append(("stop", f"{timing}  {name}".strip()))
        if start and end:
            try:
                duration = int((datetime.strptime(end, "%H:%M") - datetime.strptime(start, "%H:%M")).total_seconds() / 60)
                if duration > 0:
                    hours, minutes = divmod(duration, 60)
                    stay = (f"{hours} 小时 " if hours else "") + (f"{minutes} 分钟" if minutes else "")
                    lines.append(("body", f"建议停留 {stay.strip()}"))
            except (ValueError, TypeError):
                pass
        for label, key in (("地址", "address"), ("营业时间", "open_time"), ("电话", "tel"), ("费用", "cost"),
                           ("预约", "booking_time"), ("到达要求", "user_arrival_deadline"),
                           ("出发要求", "user_departure_time"), ("说明", "reason"), ("备注", "notes"), ("贴士", "tip")):
            value = item.get(key)
            if isinstance(value, (str, int, float)) and str(value).strip() not in ("", "[]", "{}"):
                lines.append(("body", f"{label}：{value}"))
        for index, leg in enumerate(legs):
            if index not in emitted and leg.get("from_name") == name:
                add_leg(index, leg)
                break
    for index, leg in enumerate(legs):
        if index not in emitted:
            add_leg(index, leg)
    management = plan.get("management") or {}
    for key, title in (("places", "地点"), ("transport", "交通"), ("dining", "餐饮"),
                       ("reservations", "预订"), ("expenses", "费用"), ("packing", "行李清单")):
        entries = [r for r in management.get(key, []) if r.get("day") in (None, "", number, str(number))]
        if not entries:
            continue
        lines.append(("heading", title))
        for row in entries:
            parts = [str(row.get("title") or "未命名")]
            if row.get("amount") not in (None, ""):
                parts.append(f"¥{row['amount']}")
            if row.get("detail"):
                parts.append(str(row["detail"]))
            if key == "packing":
                parts.insert(0, "已收拾" if row.get("packed") else "待收拾")
            lines.append(("body", " · ".join(parts)))
    if plan.get("notes"):
        lines.extend([("heading", "旅行备注"), ("body", str(plan["notes"]))])
    return [(style, text) for style, text in lines if text or style == "map"]


def render_day(plan, day, number, fmt):
    from app.planning.export_map import make_day_map

    width, margin = 1200, 82
    fonts = {"title": _font(54, bold=True), "subtitle": _font(26), "heading": _font(34, bold=True),
             "overview": _font(27), "stop": _font(33, bold=True), "leg": _font(26, bold=True), "body": _font(25),
             "details": _font(25), "travel": _font(25), "time": _font(24),
             "step": _font(25), "stations": _font(24)}
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    wrapped = []
    group = 0
    context = None
    for style, text in _lines(plan, day, number):
        if style in ("title", "heading", "overview", "map", "stop", "leg"):
            group += 1
        if style in ("stop", "leg"):
            context = style
        elif style == "heading":
            context = None
        if style == "map":
            map_image = make_day_map(plan, day, width=width - 2 * margin)
            if map_image and map_image.height > 1100:
                # Preserve every pixel when a long legend spans multiple pages.
                top = 0
                while top < map_image.height:
                    bottom = min(top + 1100, map_image.height)
                    if bottom < map_image.height:
                        background = map_image.convert("RGB").getpixel((0, bottom - 1))
                        for candidate in range(bottom - 1, max(top + 100, bottom - 50), -1):
                            row = map_image.crop((0, candidate, map_image.width, candidate + 1)).convert("RGB")
                            if row.getextrema() == tuple((channel, channel) for channel in background):
                                bottom = candidate + 1
                                break
                    wrapped.append(("map", map_image.crop((0, top, map_image.width, bottom)), (group, top)))
                    top = bottom
            else:
                wrapped.append(("map", map_image, (group, 0)))
            continue
        if style == "body" and re.match(r"^\d+\. ", text):
            style = "step"
        elif style == "body" and text.startswith(("途经：", "换乘 ·")):
            style = "stations"
        elif style == "body" and context:
            style = "details" if context == "stop" else "travel"
        font = fonts[style]
        stop_time = ""
        if style == "stop" and "  " in text:
            stop_time, text = text.split("  ", 1)
        inset = 210 if style in ("stop", "leg", "details", "travel", "step", "stations") else 0
        available = width - 2 * margin - inset - 30
        for paragraph in text.splitlines() or [""]:
            line = ""
            first_line = True
            parts = paragraph.split("  →  ")
            tokens = ([piece + ("  →  " if index < len(parts) - 1 else "")
                       for index, piece in enumerate(parts)] if style == "overview"
                      else re.findall(r"(?:换乘|共|约)?\s*\d+(?:\.\d+)?\s*(?:分钟|站|次|米)|\d+(?:\.\d+)?|[A-Za-z]+|.", paragraph))
            for token in tokens:
                if line and measure.textlength(line + token, font=font) > available:
                    wrapped.append((style, (stop_time if first_line else "", line) if style == "stop" else line, group))
                    first_line = False
                    line = ""
                if measure.textlength(token, font=font) <= available:
                    line += token
                else:
                    for char in token:
                        if line and measure.textlength(line + char, font=font) > available:
                            wrapped.append((style, (stop_time if first_line else "", line) if style == "stop" else line, group))
                            first_line = False
                            line = ""
                        line += char
            wrapped.append((style, (stop_time if first_line else "", line) if style == "stop" else line, group))

    rows = []
    for style, content, group in wrapped:
        if style == "map":
            rows.append((style, content, (content.height if content else 60) + 24, group))
        else:
            gap = {"title": 83, "subtitle": 48, "heading": 92, "overview": 50,
                   "stop": 86, "leg": 76, "body": 43, "details": 43, "travel": 43, "step": 48, "stations": 43}[style]
            rows.append((style, content, gap, group))
    height = 160 + sum(row[2] for row in rows)
    if height > 60000:
        raise ValueError("行程内容过长，请分天整理后再导出")

    colors = {"title": "#182e38", "heading": "#182e38", "overview": "#284d5d",
              "stop": "#182e38", "leg": "#236586", "subtitle": "#73828a", "body": "#42545d",
              "details": "#42545d", "travel": "#5b707b", "step": "#263e4a", "stations": "#667e89"}

    def paint(canvas, style, content, y, gap):
        draw = ImageDraw.Draw(canvas)
        if style == "map":
            if content:
                canvas.paste(content.convert("RGB"), (margin, y))
            else:
                draw.rounded_rectangle((margin, y, width - margin, y + 55), radius=12, fill="#edf2f6")
                draw.text((margin + 18, y + 10), "地图位置待补充", font=fonts["body"], fill=colors["subtitle"])
            return
        if style == "heading":
            draw.line((margin, y + 4, width - margin, y + 4), fill="#dbe4e6", width=2)
            draw.text((margin, y + 18), content, font=fonts[style], fill=colors[style])
        elif style == "stop":
            draw.line((margin, y + 6, width - margin, y + 6), fill="#dbe4e6", width=2)
            clock, name = content
            draw.text((margin, y + 26), clock, font=fonts["time"], fill=colors["leg"])
            draw.text((margin + 210, y + 22), name, font=fonts[style], fill=colors[style])
        elif style == "leg":
            draw.text((margin + 210, y + 19), content, font=fonts[style], fill=colors[style])
        else:
            inset = 240 if style in ("step", "stations") else 210 if style in ("details", "travel") else 0
            draw.text((margin + inset, y + 3), content, font=fonts[style], fill=colors[style])

    output = io.BytesIO()
    if fmt == "png":
        image = Image.new("RGB", (width, height), "#ffffff")
        y = 58
        for style, content, gap, _ in rows:
            paint(image, style, content, y, gap)
            y += gap
        image.save(output, format="PNG", optimize=True)
    else:
        page_height = 1697
        pages = []
        page = Image.new("RGB", (width, page_height), "#ffffff")
        ypos = 70
        for index, (style, content, gap, group) in enumerate(rows):
            if index == 0 or group != rows[index - 1][3]:
                group_height = 0
                for later in rows[index:]:
                    if later[3] != group:
                        break
                    group_height += later[2]
                if group_height <= page_height - 155 and ypos + group_height > page_height - 85:
                    pages.append(page)
                    page = Image.new("RGB", (width, page_height), "#ffffff")
                    ypos = 70
            next_gap = rows[index + 1][2] if index + 1 < len(rows) and style in ("title", "heading", "stop", "leg") else 0
            if ypos + gap + next_gap > page_height - 85:
                pages.append(page)
                page = Image.new("RGB", (width, page_height), "#ffffff")
                ypos = 70
            paint(page, style, content, ypos, gap)
            ypos += gap
        pages.append(page)
        for i, page in enumerate(pages, 1):
            painter = ImageDraw.Draw(page)
            painter.line((margin, page_height - 65, width - margin, page_height - 65), fill="#e1e9f0", width=2)
            painter.text((width - margin - 92, page_height - 53), f"{i} / {len(pages)}",
                         font=fonts["subtitle"], fill=colors["subtitle"])
        pages[0].save(output, format="PDF", save_all=True, append_images=pages[1:], resolution=144.0)
    return output.getvalue()
