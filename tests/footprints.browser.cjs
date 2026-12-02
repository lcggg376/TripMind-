// Set TRIPMIND_FOOTPRINT_TEST_URL to a running service with a disposable database.
const {chromium, expect} = require("playwright/test");
const {randomUUID} = require("node:crypto");
const path = require("node:path");

async function exercise(browser, baseURL, width) {
  const context = await browser.newContext({baseURL, viewport: {width, height: 900},
    isMobile: width < 741, hasTouch: width < 741});
  try {
    const credentials = {username: "fp-" + randomUUID(), password: randomUUID()};
    expect((await context.request.post("/api/auth/register", {data: credentials})).ok()).toBeTruthy();
    const login = await context.request.post("/api/auth/login", {data: credentials});
    expect(login.ok()).toBeTruthy();
    const auth = await login.json();
    await context.addInitScript(auth => localStorage.setItem("auth", JSON.stringify(auth)), auth);
    if (process.env.TRIPMIND_TEST_ASSETS) {
      const assets = process.env.TRIPMIND_TEST_ASSETS;
      for (const [pattern, filename] of [["**/react@*/umd/react.development.js","react.js"],
          ["**/react-dom@*/umd/react-dom.development.js","react-dom.js"], ["**/standalone@*/babel.min.js","babel.js"],
          ["**/sortablejs@*/Sortable.min.js","Sortable-1.15.6.min.js"]]) {
        await context.route(pattern, route => route.fulfill({path:path.join(assets,filename),contentType:"application/javascript"}));
      }
      await context.route("**/gsap@*/dist/gsap.min.js", route => route.fulfill({body:"",contentType:"application/javascript"}));
    }
    const page = await context.newPage();
    const pageErrors = [];
    page.on("pageerror", err => pageErrors.push(err.message));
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
    const bounds = await page.locator(".fp-screen").boundingBox();
    expect(bounds).toMatchObject({x:0,y:0,width,height:900});
    expect((await page.locator(".fp-map").boundingBox()).width).toBeGreaterThan(width * .70);
    if (width < 741) await expect(page.locator(".fp-sheet-toggle")).toHaveAttribute("aria-expanded","false");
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
    await expect(page.locator('.fp-pin[data-city="430100"] .fp-ripple')).toBeAttached();
    await page.reload();
    await open();
    await expect(page.locator(".fp-place-label[data-lit=true] text").filter({hasText:"长沙"})).toBeVisible();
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
    await page.getByRole("button", {name:"返回旅行画像"}).click();
    await expect(page.getByRole("button", {name:"查看旅行足迹"})).toBeFocused();
    for (const id of ["430100","430300","440100","440300"]) {
      expect((await context.request.put("/api/footprints/"+id,{headers:{Authorization:"Bearer "+auth.token}})).ok()).toBeTruthy();
    }
    await page.getByRole("button", {name:"查看旅行足迹"}).click();
    await counts(2,4);
    const labels = page.locator(".fp-place-label[data-lit=true] text");
    await expect(labels).toHaveCount(4);
    const boxes = await labels.evaluateAll(nodes => nodes.map(node=>node.getBoundingClientRect().toJSON()));
    for (let i=0; i<boxes.length; i++) for (const b of boxes.slice(i+1)) {
      const a = boxes[i];
      expect(a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top).toBeTruthy();
    }
    if (process.env.TRIPMIND_FOOTPRINT_SCREENSHOTS)
      await page.screenshot({path:path.join(process.env.TRIPMIND_FOOTPRINT_SCREENSHOTS,"TripMind-atlas-"+width+".png")});
    await labels.filter({hasText:"湘潭"}).click();
    await expect(page.getByLabel("湖南省城市地图")).toBeVisible();
    await expect(page.locator(".fp-city")).toContainText("湘潭市");
    if (process.env.TRIPMIND_FOOTPRINT_SCREENSHOTS)
      await page.screenshot({path:path.join(process.env.TRIPMIND_FOOTPRINT_SCREENSHOTS,"TripMind-hunan-"+width+".png")});
    expect(pageErrors).toEqual([]);
    console.log(width + "px: fullscreen, city labels, light-up, province drilldown, search, reload, revoke and map retry passed");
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
