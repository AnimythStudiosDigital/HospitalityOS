import { defineConfig, devices } from "@playwright/test";

/**
 * The journeys a hotel depends on, through the real app: the widget a guest
 * uses and the dashboard staff use, against a running stack (`make dev`,
 * or the CI compose stack). Run with `make e2e`.
 *
 * One worker, in order: the chat is rate-limited per IP (20 a minute), and
 * every test shares one backend, so running them side by side would test
 * the rate limiter, not the product.
 */
export default defineConfig({
  testDir: "./tests",
  globalSetup: "./global-setup.ts",
  workers: 1,
  fullyParallel: false,
  retries: process.env.CI ? 1 : 0,
  // A guest turn can call a hosted model locally; keyless in CI is faster.
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: process.env.E2E_BASE_URL || "http://localhost:3000",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    // The widget is what a guest touches, on a phone.
    { name: "phone", use: { ...devices["Pixel 7"] }, testMatch: /guest\.spec\.ts/ },
    // The dashboard is used at the front desk, on a laptop. The handoff
    // test drives both: a phone-sized guest page and a desktop staff page.
    { name: "desk", use: { ...devices["Desktop Chrome"] }, testMatch: /staff\.spec\.ts/ },
  ],
});
