import { defineConfig, devices } from "@playwright/test";

/**
 * Tests run against an already-running CryptoSchole (the Docker container or `make dev`).
 *   npx playwright test --project=smoke         one smoke test per page
 *   npx playwright test --project=screenshots   refresh docs/screenshots
 */
const baseURL = process.env.CRYPTOSCHOLE_URL ?? "http://localhost:8787";

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: [["list"]],
  use: { baseURL, trace: "retain-on-failure" },
  projects: [
    {
      name: "smoke",
      testMatch: /smoke\.spec\.ts/,
      use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } },
    },
    {
      name: "screenshots",
      testMatch: /screenshots\.spec\.ts/,
      use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } },
    },
  ],
});
