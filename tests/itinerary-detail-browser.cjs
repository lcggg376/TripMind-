// Run with Playwright installed. TRIPMIND_TEST_ASSETS can point to cached React 18,
// ReactDOM 18 and Babel Standalone UMD bundles named react.js, react-dom.js, babel.js.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const playwright = require("playwright");

const frontend = path.resolve(__dirname, "../frontend");
const noteUrl = "https://www.xiaohongshu.com/explore/abcdef123456";
const names = ["外滩", "博物馆", "城市公园", "老街", "美术馆", "广场"];
const transfer = "上海市中心换乘示例站";
const firstLeg = {
  status: "verified", mode: "metro", duration_minutes: 25, transfers: 1, station_count: 5,
  arrival_check: { message: "预计 09:42 到，距预约 3 分钟，时间较紧" },
  segments: [
    { mode: "metro", line: "2号线", from_name: "甲站", to_name: transfer, direction: "乙站", stations: ["甲站", "中间站一", "中间站二", transfer], station_count: 3 },
    { mode: "walking", duration_minutes: 4 },
    { mode: "metro", line: "8号线", from_name: transfer, to_name: "终点站", stations: [transfer, "乙站", "终点站"], station_count: 2 },
  ], geometry: [[[121, 31], [121.002, 31.004]], [[121.003, 31.005], [121.007, 31.01]]],
};

async function exercise(browser, width) {
  const context = await browser.newContext({ viewport: { width, height: 900 } });
  let page = await context.newPage();
  page.setDefaultTimeout(15000);
  await context.addInitScript(() => localStorage.setItem("auth", JSON.stringify({ token: "fixture", username: "测试" })));
  const logs = [], errors = [];
  page.on("pageerror", error => errors.push(error.message));
  let completed = 2, deleted = false;
  const management = {};
  let savedDays = null;
  const runsByRequest = new Map();
  let loseResponse = width === 390;
  let pauseThird = false, releaseThird;
  let signalThird;
  const thirdRequested = new Promise(resolve => { signalThird = resolve; });
  const plan = () => {
    const value = {
    destination: "上海", days_count: 2, management, start_date: "2026-12-06", weather_note: "部分日期超出天气预报范围",
    weather_forecast: [{date: "2026-12-06", day_weather: "小雨", day_temp: 12, night_temp: 8}],
    hotel: "江边民宿", hotel_location: {name: "江边民宿", address: "沿江路 1 号", lat: 31.12, lng: 121.42},
    guide_sources: [{ id: "s", kind: "snippet", title: "上海笔记", url: noteUrl, excerpt: "沿江散步" },
      { id: "food", kind: "user_text", title: "午餐资料", excerpt: "上海生煎" }],
    guide_adoptions: [{ name: "外滩", day: 1, source_ids: ["s"] }],
    days: [{ checkin_spots: ["外滩"], local_foods: ["生煎"], food_budgets: {"生煎": "10–20 元/份"}, highlight_sources: { "外滩": noteUrl, "生煎": "food" }, timeline: names.map((name, i) =>
      ({ name, type: "attraction", start_time: "10:00", location: { lng: 121 + i * .01, lat: 31 + i * .01 } })),
      transport_legs: names.slice(1).map((name, i) => ({ leg_id: "leg" + i, from_name: names[i], to_name: name,
        ...(i === 0 && completed ? firstLeg : i === 1 && completed >= 2
          ? { status: "verified", geometry: [[[121.01, 31.01], [121.015, 31.02]]] }
          : { status: i < completed ? "verified" : "pending" }) })),
    }, { day: 2, timeline: [{ name: "剧院", type: "attraction", start_time: "09:00" }] }],
    };
    if (savedDays) savedDays.forEach((day, index) => { value.days[index].timeline = day.timeline; });
    return value;
  };
  await context.route("**/*", async route => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    if (url.hostname !== "tripmind.test") {
      const asset = p.includes("/react-dom@") ? "react-dom.js" : p.includes("/react@") ? "react.js" : p.includes("/standalone@") ? "babel.js" : null;
      if (asset) {
        if (!process.env.TRIPMIND_TEST_ASSETS) return route.continue();
        return route.fulfill({ path: path.join(process.env.TRIPMIND_TEST_ASSETS, asset), contentType: "text/javascript" });
      }
      return route.fulfill({ body: "", contentType: "text/javascript" });
    }
    if (!p.startsWith("/api/")) {
      const filepath = path.join(frontend, p === "/" ? "index.html" : p);
      if (!fs.existsSync(filepath)) return route.fulfill({ status: 404, body: "" });
      return route.fulfill({ path: filepath });
    }
    const method = route.request().method();
    const body = ["POST", "PUT"].includes(method) ? route.request().postDataJSON() : null;
    logs.push({ p, method, body });
    const conversation = { id: "c", status: "active", title: "上海一日" };
    let data = {};
    if (p === "/api/profile") data = { username: "测试" };
    else if (p === "/api/history") data = { items: [{ id: "p2", destination: "上海", parent_id: "p1", version: 2 }, ...(!deleted ? [{ id: "p1", destination: "上海", version: 1 }] : [])] };
    else if (p === "/api/history/p1" && method === "DELETE") deleted = true;
    else if (p === "/api/history/p1" && deleted) return route.fulfill({ status: 404, json: { detail: "该版行程不可用" } });
    else if (p.includes("/management/") && method === "PUT") {
      management[p.split("/").pop()] = body.items;
      data = { plan: plan() };
    }
    else if (p.endsWith("/timeline") && method === "PUT") {
      savedDays = body.days;
      data = { plan: plan() };
    }
    else if (["/api/history/p1", "/api/history/p2", "/api/history/new"].includes(p)) data = { plan: plan(), lock_version: 1, transport_progress: { total: 5, completed, pending: 5 - completed } };
    else if (p.includes("/transport/")) {
      if (p.endsWith("/start") && body.mode === "restart") completed = 0;
      if (p.endsWith("/next")) {
        if (pauseThird && completed === 2) {
          await new Promise(resolve => { releaseThird = resolve; signalThird(); });
          return route.abort().catch(() => {});
        }
        completed++;
      }
      data = { attempt_id: "a", lock_version: 1, plan: plan(), completed, pending: 5 - completed, total: 5, done: completed === 5 };
    } else if (p.endsWith("/replan")) {
      if (!runsByRequest.has(body.request_id)) {
        const next = runsByRequest.size + 1;
        runsByRequest.set(body.request_id, { id: "r" + next, status: next === 1 ? "queued" : "succeeded", kind: "travel_plan",
          conversation_id: "c", result_itinerary_id: next === 1 ? null : "new", request_snapshot: { replan_source_id: "p1" } });
      }
      if (loseResponse) { loseResponse = false; return route.abort("failed"); }
      const run = runsByRequest.get(body.request_id);
      data = { run, run_id: run.id };
    }
    else if (p === "/api/conversations") data = [conversation];
    else if (p.endsWith("/view")) data = conversation;
    else if (p.endsWith("/messages")) data = [{ id: "m", role: "assistant", content: `仅参考搜索摘要：[来源笔记](${noteUrl})`, sequence: 1 }];
    else if (p === "/api/runs") data = [
      { id: "highlight-update", kind: "chat", status: "running", conversation_id: "c" },
      ...runsByRequest.values(),
    ];
    else if (/^\/api\/runs\/r\d+$/.test(p)) data = [...runsByRequest.values()].find(run => p.endsWith("/" + run.id));
    else if (p === "/api/runs/highlight-update/events") data = [
      { sequence: 1, kind: "custom", payload: { kind: "planning_run.progress", stage: "revision_prepare" } },
      { sequence: 2, kind: "custom", payload: { kind: "planning_run.progress", stage: "revision_highlights" } },
      { sequence: 3, kind: "custom", payload: { kind: "planning.itinerary_created", itinerary_id: "p1" } },
      { sequence: 4, kind: "custom", payload: { kind: "run.status", status: "succeeded" } },
    ];
    else if (p.endsWith("/events")) data = [];
    else if (p.endsWith("/stream")) return route.fulfill({ contentType: "text/event-stream", body: "" });
    else if (p.endsWith("/planning-brief")) data = null;
    return route.fulfill({ contentType: "application/json", body: JSON.stringify(data) });
  });
  try {
    await page.goto("http://tripmind.test/?view_plan_id=p1");
    await page.getByText("待查 3 段", { exact: false }).waitFor();
    const highlightProgress = page.locator(".planning-thought-steps").filter({ hasText: "整理每日打卡景点和当地美食" });
    await highlightProgress.waitFor({ state: "attached" });
    assert.deepEqual(await highlightProgress.locator(".done strong").allTextContents(),
      ["确认调整内容", "整理每日打卡景点和当地美食"]);
    assert.equal(logs.filter(e => e.p.includes("/transport/")).length, 0);
    assert.equal(await page.locator(".map-legend").getByText("住宿").count(), 1);
    assert.equal(await page.locator(".map-canvas svg title").filter({hasText: "住宿 · 江边民宿"}).count(), 1);
    const highlights = page.locator(".trip-local");
    assert.equal(await highlights.getByRole("link", { name: "外滩" }).getAttribute("href"), noteUrl);
    assert.ok(await highlights.evaluate(el => !!(el.compareDocumentPosition(document.querySelector(".trip-checks")) & Node.DOCUMENT_POSITION_FOLLOWING)));
    await page.getByRole("tab", { name: /Day 2/ }).click();
    assert.equal(await page.locator(".map-legend").getByText("住宿").count(), 1);
    assert.equal(await page.locator(".map-canvas svg title").filter({hasText: "住宿 · 江边民宿"}).count(), 1);
    for (const group of ["热门打卡景点", "当地美食"]) {
      await highlights.getByRole("region", { name: group }).getByText("待补充", { exact: true }).waitFor();
    }
    assert.equal(await highlights.locator("li").count(), 0);
    await page.getByRole("tab", { name: /Day 1/ }).click();
    const leg = page.locator(".trip-leg").first();
    await leg.locator("summary").click();
    assert.match(await leg.innerText(), /全程约 25 分钟.*共 5 站/);
    assert.match(await leg.innerText(), /甲站 → 中间站一 → 中间站二/);
    assert.match(await leg.innerText(), /换乘 · 上海市中心换乘示例站/);
    assert.equal(await page.locator(".trip-local li").allTextContents().then(x => x.join("、")), "外滩、生煎");
    await page.getByRole("button", { name: "展开行程管理" }).click();
    await page.getByRole("button", { name: "餐饮", exact: true }).click();
    assert.match(await page.locator(".trip-management-card").innerText(), /生煎[\s\S]*10–20 元\/份/);
    await page.getByRole("button", { name: "天气", exact: true }).click();
    assert.match(await page.locator(".trip-management-card").innerText(), /小雨 · 白天 12° \/ 夜间 8°/);
    await page.getByRole("button", { name: "住宿", exact: true }).click();
    assert.match(await page.locator(".trip-management-card").innerText(), /江边民宿[\s\S]*沿江路 1 号/);
    await page.getByRole("button", { name: "交通", exact: true }).click();
    assert.match(await page.locator(".trip-management-card").innerText(), /外滩 → 博物馆[\s\S]*25 分钟/);
    await page.getByRole("button", { name: "预订", exact: true }).click();
    await page.getByRole("button", { name: "添加", exact: true }).click();
    await page.getByLabel("名称", { exact: true }).fill("博物馆预约");
    await page.getByLabel("备注", { exact: true }).fill("提前取票");
    await page.getByRole("button", { name: "保存", exact: true }).click();
    await page.getByText("博物馆预约", { exact: true }).waitFor();
    await page.getByRole("button", { name: "行李清单", exact: true }).click();
    await page.getByRole("button", { name: "添加", exact: true }).click();
    await page.getByLabel("名称", { exact: true }).fill("雨伞");
    await page.getByRole("button", { name: "保存", exact: true }).click();
    await page.getByLabel("已准备 雨伞").click();
    await page.waitForFunction(() => document.querySelector('input[aria-label="已准备 雨伞"]')?.checked);
    await page.getByRole("button", { name: "完整行程", exact: true }).click();
    assert.match(await page.locator(".trip-management-summary").innerText(), /博物馆预约/);
    assert.match(await page.locator(".trip-management-summary").innerText(), /☑ 雨伞/);
    await page.getByRole("tab", { name: /Day 2/ }).click();
    assert.doesNotMatch(await page.locator(".trip-management-summary").innerText(), /博物馆预约/);
    assert.match(await page.locator(".trip-management-summary").innerText(), /☑ 雨伞/);
    await page.getByRole("tab", { name: /Day 1/ }).click();
    await page.getByRole("button", { name: "返回对话", exact: true }).click();
    await leg.locator("summary").click();
    assert.match(await leg.innerText(), /距预约 3 分钟，时间较紧/);
    assert.equal(await page.locator(".map-canvas polyline").count(), 3);
    await leg.getByRole("button", { name: "在地图上查看本段" }).click();
    assert.equal(await page.locator(".map-canvas polyline").count(), 2);
    await page.getByRole("button", { name: "显示全天", exact: true }).click();
    assert.equal(await page.locator(".map-canvas polyline").count(), 3);
    if (width === 390) await page.getByRole("button", { name: "路线", exact: true }).click();
    await page.locator(".trip-sources summary").click();
    assert.equal(await page.locator(".trip-sources a").getAttribute("href"), noteUrl);
    assert.match(await page.locator(".trip-sources").innerText(), /仅参考搜索摘要[\s\S]*第 1 天 · 外滩/);
    assert.match(await page.locator(".trip-sources article").filter({ hasText: "午餐资料" }).innerText(), /行程采纳：第 1 天 · 生煎/);
    assert.equal(await page.locator(".chat-message-content a").getAttribute("href"), noteUrl);
    assert.equal(await leg.evaluate(el => el.scrollWidth <= el.clientWidth + 1), true);
    pauseThird = true;
    await page.getByRole("button", { name: "重查全部交通" }).click();
    await page.waitForFunction(() => document.querySelector(".trip-checks")?.textContent.includes("待查 3 段 · 正在查询"));
    await thirdRequested;
    await page.close();
    releaseThird(); pauseThird = false;
    const atClose = logs.filter(e => e.p.includes("/transport/")).length;
    page = await context.newPage();
    page.on("pageerror", error => errors.push(error.message));
    await page.goto("http://tripmind.test/?view_plan_id=p1");
    await page.getByText("待查 3 段", { exact: false }).waitFor();
    assert.equal(logs.filter(e => e.p.includes("/transport/")).length, atClose);
    const beforeContinue = logs.filter(e => e.p.endsWith("/next")).length;
    await page.getByRole("button", { name: "继续补查" }).click();
    await page.getByText("已完成 5 / 5", { exact: false }).waitFor();
    assert.equal(logs.filter(e => e.p.endsWith("/next")).length - beforeContinue, 3);
    await page.getByRole("button", { name: "重查全部交通" }).click();
    await page.waitForFunction(() => document.querySelector(".trip-checks")?.textContent.includes("已完成 5 / 5") && !document.querySelector(".trip-checks button:nth-child(2)")?.disabled);
    assert.equal(logs.filter(e => e.p.endsWith("/next")).length - beforeContinue, 8);
    await page.getByRole("button", { name: "编辑行程" }).click();
    await page.getByRole("button", { name: "备注", exact: true }).click();
    await page.getByLabel("备注内容").fill("记得提前取票");
    await page.getByLabel("备注内容").blur();
    await page.getByRole("button", { name: "完成编辑" }).click();
    await page.getByText("记得提前取票").waitFor();
    await page.close();
    page = await context.newPage();
    page.on("pageerror", error => errors.push(error.message));
    await page.goto("http://tripmind.test/?view_plan_id=p1");
    await page.getByText("记得提前取票").waitFor();
    if (width === 390) {
      await page.getByText("重新规划时补搜攻略").click();
      await page.getByLabel("小红书搜索词").fill("上海小吃");
    }
    const submitReplan = () => page.getByRole("button", { name: "重新规划行程" }).click();
    await submitReplan();
    if (width === 390) {
      await page.locator(".trip-checks [role=alert]").waitFor();
      await page.close();
      page = await context.newPage();
      await page.goto("http://tripmind.test/?view_plan_id=p1");
      await submitReplan();
    }
    const checkLocked = async () => {
      const button = page.locator(".trip-checks button", { hasText: "正在重新规划" });
      await button.waitFor({ state: "attached" });
      assert.equal(await button.isDisabled(), true);
      await button.evaluate(node => node.click());
    };
    await checkLocked(); // The queued response has already arrived before the second click.
    const firstPosts = logs.filter(e => e.p.endsWith("/replan"));
    assert.equal(firstPosts.length, width === 390 ? 2 : 1);
    assert.equal(new Set(firstPosts.map(e => e.body.request_id)).size, 1);
    assert.equal(logs.find(e => e.p.endsWith("/replan")).body.search_query, width === 390 ? "上海小吃" : "");
    await page.close();
    page = await context.newPage();
    page.on("pageerror", error => errors.push(error.message));
    await page.goto("http://tripmind.test/?view_plan_id=p1");
    await checkLocked();
    assert.equal(logs.filter(e => e.p.endsWith("/replan")).length, firstPosts.length);
    runsByRequest.values().next().value.status = width === 390 ? "cancelled" : "failed";
    await submitReplan(); // Automatically waits until the authoritative run is terminal.
    await page.getByRole("button", { name: "打开重新规划的行程" }).waitFor();
    assert.equal(runsByRequest.size, 2);
    await page.getByRole("button", { name: "返回首页", exact: true }).click();
    page.once("dialog", dialog => dialog.accept());
    await page.getByRole("button", { name: "删除上海行程 V1", exact: true }).click();
    await page.getByRole("button", { name: "删除上海行程 V1", exact: true }).waitFor({ state: "detached" });
    await page.getByRole("button", { name: "删除上海行程 V2", exact: true }).waitFor();
    assert.equal(logs.filter(e => e.method === "DELETE")[0].p, "/api/history/p1");
    assert.deepEqual(errors, []);
    console.log(`${width}px: route, provenance, history and replanning passed`);
  } finally { await context.close(); }
}

(async () => {
  const browser = await playwright.chromium.launch({ headless: true, executablePath: process.env.TRIPMIND_CHROMIUM });
  try { for (const width of [1440, 390]) await exercise(browser, width); }
  finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
