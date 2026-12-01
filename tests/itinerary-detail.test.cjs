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
  ctx.cssColor = (_, fallback) => fallback;
  ctx.ensureAMap = async () => ({
    Map: class { clearMap() { polylines.length = 0; } add() {} setFitView() {} },
    Marker: class { on() {} },
    InfoWindow: class { close() {} }, Pixel: class {},
    Polyline: class { constructor(options) { polylines.push(options.path); } },
  });
  const container = { isConnected: true };
  const pins = [{ name: "外滩", lng: 121, lat: 31 }];
  const geometry = [[[121, 31], [121.002, 31.004]], [[121.003, 31.005], [121.007, 31.01]]];
  assert.equal(await ctx.initAmapForDay(container, pins, geometry), true);
  assert.deepEqual(polylines, geometry);
  await ctx.initAmapForDay(container, pins, []);
  assert.deepEqual(polylines, []);
});
