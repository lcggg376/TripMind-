from copy import deepcopy

from app.planning.local_highlights import project_highlights


def day(number, *names):
    return {"day": number, "timeline": [{"type": "attraction", "name": name} for name in names]}


def test_changsha_saved_itinerary_gets_daily_names_and_food_with_sources():
    first = day(1, "五一广场", "文和友（海信广场）", "黄兴南路步行商业街", "五一广场地铁站")
    second = day(2, "岳麓书院", "橘子洲风景名胜区", "扬帆夜市")
    plan = {"destination": "长沙市", "days": [first, second], "preferences": {"food": "不吃辣"}}
    original = [deepcopy(d["timeline"]) for d in plan["days"]]
    project_highlights(plan, {})
    assert first["checkin_spots"] == ["五一广场", "文和友（海信广场）", "黄兴南路步行商业街"]
    assert second["checkin_spots"] == ["岳麓书院", "橘子洲风景名胜区", "扬帆夜市"]
    assert first["local_foods"] == second["local_foods"] == ["糖油粑粑", "葱油饼"]
    for i, d in enumerate(plan["days"]):
        assert d["timeline"] == original[i]
        assert set(d["highlight_sources"]) == set(d["checkin_spots"] + d["local_foods"])
        assert all(ref.startswith("https://") for ref in d["highlight_sources"].values())


def test_generic_official_evidence_follows_day_city_and_diet():
    first, second = day(1, "古街（东段）", "旁边公园"), day(2, "古街站")
    local_article = "https://culture.example.gov.cn/2026/travel.html"
    def evidence(kind, name, **updates):
        return {"city": "示例市", "url": local_article, "kind": kind,
                "name": name, "excerpt": "古街(东段)是热门打卡点，当地代表小吃有米糕。", **updates}
    plan = {"destination": "示例", "days": [first, second], "local_highlight_evidence": [
        evidence("spot", "古街(东段)"), evidence("food", "米糕"), evidence("spot", "古街站"),
        evidence("food", "无依据菜名"), evidence("food", "外地菜", city="其他城市", excerpt="外地菜"),
        evidence("food", "伪来源", url="https://gov.cn.invalid/a", excerpt="伪来源"),
    ]}
    project_highlights(plan, {})
    assert first["checkin_spots"] == ["古街（东段）"] and not second["checkin_spots"]
    assert first["local_foods"] == ["米糕"]
    assert first["highlight_sources"] == {"古街（东段）": local_article, "米糕": local_article}
    plan["effective_constraints"] = [{"category": "dietary_requirement", "value_text": "花生过敏"}]
    project_highlights(plan, {"effective_constraints": []})
    assert not first["local_foods"]


def test_old_guide_evidence_in_checkpoint_matches_only_current_poi():
    trip_day = day(1, "石桥")
    del trip_day["day"]
    trip_day["timeline"][0]["poi_id"] = "bridge"
    plan = {"destination": "示例", "days": [trip_day]}
    state = {
        "guide_matches": [{"status": "verified", "clue": "石桥", "name": "石桥", "source_id": "note", "poi_id": "bridge"}],
        "guide_sources": [{"id": "note", "kind": "user_text", "excerpt": "石桥很适合打卡，推荐当地的米糕。",
                           "highlights": ["石桥"], "foods": ["米糕", "未提及的食物"]}],
    }
    project_highlights(plan, state)
    assert trip_day["checkin_spots"] == ["石桥"]
    assert trip_day["local_foods"] == ["米糕"]
    trip_day["timeline"][0]["poi_id"] = "another"
    project_highlights(plan, state)
    assert not trip_day["checkin_spots"]
