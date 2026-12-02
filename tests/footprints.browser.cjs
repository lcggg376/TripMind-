// Set TRIPMIND_FOOTPRINT_TEST_URL to a running service with a disposable database.
const {chromium, expect} = require("playwright/test");
const {randomUUID} = require("node:crypto");

async function exercise(browser, baseURL, width) {
  const context = await browser.newContext({baseURL, viewport: {width, height: 900}});
  try {
    const credentials = {username: "fp-" + randomUUID(), password: randomUUID()};
    expect((await context.request.post("/api/auth/register", {data: credentials})).ok()).toBeTruthy();
    const login = await context.request.post("/api/auth/login", {data: credentials});
    expect(login.ok()).toBeTruthy();
    await context.addInitScript(auth => localStorage.setItem("auth", JSON.stringify(auth)), await login.json());
    const page = await context.newPage();
    await page.goto("/");
    async function open() {
      await page.getByRole("button", {name: "打开我的旅行画像"}).click();
      await page.getByRole("button", {name: "查看旅行足迹"}).click();
      await expect(page.getByLabel("全国足迹地图")).toBeVisible();
    }
    async function find(term, name) {
      await page.getByLabel("查找城市").fill(term);
      await page.locator(".fp-list button").filter({hasText: name}).click();
    }
    async function counts(provinces, cities) {
      await expect(page.locator(".fp-counts b")).toHaveText([String(provinces), String(cities), "0"]);
    }
    await open();
    await counts(0, 0);
    await page.getByLabel("查找城市").fill("嘉义");
    await expect(page.locator(".fp-list button")).toHaveCount(2);
    await expect(page.locator(".fp-list")).toContainText("嘉义县");
    await expect(page.locator(".fp-list")).toContainText("嘉义市");
    await page.getByLabel("查找城市").fill("湖南");
    await expect(page.locator(".fp-list")).toContainText("长沙市");
    await find("星城", "长沙市");
    await page.getByRole("button", {name: "点亮城市", exact: true}).click();
    await counts(1, 1);
    await page.reload();
    await open();
    const hunan = page.getByLabel("全国足迹地图").getByRole("button", {name: "湖南省", exact: true});
    await expect(hunan).toHaveAttribute("data-lit", "true");
    await hunan.focus();
    await hunan.press("Enter");
    const cityMap = page.getByLabel("湖南省城市地图");
    await expect(cityMap.getByRole("button", {name: "长沙市", exact: true})).toHaveAttribute("data-lit", "true");
    await expect(cityMap.getByRole("button", {name: "株洲市", exact: true})).toHaveAttribute("data-lit", "false");
    await find("株洲", "株洲市");
    await page.getByRole("button", {name: "点亮城市", exact: true}).click();
    await counts(1, 2);
    for (const [city, n] of [["长沙市", 1], ["株洲市", 0]]) {
      await find(city, city);
      await page.getByRole("button", {name: "撤销点亮"}).click();
      await counts(n, n);
    }
    await page.route("**/footprints/national.json", route => route.abort());
    await page.getByRole("button", {name: "返回全国", exact: true}).click();
    await expect(page.getByRole("button", {name: "重试地图"})).toBeVisible();
    await page.getByLabel("查找城市").fill("成都");
    await expect(page.locator(".fp-list button").filter({hasText: "成都市"})).toBeVisible();
    await page.unroute("**/footprints/national.json");
    await page.getByRole("button", {name: "重试地图"}).click();
    await expect(page.getByLabel("全国足迹地图")).toBeVisible();
    expect(await page.locator(".fp-atlas").evaluate(el => el.scrollWidth <= el.clientWidth)).toBeTruthy();
    console.log(width + "px: search, mark, reload, revoke and map retry passed");
  } finally {
    await context.close();
  }
}

(async () => {
  const baseURL = process.env.TRIPMIND_FOOTPRINT_TEST_URL;
  if (!baseURL) throw new Error("Set TRIPMIND_FOOTPRINT_TEST_URL to the disposable test service");
  const browser = await chromium.launch({executablePath: process.env.TRIPMIND_CHROMIUM});
  try {
    for (const width of [1440, 390]) await exercise(browser, baseURL, width);
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
