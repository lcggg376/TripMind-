"""Resolve an explicit trip-wide reschedule against the saved itinerary's calendar."""
import re
from copy import deepcopy
from datetime import date, timedelta

from langgraph.types import interrupt
from pydantic import BaseModel, Field

from app.planning.helpers import parse_iso_date, refresh_plan_weather
from app.planning.stop_times import normalized


class TripDateChange(BaseModel):
    evidence: str = Field(description="本轮用户原话中的新旅行日期范围，逐字摘录")
    start_date: str = Field(default="", description="新开始日期 YYYY-MM-DD，不能确定则留空")
    end_date: str = Field(default="", description="新结束日期 YYYY-MM-DD，不能确定则留空")


_MONTH_DAY = r"(?:(\d{4})[年./-])?(\d{1,2})[月./-](\d{1,2})[日号]?"
_RANGE = re.compile(_MONTH_DAY + r"(?:至|到|[-~—–～])(?:" + _MONTH_DAY + r"|(\d{1,2})[日号]?)")
_COMMAND = re.compile(r"(?:请|帮我|请帮我)?(?:把|将)?(?:修改|调整|更改)?(?:整个)?(?:行程|旅行|出行)"
                      r"(?:的)?(?:时间|日期)?(?:修改为|调整为|更改为|改为|改到|改成|调整到|为)(.+)")


def date_only_request(message):
    match = _COMMAND.fullmatch(normalized(message).rstrip("。！!"))
    if match and _RANGE.fullmatch(match[1]):
        return TripDateChange(evidence=match[1])
    return None


def resolve_dates(change, reference):
    match = _RANGE.fullmatch(normalized(change.evidence))
    if match:
        year, month, day, end_year, end_month, end_day, short_day = match.groups()
        if not year and not reference:
            return None
        try:
            start = date(int(year or reference.year), int(month), int(day))
            month2 = int(end_month or month)
            end = date(int(end_year) if end_year else start.year + int(month2 < start.month),
                       month2, int(end_day or short_day))
        except ValueError:
            return None
    else:
        start, end = parse_iso_date(change.start_date), parse_iso_date(change.end_date)
    if start and end and 0 <= (end - start).days < 30:
        return start, end
    return None


async def apply_trip_dates(state, displayed, change):
    dates = resolve_dates(change, state.travel_start_date)
    while not dates:
        answer = interrupt({"question": "请确认改期后的开始和结束日期（1–30 天）。",
                            "missing_fields": ["start_date", "end_date"],
                            "input_schema": {"type": "string", "format": "date-range"}})
        values = re.findall(r"\d{4}-\d{2}-\d{2}", str(answer))
        if len(values) == 2:
            dates = resolve_dates(TripDateChange(evidence="至".join(values)), None)
    start, end = dates
    count = (end - start).days + 1
    weather = await refresh_plan_weather(displayed, state.destination, start, end)
    plan = deepcopy(displayed)
    plan.update(start_date=start.isoformat(), end_date=end.isoformat(), days_count=count, **weather)
    for index, day in enumerate(plan.get("days") or []):
        day["date"] = (start + timedelta(days=index)).isoformat()
        day.pop("transport_legs", None)
    return {"travel_start_date": start, "travel_end_date": end, "days": count,
            "revision_dates_changed": True, "revision_base_plan": plan, **weather}


def check_saved_calendar(plan, start, end):
    expected = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
    actual = [day.get("date") for day in plan.get("days") or []]
    if (actual != expected or plan.get("days_count") != len(expected)
            or plan.get("start_date") != expected[0] or plan.get("end_date") != expected[-1]):
        raise ValueError("每日安排和新旅行日期不一致，改期未保存。")
