"""Ground Agent-selected guide operations in this user's current message."""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from app.core.database import get_conn
from app.planning import guide_sources as guides

URL = re.compile(r"https?://[^\s<>\"'，。！？、；（）【】]+", re.I)
QUOTE = re.compile(r"(?:以下|下面|这[段篇]|贴的|粘贴|摘录|转贴|转发)[^。！？\n]{0,8}(?:攻略|笔记|正文|原文)|(?:笔记原文|攻略原文|作者写道|攻略写道|笔记里说|摘录)[：:\s“]")
SEARCH = re.compile(r"搜索|搜[一搜下索遍点找看些查]|搜|查查|查找|找找|找[几一下些篇]|检索|search|look up", re.I)
NEGATION = re.compile(r"(?:不(?:用|要|必|需要)?|别|无需|禁止|先别|免)[^。！？；，,\n]{0,10}$")
STRICT = re.compile(r"(?:就|只|必须|务必|严格)(?:照着?|按照?|依据|参考|用|根据).{0,8}(?:这|那|该|链接|笔记|攻略|原文)")
SUMMARY = re.compile(r"(?:只|先)(?:想|要|帮我)?(?:看看?|了解|搜搜?|搜索|查查)|先.{0,6}(?:攻略|笔记).{0,5}(?:看看|了解)|(?:暂时|先|还)?不(?:用|要|需要|急着)(?:生成|做|开始)?(?:规划|行程)")
PLAN = re.compile(r"(?:并|然后|再|顺便|同时|和|顺带|后|接着).{0,7}(?:生成|安排|规划|排行程|做行程)")


def authorized_search(text: str) -> bool:
    return any(not NEGATION.search(text[:m.start()]) for m in SEARCH.finditer(text))


def summary_only(text: str) -> bool:
    return bool(SUMMARY.search(text) and not PLAN.search(text))


def note_urls(text):
    result = []
    for match in URL.finditer(text):
        value = match[0].rstrip(").,;]」”")
        try:
            is_note_host = urlsplit(value).hostname in guides.NOTE_HOSTS
        except ValueError:
            is_note_host = False
        if is_note_host and value not in result:
            result.append(value)
    return result


def contains_quotation(text):
    return bool(QUOTE.search(text))


def _past(db_path, run, *, prior=False):
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT g.result_json FROM guide_turns g JOIN messages m ON m.id=g.message_id "
            "WHERE g.user_id=? AND g.conversation_id=? AND " + (
                "m.sequence < (SELECT sequence FROM messages WHERE id=?) ORDER BY m.sequence DESC LIMIT 1"
                if prior else "g.message_id=?"
            ), (run["user_id"], run["conversation_id"], run["request_snapshot"]["message_id"]),
        ).fetchone()
    return json.loads(row[0]) if row else {}


def remember_turn(db_path, run, result, quoted):
    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO guide_turns(message_id,user_id,conversation_id,result_json,contains_quotation) "
            "SELECT id,user_id,conversation_id,?,? FROM messages WHERE id=? AND user_id=? AND conversation_id=? "
            "ON CONFLICT(message_id) DO UPDATE SET result_json=excluded.result_json, "
            "contains_quotation=MAX(guide_turns.contains_quotation,excluded.contains_quotation)",
            (json.dumps(result, ensure_ascii=False), int(quoted), run["request_snapshot"]["message_id"],
             run["user_id"], run["conversation_id"]),
        )


async def collect(service, run, *, purpose, query="", quotation="", reuse_previous=False):
    async with service.guide_turn_lock(run["request_snapshot"]["message_id"]):
        return await _collect(service, run, purpose, query.strip(), quotation, reuse_previous)


async def _collect(service, run, purpose, query, quotation, reuse_previous):
    msg = run["request_snapshot"]["text"]
    if quotation and (quotation not in msg or len(quotation.strip()) < 2):
        return {"status": "invalid_quotation", "message": "请逐字引用用户粘贴的攻略段落。"}
    cached = _past(service.db_path, run)
    user_words = cached.get("user_words_outside_quotation", msg)
    if quotation:
        user_words = user_words.replace(quotation, "")
    brief = service.chat.briefs.active_for_conversation(run["user_id"], run["conversation_id"])
    data = (brief or {}).get("data") or {}
    prior_pending = data.get("guide_search_pending", False)
    search_requested = authorized_search(user_words)
    if query and not (search_requested or (prior_pending and not SEARCH.search(user_words))):
        return {"status": "search_not_requested", "message": "本轮仅可使用提供的资料。"}
    frozen = []
    if reuse_previous:
        frozen = _past(service.db_path, run, prior=True).get("sources", [])
    sources = cached.get("sources", [])
    notices = list(cached.get("notices", []))
    operations = cached.get("operations") or {}
    reads = dict(operations.get("reads", {}))
    searches = dict(operations.get("searches", {}))
    search_evidence = operations.get("search_evidence", False)
    if "operations" not in cached and cached.get("search_status") == "ok":
        search_evidence = any(s["kind"] == "snippet" and s.get("excerpt") for s in sources)
    has_quotation = any(s["kind"] == "user_text" for s in sources)
    if quotation:
        # Mark before awaiting the model so auto extraction and archive share a durable fence.
        remember_turn(service.db_path, run, cached, True)
        supplied = guides.source("user_text", "用户提供的文字", quotation)
        if not any(s["id"] == supplied["id"] for s in sources):
            sources = guides.merge_sources(sources, await guides.extract_clues([supplied]))
        has_quotation = True
    urls = note_urls(user_words)
    if not urls and (purpose == "required" or STRICT.search(user_words)) and URL.search(user_words):
        urls = [URL.search(user_words)[0]]
    if not (urls or query or quotation or frozen or sources or search_requested):
        return {"status": "no_material", "message": "本轮没有可读取的笔记链接或文字。"}
    for url in urls[:3]:
        if url in reads:
            continue
        if cached.get("complete") and "operations" not in cached:
            # The earlier receipt format read every supplied URL before writing.
            reads[url] = "unreadable" if any(url in n for n in notices) else "body"
            continue
        read = await guides.read_note(url)
        sources = guides.merge_sources(sources, await guides.extract_clues(read["sources"]))
        if not any(s["kind"] == "body" for s in read["sources"]):
            reads[url] = "unreadable"
            notices.append(f"未能读取指定笔记正文（{url}）。可以粘贴正文或关键段落。")
        else:
            reads[url] = "body"
    if len(urls) > 3:
        notices.append("本轮已处理前三个笔记链接，其余链接可以分次提供。")
    search_status = cached.get("search_status")
    normalized_query = " ".join(query.casefold().split())
    legacy_search = bool(search_status and "operations" not in cached)
    if query and normalized_query not in searches and not legacy_search:
        search = await guides.search_notes(query)
        search_status = search["status"]
        searches[normalized_query] = search_status
        search_evidence = search_evidence or any(s["kind"] != "title" and s["excerpt"]
                                                 for s in search["sources"])
        sources = guides.merge_sources(sources, search["sources"])
        if search_status == "no_results":
            notices.append("这次没有搜到相关的单篇小红书笔记，可以粘贴有用的段落。")
        elif search_status != "ok":
            notices.append("攻略搜索渠道暂不可用，可以粘贴正文或按已有需求规划。")
    elif query and legacy_search:
        searches[normalized_query] = search_status
    sources = guides.merge_sources(frozen, sources)
    only_summary = (purpose == "summary" and not PLAN.search(user_words)) or summary_only(user_words)
    pending_search = bool((search_requested or prior_pending) and not search_status)
    must_wait = bool(
        ("unreadable" in reads.values() and (purpose == "required" or STRICT.search(user_words)) and not has_quotation
         and not search_evidence)
        or (data.get("guide_waiting") and not has_quotation and not any(s["excerpt"] for s in sources))
    )
    result = {
        "complete": not pending_search, "status": "awaiting_text" if must_wait else "ready", "sources": sources,
        "operations": {"reads": reads, "searches": searches, "search_evidence": search_evidence},
        "search_status": search_status, "notices": list(dict.fromkeys(notices)), "summary_only": only_summary,
        "message": "请粘贴指定笔记的关键内容，再按它安排。" if must_wait else "按资料范围引用来源。",
    }
    if pending_search:
        result.update(status="search_pending", message="用户还要求补搜，请用查询词再次调用 collect_travel_guides。")
    elif not must_wait and not only_summary and "unreadable" in reads.values():
        result["message"] = (
            "这轮资料处理已结束。用户要求生成行程时，现在读取现有需求单，齐全即提交一次正式规划。"
            "原链接未读到正文，可在回复里告知用户以后还能补贴。"
            + ("使用本轮补搜的资料并保留来源标签。" if search_evidence else "本次按已确认的旅行需求规划。")
        )
    if quotation or "user_words_outside_quotation" in cached:
        result["user_words_outside_quotation"] = user_words.strip()
    if result == cached:
        return cached
    if not only_summary:
        # Merging the source list in the brief repository transaction avoids a
        # concurrent user preference update restoring an old copy of evidence.
        service.chat.briefs.upsert_active(run["user_id"], run["conversation_id"], {
            "guide_sources": sources, "guide_notices": result["notices"], "guide_waiting": must_wait and not pending_search,
            "guide_search_requested": bool(search_requested or query or data.get("guide_search_requested")),
            "guide_search_pending": pending_search,
        })
    remember_turn(service.db_path, run, result, bool(quotation))
    return result


def submit_block(db_path, run, brief):
    data = (brief or {}).get("data") or {}
    msg = (run.get("request_snapshot") or {}).get("text") or ""
    if data.get("guide_search_pending"):
        return "用户要求的补搜尚未完成，请用查询词调用 collect_travel_guides 后再提交。"
    if data.get("guide_waiting"):
        return "请先粘贴指定笔记的关键段落，再按这篇安排。"
    if not run.get("request_snapshot", {}).get("message_id"):
        return ""
    turn = _past(db_path, run)
    if turn.get("summary_only") or (not turn and summary_only(msg) and ("攻略" in msg or "笔记" in msg)):
        return "这次只查看攻略，先返回有出处的摘要。"
    if not turn and (note_urls(msg) or (authorized_search(msg) and ("攻略" in msg or "小红书" in msg))):
        return "请先调用 collect_travel_guides 处理本轮资料，再提交。"
    return ""
