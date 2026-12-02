"""Project sourced sightseeing and food names onto a saved itinerary."""
from __future__ import annotations

import asyncio
import re
import unicodedata
from urllib.parse import urlsplit

from app.planning.guide_grounding import adopted_places


LANDMARKS = "https://www.shanghai.gov.cn/shanghai/newshanghai/shgl2025.pdf"
CUISINE = "https://english.shanghai.gov.cn/en-SpecialtyFood/20260511/594d417a429d426e8442a47336c47574.html"
SHANGHAI_SPOTS = {"外滩", "外滩风景区", "东方明珠", "东方明珠广播电视塔", "豫园", "上海豫园", "上海中心", "田子坊", "上海迪士尼乐园"}
CHANGSHA_DOWNTOWN = "https://whhlyt.hunan.gov.cn/whhlyt/news/sxxw/202310/t20231011_31662873.html"
CHANGSHA_SCENIC = "https://whhlyt.hunan.gov.cn/whhlyt/news/sxxw/202410/t20241008_33469581.html"
CITY_SPOTS = {
    "上海": dict.fromkeys(SHANGHAI_SPOTS, LANDMARKS),
    "长沙": {
        "五一广场": "https://whhlyt.hunan.gov.cn/whhlyt/news/sxxw/202402/t20240218_32862090.html",
        **dict.fromkeys(("文和友(海信广场)", "长沙文和友(海信广场店)",
                         "长沙文和友", "黄兴南路步行商业街", "黄兴路步行街"), CHANGSHA_DOWNTOWN),
        **dict.fromkeys(("岳麓山", "岳麓山景区", "岳麓山风景名胜区",
                         "橘子洲", "橘子洲景区", "橘子洲风景名胜区"), CHANGSHA_SCENIC),
        "岳麓书院": "https://news.hnu.edu.cn/info/1003/27321.htm",
        "扬帆夜市": "https://amr.hunan.gov.cn/amr/ztx/spaqx/sawgzdtx/202211/t20221109_29121227.html",
    },
}
# Typical ingredients, used to exclude dishes. Actual restaurant recipes vary.
SHANGHAI_FOODS = {
    "南翔小笼馒头": {"猪肉", "小麦"},
    "腌笃鲜": {"猪肉", "竹笋"},
    "水晶虾仁": {"虾", "蛋"},
    "葱油拌面": {"葱", "小麦"},
    "崇明糕": {"米", "糖", "坚果", "籽"},
}
CITY_FOODS = {
    "上海": (CUISINE, SHANGHAI_FOODS),
    "北京": ("https://www.beijing.gov.cn/renwen/sy/whkb/201804/t20180404_1863382.html",
           {"豌豆黄": {"豆", "糖"}, "驴打滚": {"豆", "米", "糖"}, "焦圈": {"小麦"}}),
    "杭州": ("https://wgly.hangzhou.gov.cn/attach/538/2307051510367229.pdf",
           {"西湖醋鱼": {"鱼", "糖"}, "龙井虾仁": {"虾", "蛋"}}),
    "南京": ("https://tb.nanjing.gov.cn/njjj/njms/202105/t20210517_2938736.html",
           {"盐水鸭": {"鸭肉"}, "鸭血粉丝汤": {"鸭肉", "内脏", "豆", "辣", "葱"}}),
    "长沙": ("https://whhlyt.hunan.gov.cn/whhlyt/news/sxxw/202309/t20230911_29481768.html",
           {"臭豆腐": {"豆", "辣", "蒜"}, "糖油粑粑": {"米", "糖"},
            "长沙米粉": {"米", "猪肉", "牛肉", "辣", "葱"}, "葱油饼": {"小麦", "葱"},
            "辣椒炒肉": {"猪肉", "辣", "豆", "蒜"}, "剁椒鱼头": {"鱼", "辣", "葱", "蒜"}}),
}
EXCLUSIONS = {
    "素食": {"猪肉", "虾", "鱼", "鸭肉"}, "吃素": {"猪肉", "虾", "鱼", "鸭肉"},
    "纯素": {"猪肉", "虾", "鱼", "鸭肉", "蛋"}, "清真": {"猪肉", "鸭肉"},
    "海鲜": {"虾", "鱼"}, "虾": {"虾"}, "鱼": {"鱼"}, "猪肉": {"猪肉"}, "辣": {"辣"},
    "麸质": {"小麦"}, "面食": {"小麦"}, "蛋": {"蛋"}, "坚果": {"坚果"}, "牛肉": {"牛肉"},
    "羊肉": {"羊肉"}, "肉类": {"猪肉", "虾", "鱼", "鸭肉"}, "肉": {"猪肉", "虾", "鱼", "鸭肉"},
    "乳制品": {"奶"}, "牛奶": {"奶"}, "豆": {"豆"}, "鸭": {"鸭肉"}, "内脏": {"内脏"},
    "花生": {"坚果"}, "糖": {"糖"}, "葱": {"葱"}, "蒜": {"蒜"}, "小麦": {"小麦"},
}
# Suggested spending allowances for one serving, independent of any restaurant's menu.
DISH_BUDGETS = {
    "臭豆腐": "8–15 元/份", "糖油粑粑": "5–12 元/份", "长沙米粉": "10–25 元/碗",
    "葱油饼": "3–10 元/个", "辣椒炒肉": "35–65 元/盘", "剁椒鱼头": "70–150 元/份",
    "南翔小笼馒头": "15–35 元/笼", "腌笃鲜": "45–90 元/份", "水晶虾仁": "60–120 元/盘",
    "葱油拌面": "10–25 元/碗", "崇明糕": "5–15 元/块", "豌豆黄": "5–15 元/份",
    "驴打滚": "5–15 元/份", "焦圈": "3–8 元/个", "西湖醋鱼": "80–180 元/份",
    "龙井虾仁": "70–150 元/盘", "盐水鸭": "25–60 元/份", "鸭血粉丝汤": "15–30 元/碗",
}
NEGATIVE = re.compile(r"不吃|不食|忌|避开|避免|不能吃|不能食用|不要|过敏|敏感|禁食|不耐受|无麸质|无猪肉|少糖|无糖")


def _restrictions(plan, state):
    preference = (plan.get("preferences") or {}).get("food")
    clauses = [(str(state.get("food_preference") or preference or ""), False)]
    for item in state.get("effective_constraints") or plan.get("effective_constraints") or []:
        if item.get("category") in {"dietary_requirement", "food_preference"}:
            clauses.append((str(item.get("value_text") or ""),
                            item.get("category") == "dietary_requirement" or
                            item.get("polarity") in {"avoid", "exclude", "negative"}))
    excluded = set()
    unknown = False
    for text, avoid in clauses:
        for clause in re.split(r"[，,；;。]", text):
            strict = avoid or NEGATIVE.search(clause)
            keys = [key for key in EXCLUSIONS if key in clause and
                    (strict or key in {"素食", "纯素", "吃素", "清真"})]
            if "肉" in keys and any(key.endswith("肉") and key != "肉" for key in keys):
                keys.remove("肉")
            for key in keys:
                excluded.update(EXCLUSIONS[key])
            # A typical recipe cannot establish allergy or medical suitability.
            if any(word in clause for word in ("过敏", "不耐受", "敏感")) or (strict and not keys):
                unknown = True
    return excluded, unknown, any(NEGATIVE.search(t) or a for t, a in clauses)


def _place_name(name):
    return unicodedata.normalize("NFKC", name).strip()


def official_source_url(url):
    try:
        link = urlsplit(url)
        host = link.hostname or ""
        return link.scheme in ("http", "https") and not link.username and not link.password and (
            host == "gov.cn" or host.endswith(".gov.cn")
        )
    except (TypeError, ValueError):
        return False


def _official_highlights(records, city):
    for record in records or []:
        if not isinstance(record, dict) or record.get("kind") not in ("spot", "food"):
            continue
        if not city or str(record.get("city") or "").strip().removesuffix("市") != city:
            continue
        name, excerpt, url = (record.get(key) for key in ("name", "excerpt", "url"))
        if not all(isinstance(value, str) and value.strip() for value in (name, excerpt, url)):
            continue
        if official_source_url(url) and _place_name(name) in _place_name(excerpt):
            yield record["kind"], name.strip(), url


def project_highlights(plan: dict, state: dict) -> None:
    city = str(plan.get("destination") or "").strip().removesuffix("市")
    spot_refs = CITY_SPOTS.get(city, {}).copy()
    food_url, recipes = CITY_FOODS.get(city, ("", {}))
    food_refs = {name: food_url for name in recipes}
    for kind, name, url in _official_highlights(plan.get("local_highlight_evidence"), city):
        if kind == "spot":
            spot_refs.setdefault(_place_name(name), url)
        else:
            food_refs.setdefault(name, url)
    excluded, unknown, dietary = _restrictions(plan, state)
    matches = {}
    guide_spots = {}
    guide_matches = plan.get("guide_matches", state.get("guide_matches")) or []
    for row in guide_matches:
        if row.get("status") == "verified":
            matches[(row["source_id"], row["clue"])] = row["name"]
    for source in plan.get("guide_sources", state.get("guide_sources")) or []:
        if source.get("kind") not in {"body", "snippet", "user_text"}:
            continue
        ref = source.get("url") or source.get("id")
        if not ref:
            continue
        excerpt = source.get("excerpt") or ""
        for clue in source.get("highlights") or []:
            name = matches.get((source.get("id"), clue)) if isinstance(clue, str) else None
            if name and clue in excerpt:
                guide_spots[source["id"], name] = ref
        for name in source.get("foods") or []:
            if isinstance(name, str) and name and name in excerpt:
                food_refs.setdefault(name, ref)
    foods = [name for name in food_refs if not unknown and (
        not (dietary or excluded) or
        (name in recipes and not excluded.intersection(recipes[name]))
    )]
    days = plan.get("days") or []
    for day_number, day in enumerate(days, 1):
        day_spots = {}
        for item in day.get("timeline") or []:
            name = item.get("name")
            if item.get("type") == "attraction" and name:
                ref = spot_refs.get(_place_name(name))
                if ref:
                    day_spots[name] = ref
        # Older saved days can have a timeline without an explicit day number.
        current_day = {"day": day.get("day", day_number), "timeline": day.get("timeline") or []}
        for adoption in adopted_places(guide_matches, [current_day]):
            for source_id in adoption["source_ids"]:
                ref = guide_spots.get((source_id, adoption["name"]))
                if ref:
                    day_spots.setdefault(adoption["name"], ref)
        visits = [item["name"] for item in day.get("timeline") or []
                  if item.get("type") == "attraction" and item.get("name") in day_spots]
        day["checkin_spots"] = list(dict.fromkeys(visits))
        day["local_foods"] = foods.copy()
        day["food_budgets"] = {name: DISH_BUDGETS[name] for name in foods if name in DISH_BUDGETS}
        day["highlight_sources"] = {name: day_spots[name] for name in visits}
        day["highlight_sources"].update({name: food_refs[name] for name in foods})


async def find_food_shops(*, dish: str, city: str, area: str = "", meal_time: str = "") -> dict:
    from app.planning.helpers import amap_key, restaurant_to_dict
    from app.providers.amap.poi import search_city_pois

    result = {"dish": dish, "city": city, "area": area, "meal_time": meal_time, "shops": []}
    if not dish.strip() or not city.strip():
        return {**result, "status": "missing_context"}
    try:
        rows = await asyncio.to_thread(search_city_pois, city, amap_key(),
                                       keywords=f"{area} {dish}".strip(), types="餐饮服务", offset=6)
    except (OSError, RuntimeError, TimeoutError):
        return {**result, "status": "unavailable"}
    for row in rows:
        shop = restaurant_to_dict(row)
        if shop and shop.get("name"):
            # POI keyword hits can also match reviews or nearby places.
            result["shops"].append({**shop, "dish_availability": "unknown",
                                    "opening_at_meal_time": "unknown"})
    return {**result, "status": "ok" if result["shops"] else "no_results"}
