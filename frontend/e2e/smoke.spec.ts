import { type Page, expect, test } from "@playwright/test";

/** One smoke test per page, run against a real, running CryptoSchole (see playwright.config.ts). */

async function open(page: Page, path: string, heading: string) {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(path);
  await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
  // the permanent safety furniture is on every page
  await expect(page.getByTestId("paper-badge")).toBeVisible();
  await expect(page.getByTestId("kill-switch")).toBeVisible();
  await expect(page.getByTestId("engine-toggle")).toBeVisible();
  return errors;
}

test("API: health reports paper-only and no live-trading control exists", async ({ request }) => {
  const health = await (await request.get("/api/health")).json();
  expect(health.paper_only).toBe(true);
  // The API surface has no route that places an order or moves money, and nothing to "go live".
  const openapi = (await (await request.get("/api/openapi.json")).json()) as { paths: Record<string, unknown> };
  const paths = Object.keys(openapi.paths);
  expect(paths.length).toBeGreaterThan(20);
  expect(paths.filter((p) => /order|withdraw|deposit|transfer|go-?live|live-?trading|promote/i.test(p))).toEqual([]);
});

test("Overview", async ({ page }) => {
  const errors = await open(page, "/", "Overview");
  await expect(page.getByText("How the practice money is doing")).toBeVisible();
  await expect(page.getByText("Strategies", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("Are the data feeds working?")).toBeVisible();
  await expect(page.getByText("What the engine just did, and why")).toBeVisible();
  // every page explains itself in plain English behind a button, and extra detail is folded away
  await page.getByRole("button", { name: "How to read this page" }).click();
  await expect(page.getByText("practice trades with pretend money")).toBeVisible();
  const feeds = page.locator('[data-fold="overview-health"]');
  await expect(feeds).toHaveAttribute("data-open", "false");
  await feeds.getByRole("button", { name: "Show" }).click();
  await expect(feeds).toHaveAttribute("data-open", "true");
  await feeds.getByRole("button", { name: "What is this?" }).click();
  await expect(feeds.getByRole("note")).toContainText("refuses to trade on old data");
  expect(errors).toEqual([]);
});

test("Kalshi Desk", async ({ page }) => {
  const errors = await open(page, "/kalshi", "Kalshi Desk");
  await expect(page.getByRole("combobox", { name: "Event", exact: true })).toBeVisible();
  await expect(page.getByRole("tab", { name: "Lognormal" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Practice trades" })).toBeVisible();
  await expect(page.getByText("How finished events turned out")).toBeVisible();
  expect(errors).toEqual([]);
});

test("Kraken Desk", async ({ page }) => {
  const errors = await open(page, "/kraken", "Kraken Desk");
  await expect(page.getByRole("heading", { name: "Spot paper account" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Futures paper account" })).toBeVisible();
  await expect(page.getByText("Synthetic option replicator").first()).toBeVisible();
  await expect(page.getByText("Kalshi delta hedge").first()).toBeVisible();
  expect(errors).toEqual([]);
});

test("Black–Scholes Lab", async ({ page }) => {
  const errors = await open(page, "/lab", "Black–Scholes Lab");
  await expect(page.getByText("Binary vs vanilla: all-or-nothing bets")).toBeVisible();
  await expect(page.getByText("The Black–Scholes equation, term by term")).toBeVisible();
  await page.locator('[data-fold="lab-pde"]').getByRole("button", { name: "Show" }).click(); // the equation is folded away until asked for
  // the four PDE terms must sum to ~0 whatever the sliders say
  await expect(page.getByTestId("pde-residual")).toHaveText("$0.00/yr");
  await page.getByRole("slider", { name: "Volatility σ" }).press("ArrowRight");
  await expect(page.getByTestId("pde-residual")).toHaveText("$0.00/yr");
  expect(errors).toEqual([]);
});

test("Calibration & Results", async ({ page }) => {
  const errors = await open(page, "/calibration", "Calibration & Results");
  await expect(page.getByTestId("verdict").first()).toBeVisible();
  await expect(page.getByText("When the model says 70%, does it happen 70% of the time?")).toBeVisible();
  await expect(page.getByText("Settlement times", { exact: true })).toBeVisible();
  await expect(page.getByText("Trades not taken, and why").first()).toBeVisible(); // a finished backtest shows a second one
  await expect(page.getByTestId("run-backtest")).toBeVisible();
  expect(errors).toEqual([]);
});

test("Strategies", async ({ page }) => {
  const errors = await open(page, "/strategies", "Strategies");
  await expect(page.getByText("Your strategies")).toBeVisible();
  await page.getByTestId("new-strategy").click();
  await expect(page.getByRole("dialog", { name: "New strategy" })).toBeVisible();
  // inline validation: an impossible edge is flagged before anything is sent
  await page.getByLabel("Min edge").fill("9");
  await expect(page.getByRole("alert").filter({ hasText: "must be ≤ 0.5" })).toBeVisible();
  await expect(page.getByTestId("create-and-start")).toBeDisabled();
  await page.keyboard.press("Escape");
  expect(errors).toEqual([]);
});

test("News", async ({ page }) => {
  const errors = await open(page, "/news", "News");
  await expect(page.getByRole("button", { name: "All coins" })).toBeVisible();
  await expect(page.getByRole("combobox", { name: "Source", exact: true })).toBeVisible();
  expect(errors).toEqual([]);
});

test("Decision Log", async ({ page }) => {
  const errors = await open(page, "/log", "Decision Log");
  await expect(page.getByLabel("Search decisions")).toBeVisible();
  await expect(page.getByRole("combobox", { name: "Venue", exact: true })).toBeVisible();
  expect(errors).toEqual([]);
});

test("Settings never shows a secret, only whether one is configured", async ({ page }) => {
  const errors = await open(page, "/settings", "Settings");
  await expect(page.getByText("Kraken keys are refused.")).toBeVisible();
  await expect(page.getByText("Risk limits (the safety rules)")).toBeVisible();
  await expect(page.getByText("Kalshi: max per event")).toBeVisible();
  await expect(page.getByText(/configured ✓|not set/).first()).toBeVisible();
  const body = (await page.locator("body").innerText()).toLowerCase();
  expect(body).not.toContain("sk-ant-");
  expect(body).not.toContain("begin private key");
  expect(errors).toEqual([]);
});

test("Command palette opens with the keyboard and navigates", async ({ page }) => {
  await open(page, "/", "Overview");
  await page.keyboard.press("Control+k");
  await page.getByPlaceholder("Jump to a page").fill("lab");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { level: 1, name: "Black–Scholes Lab" })).toBeVisible();
});

test("Phone layout uses the bottom tab bar", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, "/", "Overview");
  const tabs = page.getByRole("navigation", { name: "Pages" }).last();
  await expect(tabs).toBeVisible();
  await tabs.getByRole("link", { name: "Kalshi" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Kalshi Desk" })).toBeVisible();
  // Measure once the tables have loaded: wide tables must scroll inside their card, never widen the page.
  await page.waitForLoadState("networkidle").catch(() => undefined);
  await page.waitForTimeout(2500);
  const widths = await page.evaluate(() => {
    const main = document.querySelector("main");
    return { page: document.documentElement.scrollWidth - document.documentElement.clientWidth, main: main ? main.scrollWidth - main.clientWidth : 0 };
  });
  expect(widths.page).toBeLessThanOrEqual(1);
  expect(widths.main).toBeLessThanOrEqual(1);
});
