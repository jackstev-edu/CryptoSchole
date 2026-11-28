import path from "node:path";
import { type Page, test } from "@playwright/test";

/**
 * Refreshes docs/screenshots from a running app:  npx playwright test --project=screenshots
 * Run it against an engine that has been up for a while so the pages are populated.
 */
const OUT = path.resolve(import.meta.dirname, "..", "..", "docs", "screenshots");

/** The app scrolls inside <main>, so grow the window until the whole page fits in one picture. */
async function fitToContent(page: Page, width = 1440, maxHeight = 6000) {
  const height = await page.evaluate(() => {
    const main = document.querySelector("main");
    return main ? main.scrollHeight + (window.innerHeight - main.clientHeight) : document.documentElement.scrollHeight;
  });
  await page.setViewportSize({ width, height: Math.min(Math.max(height + 8, 700), maxHeight) });
  await page.waitForTimeout(700);
}

const PAGES: [string, string][] = [
  ["01-overview", "/"],
  ["02-kalshi-desk", "/kalshi"],
  ["03-kraken-desk", "/kraken"],
  ["04-black-scholes-lab", "/lab"],
  ["05-calibration", "/calibration"],
  ["06-strategies", "/strategies"],
  ["07-news", "/news"],
  ["08-decision-log", "/log"],
  ["09-settings", "/settings"],
];

for (const [name, route] of PAGES) {
  test(`screenshot ${name}`, async ({ page }) => {
    await page.goto(route);
    await page.waitForLoadState("networkidle").catch(() => undefined);
    await page.waitForTimeout(3500); // let charts and the first polls land
    if (name === "08-decision-log") {
      const row = page.getByTestId("decision-row").first();
      if (await row.count()) await row.click();
      await page.waitForTimeout(300);
    }
    await fitToContent(page, 1440, name === "07-news" ? 1500 : 6000); // the news list is long; one screenful is enough
    await page.screenshot({ path: path.join(OUT, `${name}.png`) });
  });
}

test("screenshot dark theme", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("cs-theme-2", "dark"));
  await page.goto("/kalshi");
  await page.waitForTimeout(3500);
  await fitToContent(page);
  await page.screenshot({ path: path.join(OUT, "10-kalshi-desk-dark.png") });
});

test("screenshot explainers and unfolded detail", async ({ page }) => {
  await page.goto("/kalshi");
  await page.waitForTimeout(3500);
  await page.getByRole("button", { name: "How to read this page" }).click();
  await page.locator('[data-fold="kalshi-ladder"]').getByRole("button", { name: "Show" }).click();
  await page.locator('[data-fold="kalshi-ladder"]').getByRole("button", { name: "What is this?" }).click();
  await page.waitForTimeout(500);
  await fitToContent(page);
  await page.screenshot({ path: path.join(OUT, "14-kalshi-desk-explained.png") });
});

test("screenshot phone", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  for (const [name, route] of [["11-phone-overview", "/"], ["12-phone-kalshi", "/kalshi"]] as const) {
    await page.goto(route);
    await page.waitForTimeout(3500);
    await page.screenshot({ path: path.join(OUT, `${name}.png`), fullPage: false });
  }
});

test("screenshot command palette", async ({ page }) => {
  await page.goto("/");
  await page.waitForTimeout(2000);
  await page.keyboard.press("Control+k");
  await page.waitForTimeout(500);
  await page.screenshot({ path: path.join(OUT, "13-command-palette.png") });
});
