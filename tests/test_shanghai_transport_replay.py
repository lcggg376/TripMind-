import asyncio
import json
from pathlib import Path

import pytest

from app.planning import transport


CASES = json.loads((Path(__file__).parent / "fixtures" / "上海高德真实路线.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES, ids=[c["case"] for c in CASES])
def test_recorded_shanghai_leg(case, monkeypatch):
    async def replay(path, params, _budget):
        assert path == case["request_path"]
        assert {k: v for k, v in params.items() if k != "key"} == case["request"]
        return case["response"]

    monkeypatch.setattr(transport, "amap_key", lambda: "offline")
    monkeypatch.setattr(transport, "_request", replay)
    result = asyncio.run(transport.query_transport_leg(case["leg"]))
    assert {k: result.get(k) for k in case["expected"]} == case["expected"]

    if case["case"] == "none":
        assert case["response"]["count"] == "0"
        assert case["response"]["route"]["transits"] == []
        return
    assert result["geometry"]
    walks = [s for s in result["segments"] if s["mode"] == "walking"]
    rides = [s for s in result["segments"] if s["mode"] == "metro"]
    for ride in rides:
        assert ride["stations_complete"]
        assert len(ride["stations"]) - 1 == ride["station_count"]
    if case["case"] == "neighbor":
        assert rides[0]["stations"] == ["豫园", "陆家嘴"]
        assert [s["distance_m"] for s in walks] == [556, 290]
    elif case["case"] == "transfer":
        assert rides[0]["stations"] == ["陆家嘴", "浦东南路(原东昌路)", "世纪大道"]
        assert rides[1]["stations"][0] == rides[0]["stations"][-1]
        assert rides[1]["stations"][-1] == "泗泾"
        assert [s["station_count"] for s in rides] == [2, 17]
    elif case["case"] == "garden":
        assert [s["distance_m"] for s in walks] == [1612, 244, 250, 261]
        assert [s["station_count"] for s in rides] == [1, 8, 2]
    elif case["case"] == "walk":
        assert len(walks) == 1 and walks[0]["distance_m"] == 372
