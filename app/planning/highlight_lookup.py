"""Fill explicitly requested lists from public tourism sources when local evidence is missing."""
import asyncio
import html
import os
import re
import unicodedata

import httpx

from app.core.env import load_local_env
from app.planning.guide_sources import extract_clues, source
from app.planning.local_highlights import official_source_url, project_highlights
from app.providers.brave import search_web_rows


async def _official_excerpts(city, topic, key):
    try:
        rows = await search_web_rows(f"site:gov.cn {city} {topic}", key, count=5)
    except (httpx.HTTPError, ValueError, AttributeError, TimeoutError):
        return []
    excerpts = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        url = str(row.get("url") or "")
        summary = html.unescape(re.sub(r"<[^>]*>", "", str(row.get("description") or ""))).strip()
        title = html.unescape(re.sub(r"<[^>]*>", "", str(row.get("title") or ""))).strip()
        if summary and city in title + summary and official_source_url(url):
            excerpts.append(source("snippet", title, (title + "。" + summary)[:800], url, url))
    return excerpts


async def complete_requested_highlights(plan, state, *, want_spots=True, want_foods=True):
    project_highlights(plan, state)
    days = plan.get("days") or []
    city = str(plan.get("destination") or "").strip().removesuffix("市")
    missing_spots = {
        unicodedata.normalize("NFKC", row["name"]).strip()
        for day in days if want_spots and not day["checkin_spots"]
        for row in day.get("timeline") or [] if row.get("type") == "attraction" and row.get("name")
    }
    missing_foods = want_foods and any(not day["local_foods"] for day in days)
    if not city or not (missing_spots or missing_foods):
        return
    load_local_env()
    key = os.getenv("BRAVE_SEARCH_API_KEY", "").strip()
    if not key:
        return
    topics = []
    if missing_spots:
        topics.append("文旅 热门打卡景点")
    if missing_foods:
        topics.append("地方特色菜 传统小吃 名录")
    batches = await asyncio.gather(*(_official_excerpts(city, topic, key) for topic in topics))
    excerpts = {row["url"]: row for batch in batches for row in batch}
    if not excerpts:
        return
    records = list(plan.get("local_highlight_evidence") or [])
    seen = {(r.get("city"), r.get("kind"), r.get("name")) for r in records if isinstance(r, dict)}
    for row in await extract_clues(list(excerpts.values()), destination=city):
        for kind, names in (("spot", row["highlights"]), ("food", row["foods"] if missing_foods else [])):
            for name in names:
                if kind == "spot" and unicodedata.normalize("NFKC", name).strip() not in missing_spots:
                    continue
                identity = (city, kind, name)
                if identity in seen or name not in row["excerpt"]:
                    continue
                records.append({"city": city, "kind": kind, "name": name, "url": row["url"], "excerpt": row["excerpt"]})
                seen.add(identity)
    if records:
        plan["local_highlight_evidence"] = records
        project_highlights(plan, state)
