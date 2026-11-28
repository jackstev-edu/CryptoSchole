import { expect, test } from "@playwright/test";

test("health endpoint reports paper-only", async ({ request }) => {
  const response = await request.get("/api/health");
  expect(response.ok()).toBeTruthy();
  const body = (await response.json()) as { paper_only: boolean };
  expect(body.paper_only).toBe(true);
});

test("the app loads and shows the PAPER MODE badge", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("PAPER MODE").first()).toBeVisible();
});
