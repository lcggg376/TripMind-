import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from app.planning import highlight_lookup as lookup
from app.planning.local_highlights import project_highlights


def test_requested_lists_use_only_city_scoped_official_evidence(monkeypatch):
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "fixture")
    state = {}
    url = "https://wlt.example.gov.cn/guide"
    async def search(query, key, count):
        return [
            {"title": "样例市文旅", "description": "样例市的热门地标是古城广场，当地特色小吃有米糕。", "url": url},
            {"title": "样例市", "description": "当地美食", "url": "https://unrelated.example/guide"},
            {"title": "别的城市", "description": "其他景区", "url": "https://example.gov.cn/wrong"},
        ]
    async def extract(sources, *, destination):
        assert destination == "样例" and [s["url"] for s in sources] == [url]
        sources[0].update(highlights=["古城广场", "无关地点"], foods=["米糕", "未提及的菜"])
        return sources
    provider = AsyncMock(side_effect=search)
    monkeypatch.setattr(lookup, "search_web_rows", provider)
    monkeypatch.setattr(lookup, "extract_clues", extract)
    timeline = [{"name": "古城广场", "type": "attraction", "start_time": "10:00"}]
    plan = {"destination": "样例市", "days": [{"day": 1, "timeline": deepcopy(timeline)}]}
    asyncio.run(lookup.complete_requested_highlights(plan, state))
    assert provider.await_count == 2
    assert all(c.args[0].startswith("site:gov.cn 样例 ") for c in provider.await_args_list)
    assert plan["days"][0]["checkin_spots"] == ["古城广场"]
    assert plan["days"][0]["local_foods"] == ["米糕"]
    assert plan["days"][0]["highlight_sources"] == {"古城广场": url, "米糕": url}
    asyncio.run(lookup.complete_requested_highlights(plan, state))
    assert provider.await_count == 2
    assert plan["days"][0]["timeline"] == timeline
    project_highlights(plan, {"food_preference": "不吃坚果"})
    assert not plan["days"][0]["local_foods"]


@pytest.mark.parametrize("kwargs, topic", [({"want_foods": False}, "景点"), ({"want_spots": False}, "小吃")])
def test_only_requested_topic_is_queried(monkeypatch, kwargs, topic):
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "fixture")
    provider = AsyncMock(return_value=[])
    monkeypatch.setattr(lookup, "search_web_rows", provider)
    plan = {"destination": "样例", "days": [{"timeline": [{"name": "古城", "type": "attraction"}]}]}
    asyncio.run(lookup.complete_requested_highlights(plan, {}, **kwargs))
    provider.assert_awaited_once()
    assert topic in provider.await_args.args[0]
    assert plan["days"][0]["checkin_spots"] == plan["days"][0]["local_foods"] == []
