import { defineConfig } from "@playwright/test";

const installed = process.env.SELF_HOST === "1";
const baseURL = installed ? "http://127.0.0.1:5173" : "http://127.0.0.1:43719";

export default defineConfig({
  testDir: "./e2e",
  testMatch: installed ? "self-host.spec.ts" : "landing.spec.ts",
  reporter: [["list"], ["html", { open: "never" }]],
  use: { baseURL, trace: "retain-on-failure", serviceWorkers: "block" },
  webServer: installed ? undefined : {
    command: "npm run preview -- --host 127.0.0.1 --port 43719 --strictPort",
    env: { BACKEND_ORIGIN: "http://127.0.0.1:9" },
    url: baseURL,
  },
});
