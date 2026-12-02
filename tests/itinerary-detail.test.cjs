const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

function client() {
  const ctx = vm.createContext({ window: {}, URL });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../frontend/api.js"), "utf8"), ctx);
  return ctx;
}

test("a shared stay has a single unnumbered marker on every day and weather follows its date", () => {
  const loc = {lng: 112.97, lat: 28.19};
  const stay = {name: "坡子街民宿", poi_id: "hotel-id", ...loc};
  const timeline = [{name: "民宿别名", id: "hotel-id", type: "attraction", location: loc},
    {name: "五一广场", type: "attraction", location: {lng: 113, lat: 28.2}}];
  const plan = client().adaptPlan({hotel: stay.name, hotel_location: stay, start_date: "2026-12-06",
    days: [{timeline}, {timeline: timeline.slice(1), transport_legs: [{from_name: stay.name, from_location: loc}]}],
    weather_forecast: [{date: "2026-12-07", day_weather: "小雨", day_temp: 3, night_temp: 0}]});
  for (const day of plan.days) {
    assert.deepEqual(Array.from(day.mapPoints, p => p.kind), ["attraction", "hotel"]);
    assert.equal(day.mapPoints[1].name, stay.name);
  }
  assert.equal(plan.weather[0], null);
  assert.equal(plan.weather[1].text, "小雨");
  assert.equal(plan.weather[1].lo, 0);
});

test("only single-note links or known share links become clickable", () => {
  const { guideNoteUrl } = client();
  assert.equal(guideNoteUrl("https://www.xiaohongshu.com/explore/abc123?xsec_token=x"), "https://www.xiaohongshu.com/explore/abc123?xsec_token=x");
  assert.equal(guideNoteUrl("https://xhslink.com/a/abc"), "https://xhslink.com/a/abc");
  assert.equal(guideNoteUrl("https://www.xiaohongshu.com/search_result"), null);
  assert.equal(guideNoteUrl("https://www.xiaohongshu.com.example.org/explore/abc123"), null);
});

test("old plans can show pending legs without querying when viewed", () => {
  const day = client().adaptPlan({ days: [{ timeline: [{ name: "甲", type: "attraction" }, { type: "lunch" }, { name: "乙", type: "attraction" }] }] }).days[0];
  assert.equal(day.transport_legs.length, 1);
  assert.equal(day.transport_legs[0].from_name, "甲");
  assert.equal(day.transport_legs[0].to_name, "乙");
  assert.equal(day.transport_legs[0].status, "pending");
});

test("page termination after the second persisted leg stops further requests", async () => {
  const ctx = client();
  const controller = new AbortController();
  let calls = 0;
  ctx.apiJson = async (_, options) => {
    const completed = calls++;
    assert.equal(options.signal, controller.signal);
    return { attempt_id: "a", lock_version: 3, total: 5, completed, pending: 5 - completed };
  };
  await ctx.checkTransportLegs("trip", "continue", 3, controller.signal, progress => {
    if (progress.completed === 2) controller.abort();
  });
  assert.equal(calls, 3);
});

test("map SDK receives each persisted route piece unchanged and clears it when geometry is absent", async () => {
  const ctx = client();
  const polylines = [];
  const markers = [];
  ctx.cssColor = (_, fallback) => fallback;
  ctx.ensureAMap = async () => ({
    Map: class { clearMap() { polylines.length = 0; } add() {} setFitView() {} },
    Marker: class { constructor(options) { markers.push(options); } on() {} },
    InfoWindow: class { close() {} }, Pixel: class {},
    Polyline: class { constructor(options) { polylines.push(options.path); } },
  });
  const container = { isConnected: true };
  const pins = [{ name: "江边民宿", lng: 121.01, lat: 31, kind: "hotel" }, { name: "外滩", lng: 121, lat: 31 }];
  const geometry = [[[121, 31], [121.002, 31.004]], [[121.003, 31.005], [121.007, 31.01]]];
  assert.equal(await ctx.initAmapForDay(container, pins, geometry), true);
  assert.deepEqual(polylines, geometry);
  assert.equal(markers[0].title, "住宿 · 江边民宿");
  assert.match(markers[0].content, /<svg/);
  assert.match(markers[0].content, /border-radius:8px/);
  assert.match(markers[1].content, /border-radius:50%/);
  assert.match(markers[1].content, />1<\/span>/);
  await ctx.initAmapForDay(container, pins, []);
  assert.deepEqual(polylines, []);
});
