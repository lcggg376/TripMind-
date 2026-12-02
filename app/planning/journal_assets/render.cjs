// Render only server-generated local journal pages. No remote assets or API calls.
const fs = require("node:fs/promises");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

async function writeLongImage(page, directory) {
  const width = 400;
  const height = await page.evaluate(() => document.documentElement.scrollHeight);
  const pixelBudget = 48_000_000;
  const scale = Math.min(3, Math.floor(Math.sqrt(pixelBudget / (width * height))));
  if (scale < 1) {
    process.exitCode = 2;
    return;
  }
  const client = await page.context().newCDPSession(page);
  const step = 1800;
  for (let top = 0; top < height; top += step) {
    const { data } = await client.send("Page.captureScreenshot", {
      format: "png", captureBeyondViewport: true, fromSurface: true,
      clip: { x: 0, y: top, width, height: Math.min(step, height - top), scale },
    });
    const filename = "tile-" + String(top / step).padStart(5, "0") + ".png";
    await fs.writeFile(path.join(directory, filename), Buffer.from(data, "base64"));
  }
}

async function main() {
  const [format, directory] = process.argv.slice(2);
  let browser;
  try {
    const { chromium } = require("playwright");
    browser = await chromium.launch({ executablePath: process.env.TRIPMIND_CHROMIUM || undefined });
  } catch {
    console.error("RENDERER_UNAVAILABLE");
    process.exitCode = 1;
    return;
  }
  try {
    const page = await browser.newPage({ viewport: { width: 400, height: 800 }, offline: true });
    await page.emulateMedia({ media: format === "pdf" ? "print" : "screen" });
    await page.goto(pathToFileURL(path.join(directory, "journal.html")).href);
    await page.evaluate(() => document.fonts.ready);
    if (format === "png") {
      await writeLongImage(page, directory);
    } else {
      await page.pdf({
        path: path.join(directory, "journal.pdf"), format: "A4", printBackground: true,
        tagged: true, displayHeaderFooter: true, headerTemplate: "<span></span>",
        footerTemplate: '<div style="width:100%;margin:0 12mm;border-top:1px solid #cfc7b3;padding-top:3px;text-align:right;font:9px Georgia;color:#58665a">TripMind　·　<span class="pageNumber"></span> / <span class="totalPages"></span></div>',
        margin: { top: "10mm", right: "12mm", bottom: "15mm", left: "12mm" },
      });
    }
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
