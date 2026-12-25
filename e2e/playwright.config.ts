import { defineConfig } from "@playwright/test";
import { OUTPUT } from "./support/process";

export default defineConfig({
  globalSetup: "./support/global-setup.ts",
  outputDir: OUTPUT,
  // The servers are shared between tests, and some tests stop or restart one.
  workers: 1,
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  // A retry would hide a real race between a client and a server.
  retries: 0,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: [["list"], ["html", { open: "never" }]],
  projects: [
    {
      name: "web",
      testDir: "./web",
      use: {
        browserName: "chromium",
        viewport: { width: 1280, height: 900 },
        trace: "retain-on-failure",
        serviceWorkers: "block",
      },
    },
    { name: "desktop", testDir: "./desktop" },
  ],
});
