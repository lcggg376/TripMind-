"""Render a complete saved day to a PDF or a long PNG."""
from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from PIL import ImageFont

MODES = {"metro": "地铁", "bus": "公交", "walking": "步行", "transit": "公共交通", "driving": "驾车", "taxi": "打车", "transfer": "换乘"}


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


def _text(value):
    if isinstance(value, (str, int, float)) and str(value).strip() not in ("[]", "{}"):
        return str(value).strip()
    return ""


def _amount(value):
    text = _text(value)
    return f"¥{text}" if re.fullmatch(r"\d+(?:\.\d+)?", text) else text


def _weather_lines(plan, day, number):
    rows = [row if isinstance(row, dict) else {} for row in (plan.get("weather_forecast") or [])]
    travel_date = day.get("date")
    if not travel_date and plan.get("start_date"):
        try:
            travel_date = (date.fromisoformat(plan["start_date"]) + timedelta(days=number - 1)).isoformat()
        except (TypeError, ValueError):
            pass
    forecast = next((row for row in rows if row.get("date") and row["date"] == travel_date), {})
    if not any(row.get("date") for row in rows) and 0 < number <= len(rows):
        forecast = rows[number - 1]
    lines = []
    for period, title in (("day", "白天"), ("night", "夜间")):
        condition = _text(forecast.get(period + "_weather") or forecast.get(period + "weather"))
        temp = _text(forecast.get(period + "_temp", forecast.get(period + "temp")))
        if period == "day":
            condition = condition or _text(forecast.get("weather"))
            temp = temp or _text(forecast.get("temperature"))
        wind = _text(forecast.get(period + "wind") or forecast.get(period + "_wind"))
        if condition or temp or wind:
            lines.append(title + " · " + "，".join(filter(None, (condition, temp + "℃" if temp else "", wind))))
    if lines:
        lines.append("来源：已保存的高德天气预报")
    else:
        lines.append("暂无当日预报")
    if plan.get("weather_note"):
        lines.append(str(plan["weather_note"]).split("，按晴天")[0])
    return lines


def day_information(plan, day, number):
    """Reader-facing categories shared by the day sheet and the detailed export."""
    stay = plan.get("hotel_location")
    if not isinstance(stay, dict):
        stay = {}
    hotel = plan.get("hotel") or stay.get("name")
    lodging = [hotel] if hotel else []
    if hotel and plan.get("hotel_suggested"):
        lodging.append("推荐住宿 · 待预订")
    lodging.extend(filter(None, (stay.get("address"), plan.get("lodging_note"))))
    sections = {"地点": [], "交通": [], "住宿": lodging, "餐饮": [], "天气": _weather_lines(plan, day, number),
                "预订": [], "费用": [], "行李清单": []}
    if budget := _text(plan.get("trip_budget")):
        sections["费用"].append("全程预算 · " + budget)
    meal_names = {"breakfast": "早餐", "lunch": "午餐", "dinner": "晚餐", "meal": "用餐"}
    for item in day.get("timeline") or []:
        name = item.get("name") or item.get("title")
        if not name or item.get("type") == "note":
            continue
        price = _amount(item.get("cost"))
        if price:
            sections["费用"].append(f"{name} · 参考价 {price}")
        is_meal = item.get("type") in meal_names or item.get("meal_scene") in {"either", "lunch", "dinner"}
        if is_meal and not item.get("no_restaurant"):
            label = meal_names.get(item.get("type"), "餐饮地点")
            sections["餐饮"].append(" · ".join(filter(None, (item.get("start_time"), label, name, f"参考价 {price}" if price else ""))))
        if item.get("booking_time"):
            sections["预订"].append(f"{name} · 预约时段 {item['booking_time']}")
    for dish in day.get("local_foods") or []:
        sections["餐饮"].append(f"{dish} · 每份预算参考 {(day.get('food_budgets') or {}).get(dish) or '价格待询'}")
    management = plan.get("management") or {}
    for key, title in (("places", "地点"), ("transport", "交通"), ("dining", "餐饮"),
                       ("reservations", "预订"), ("expenses", "费用"), ("packing", "行李清单")):
        for row in management.get(key) or []:
            if key != "packing" and row.get("day") not in (None, "", number, str(number)):
                continue
            prefix = ""
            if key == "packing":
                prefix = "已收拾" if row.get("packed") else "待收拾"
            elif key == "expenses":
                prefix = "费用记录"
            sections[title].append(" · ".join(filter(None, (prefix, row.get("title") or "未命名",
                                                          _amount(row.get("amount")), row.get("detail")))))
    if sections["费用"] and not any(s.startswith("费用记录 ·") for s in sections["费用"]):
        sections["费用"].append("尚未添加费用记录")
    empty = {"住宿": "暂未填写住宿", "餐饮": "暂无餐饮安排", "预订": "暂无预订记录",
             "费用": "尚未添加费用记录", "行李清单": "暂未添加行李物品"}
    for title, message in empty.items():
        if not sections[title]:
            sections[title].append(message)
    return sections


def leg_details(leg):
    lines = []
    duration = leg.get("duration_minutes")
    detail = MODES.get(leg.get('mode'), leg.get('mode') or '待核实')
    if duration is not None:
        detail += f"  全程约 {duration} 分钟"
    if leg.get("station_count") is not None:
        detail += f"  共 {leg['station_count']} 站"
    if leg.get("transfers"):
        detail += f"  换乘 {leg['transfers']} 次"
    if leg.get("walking_alternative_minutes") is not None:
        detail += f"  步行备选约 {leg['walking_alternative_minutes']} 分钟"
    lines.append(detail)
    if leg.get("status") not in ("verified",):
        lines.append(f"交通状态：{leg.get('reason') or '待核实'}")
    elif leg.get("reason"):
        lines.append(str(leg["reason"]))
    if leg.get("departure_time"):
        lines.append(f"计划 {leg['departure_time']} 出发")
    if (leg.get("arrival_check") or {}).get("message"):
        lines.append(leg["arrival_check"]["message"])
    previous_ride = None
    for segment_index, segment in enumerate(leg.get("segments") or [], 1):
        mode = MODES.get(segment.get("mode"), segment.get("mode") or "")
        ride = segment.get("mode") in ("metro", "bus")
        if ride and previous_ride:
            transfer = previous_ride.get("to_name") or segment.get("from_name") or ""
            lines.append(f"换乘 · {transfer}")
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
        distance = segment.get("distance_m")
        if _text(distance):
            meters = f"{distance:g}" if isinstance(distance, (int, float)) else str(distance)
            route += f"  {meters} 米"
        lines.append(route)
        if segment.get("stations"):
            lines.append("途经：" + " → ".join(segment["stations"]))
        if ride and (not segment.get("stations") or segment.get("stations_complete") is False):
            lines.append("完整站序待核实")
        if segment.get("entrance") or segment.get("exit"):
            lines.append("  ".join(filter(None, [f"{segment['entrance']}进站" if segment.get("entrance") else "", f"{segment['exit']}出站" if segment.get("exit") else ""])))
    return lines


def stop_details(item):
    start = item.get("start_time") or item.get("start")
    end = item.get("end_time") or item.get("end")
    lines = []
    if start and end:
        try:
            duration = int((datetime.strptime(end, "%H:%M") - datetime.strptime(start, "%H:%M")).total_seconds() / 60)
            if duration > 0:
                hours, minutes = divmod(duration, 60)
                stay = (f"{hours} 小时 " if hours else "") + (f"{minutes} 分钟" if minutes else "")
                lines.append(f"建议停留 {stay.strip()}")
        except (ValueError, TypeError):
            pass
    for label, key in (("地址", "address"), ("营业时间", "open_time"), ("电话", "tel"), ("费用", "cost"),
                       ("预约", "booking_time"), ("到达要求", "user_arrival_deadline"),
                       ("出发要求", "user_departure_time"), ("说明", "reason"), ("备注", "notes"), ("贴士", "tip")):
        value = item.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip() not in ("", "[]", "{}"):
            lines.append(f"{label}：{value}")
    return lines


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
    if day.get("checkin_spots"):
        lines.append(("body", "热门打卡景点：" + "、".join(day["checkin_spots"])))
    emitted = set()

    def add_leg(index, leg):
        emitted.add(index)
        lines.append(("leg", f"交通  {leg.get('from_name', '')} → {leg.get('to_name', '')}"))
        lines.extend(("body", value) for value in leg_details(leg))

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
        lines.extend(("body", value) for value in stop_details(item))
        for index, leg in enumerate(legs):
            if index not in emitted and leg.get("from_name") == name:
                add_leg(index, leg)
                break
    for index, leg in enumerate(legs):
        if index not in emitted:
            add_leg(index, leg)
    for title, details in day_information(plan, day, number).items():
        if details:
            lines.append(("heading", title))
            lines.extend(("body", value) for value in details)
    if plan.get("notes"):
        lines.extend([("heading", "旅行备注"), ("body", str(plan["notes"]))])
    return [(style, text) for style, text in lines if text or style == "map"]


def render_day(plan, day, number, fmt):
    from app.planning.journal import render_journal

    return render_journal(plan, [(number, day)], fmt, whole_trip=False)
