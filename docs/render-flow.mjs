// Renders docs/flow.html to docs/flow.png. Run from the repo root: node docs/render-flow.mjs
// Needs Playwright with Chromium (npm i -D playwright && npx playwright install chromium).
import { createRequire } from "node:module";
import { fileURLToPath, pathToFileURL } from "node:url";
import path from "node:path";

// CommonJS require honours NODE_PATH, so a globally installed Playwright works too.
const { chromium } = createRequire(import.meta.url)("playwright");
const dir = path.dirname(fileURLToPath(import.meta.url));
const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 2200, height: 800 }, deviceScaleFactor: 1.5 });
await page.goto(pathToFileURL(path.join(dir, "flow.html")).href);
await page.evaluate(() => document.fonts.ready);
await page.locator(".page").screenshot({ path: path.join(dir, "flow.png") });
await browser.close();
