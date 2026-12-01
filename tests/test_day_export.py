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
    assert client.get(path, params={"day": 2}, headers=headers).status_code == 404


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
