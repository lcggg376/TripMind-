import io
from PIL import Image

from app.core.database import get_conn
from app.core.memory import save_itinerary
from app.planning.day_export import _lines
from tests.test_history_pagination import client, _headers_and_history


def test_export_downloads_complete_day_and_requires_owner(client):
    headers = _headers_and_history(count=0)
    plan = {
        "destination": "长沙", "hotel": "民宿", "management": {
            "reservations": [{"day": 1, "title": "博物馆预约", "detail": "10:30"}],
            "expenses": [{"day": 1, "title": "门票", "amount": 30}],
            "packing": [{"title": "充电器", "packed": False}]},
        "days": [{"day": 1, "timeline": [
            {"type": "attraction", "name": "景点", "start_time": "10:00"},
            {"type": "note", "content": "带好雨伞"},
            {"type": "attraction", "name": "终点"}],
            "transport_legs": [
                {"from_name": "民宿", "to_name": "景点", "status": "verified", "duration_minutes": 20},
                {"from_name": "景点", "to_name": "终点", "status": "verified", "duration_minutes": 10,
                 "segments": [{"mode": "metro", "line": "2号线", "stations": ["甲站", "乙站"]}]}]}]}
    # Render directly to test complete information before any provider refresh.
    text = "\n".join(value for _, value in _lines(plan, plan["days"][0], 1))
    for expected in ("民宿 → 景点", "带好雨伞", "甲站 → 乙站", "博物馆预约", "门票", "充电器"):
        assert expected in text
    with get_conn() as conn:
        owner = conn.execute("select id from users").fetchone()[0]
        plan_id = save_itinerary(owner, plan, "长沙", conn)
    path = f"/api/history/{plan_id}/export"
    assert client.get(path, params={"day": 1, "format": "pdf"}).status_code == 401
    png = client.get(path, params={"day": 1, "format": "png"}, headers=headers)
    assert png.status_code == 200 and png.headers["content-type"] == "image/png"
    assert Image.open(io.BytesIO(png.content)).width == 1200
    pdf = client.get(path, params={"day": 1, "format": "pdf"}, headers=headers)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    other = _headers_and_history(count=0)
    assert client.get(path, headers=other).status_code == 403
    assert client.get(path).status_code == 401
    trip = client.get(path, headers=headers)
    assert trip.status_code == 200 and trip.content.startswith(b"%PDF")
    assert 'itinerary-trip.pdf' in trip.headers["content-disposition"]
    assert client.get(path, params={"day": 2}, headers=headers).status_code == 404


def test_journal_uses_selected_days_escapes_notes_and_keeps_missing_data_explicit():
    from app.planning.journal import journal_html

    plan = {"destination": "苏州", "start_date": "2026-12-03", "hotel": "河畔民宿",
            "hotel_location": {"lng": 120.6, "lat": 31.3},
            "management": {"reservations": [{"day": 1, "title": "第一天的预约"},
                                            {"day": 2, "title": "第二天的预约"}]}}
    days = [(1, {"theme": "山塘散步"}), (2, {"theme": "园林日",
             "timeline": [{"type": "attraction", "name": "园林", "location": [120.62, 31.32]},
                          {"type": "note", "content": "<img src=x>"}],
             "transport_legs": [{"from_name": "河畔民宿", "to_name": "园林"}]})]
    single = journal_html(plan, days[1:], False)
    for value in ("地点", "交通", "住宿", "餐饮", "天气", "预订", "费用", "行李清单",
                  "暂无当日预报", "暂无轨迹", "第二天的预约", "2026-12-04", "&lt;img src=x&gt;"):
        assert value in single
    assert all(value not in single for value in ("全程总览", "山塘散步", "第一天的预约", "<img src=x>", "<polyline"))
    trip = journal_html(plan, days, True)
    assert "全程总览" in trip and "山塘散步" in trip and "第二天的预约" in trip
    assert 'class="cover illustrated"' not in trip


def test_route_overview_precedes_stops_and_transit_details_are_complete():
    from app.planning.day_export import _lines
    day = {"timeline": [
        {"type": "attraction", "name": "甲", "start_time": "10:40", "end_time": "11:30"},
        {"type": "dinner", "name": "餐厅"}],
        "transport_legs": [{
            "from_name": "甲", "to_name": "餐厅", "status": "verified", "duration_minutes": 63,
            "station_count": 5, "transfers": 1, "departure_time": "11:30",
            "segments": [
                {"mode": "walking", "duration_minutes": 4, "distance_m": 150},
                {"mode": "metro", "line": "1号线", "direction": "北", "from_name": "甲站",
                 "to_name": "换乘站", "station_count": 4, "stations": ["甲站", "中间站", "换乘站"]},
                {"mode": "metro", "line": "6号线", "from_name": "换乘站", "to_name": "乙站",
                 "station_count": 1, "entrance": "1号口", "exit": "5号口", "stations_complete": False},
            ]}]}
    lines = _lines({"destination": "长沙"}, day, 1)
    text = "\n".join(value for _, value in lines)
    assert text.index("当天路线总览") < text.index("甲  →  餐厅") < text.index("按时间查看行程")
    assert [style for style, _ in lines].index("map") < [style for style, _ in lines].index("stop")
    for term in ("建议停留 50 分钟", "晚餐  餐厅", "全程约 63 分钟", "共 5 站", "换乘 1 次",
                 "1. 步行", "甲站上车", "换乘站下车", "途经：甲站 → 中间站 → 换乘站",
                 "换乘 · 换乘站", "1号口进站", "5号口出站", "完整站序待核实"):
        assert term in text


def test_daily_reference_includes_all_management_categories_and_matches_date():
    from app.planning.day_export import day_information

    plan = {"start_date": "2026-12-03", "hotel": "民宿", "hotel_suggested": True,
            "hotel_location": {"address": "坡子街"}, "lodging_note": "到店联系前台",
            "weather_forecast": [{"date": "2026-12-04", "day_weather": "阴", "night_temp": 0}],
            "management": {"places": [{"day": "2", "title": "入口"}],
                           "transport": [{"day": 2, "title": "车次", "detail": "检票口待定"}],
                           "reservations": [{"day": 1, "title": "仅第一天"}, {"day": 2, "title": "博物馆"}],
                           "expenses": [{"day": 2, "title": "免票", "amount": 0}],
                           "packing": [{"title": "证件", "packed": True}, {"title": "雨具", "packed": False}]}}
    day = {"timeline": [{"type": "attraction", "name": "美食街", "meal_scene": "either",
                         "cost": "18.00", "booking_time": "12:30"}],
           "local_foods": ["米粉", "小吃"], "food_budgets": {"米粉": "10–25 元/碗"}}
    result = day_information(plan, day, 2)
    assert set(result) == {"地点", "交通", "住宿", "餐饮", "天气", "预订", "费用", "行李清单"}
    assert result["住宿"] == ["民宿", "推荐住宿 · 待预订", "坡子街", "到店联系前台"]
    assert "阴" in result["天气"][0] and "0℃" in result["天气"][1]
    assert day_information(plan, {"date": "2026-12-03"}, 1)["天气"] == ["暂无当日预报"]
    assert "仅第一天" not in result["预订"] and "博物馆" in result["预订"]
    assert result["行李清单"] == ["已收拾 · 证件", "待收拾 · 雨具"]
    assert result["费用"] == ["美食街 · 参考价 ¥18.00", "费用记录 · 免票 · ¥0"]
    assert any("价格待询" in row for row in result["餐饮"])
    text = "\n".join(value for _, value in _lines(plan, day, 2))
    for value in ("坡子街", "10–25 元/碗", "0℃", "12:30", "入口", "检票口待定", "¥0", "待收拾"):
        assert value in text
