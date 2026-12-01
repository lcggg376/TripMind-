from app.core.database import get_conn
from app.core.memory import save_itinerary
from tests.test_history_pagination import client, _headers_and_history


def test_management_is_owned_persistent_and_independent_of_timeline(client):
    headers = _headers_and_history(count=0)
    with get_conn() as conn:
        owner = conn.execute("SELECT id FROM users").fetchone()[0]
        timeline = [{"name": "岳麓书院", "type": "attraction", "start_time": "09:40", "end_time": "10:26"}]
        plan_id = save_itinerary(owner, {"destination": "长沙", "days": [{"day": 1, "timeline": timeline}]}, "长沙", conn)
    path = f"/api/plan/{plan_id}/management"
    booking = {"id": "booking", "title": "岳麓书院预约", "day": 1, "detail": "提前取票"}
    packing = {"id": "bag", "title": "雨伞", "packed": True}
    assert client.put(path + "/reservations", headers=headers, json={"items": [booking]}).status_code == 200
    assert client.put(path + "/packing", headers=headers, json={"items": [packing]}).status_code == 200
    response = client.get(f"/api/history/{plan_id}", headers=headers)
    plan = response.json()["plan"]
    assert all(plan["days"][0]["timeline"][0][key] == value for key, value in timeline[0].items())
    assert plan["management"]["reservations"][0]["detail"] == "提前取票"
    assert plan["management"]["packing"][0]["packed"] is True
    other = _headers_and_history(count=0)
    assert client.put(path + "/packing", headers=other, json={"items": []}).status_code == 403
    assert client.get(f"/api/history/{plan_id}", headers=headers).json()["plan"]["management"]["packing"][0]["title"] == "雨伞"
