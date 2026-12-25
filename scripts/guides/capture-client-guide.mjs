#!/usr/bin/env node
// Takes the screenshots in docs/guides/client-installer.md and
// docs/guides/connecting-server-and-client.md from the real apps.
//
//   (cd frontend/user-platform && npm ci && npx playwright install chromium)
//   (cd client/desktop && npm ci)
//   python -m pip install -r backend/requirements-dev.txt
//   node scripts/guides/capture-client-guide.mjs
//
// It builds both clients, starts two throwaway servers (client-guide-server.py),
// and drives the desktop app through Electron and the web client through
// Chromium. App data goes to a temporary folder, and nothing is installed or
// registered. Ports 8000 and 8001 must be free, because the addresses are
// visible in the images. Set PYTHON to choose the interpreter.
//
// The Windows installer pages come from capture-windows-installer.ps1.

import { execSync, spawn } from "node:child_process";
import fs from "node:fs";
import { createRequire } from "node:module";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const frontend = path.join(root, "frontend/user-platform");
const desktop = path.join(root, "client/desktop");
const images = path.join(root, "docs/guides/images");
const { chromium, _electron } = createRequire(path.join(frontend, "package.json"))("@playwright/test");
const electronPath = createRequire(path.join(desktop, "package.json"))("electron");
const python = process.env.PYTHON ?? (process.platform === "win32" ? "python" : "python3");

const SERVER = "http://127.0.0.1:8000";
const SECOND_SERVER = "http://127.0.0.1:8001";
const NO_SERVER = "http://192.0.2.10:8000"; // Reserved for documentation, so nothing answers.
const OPERATOR_TOKEN = "example-operator-token";
const WORKSPACE_TOKEN = "example-workspace-token";
const INVITE_LINK = `baskr://connect?server=${encodeURIComponent(SERVER)}&invite=example-invite-code`;

const temp = fs.mkdtempSync(path.join(os.tmpdir(), "baskr-guide-"));
const cleanups = []; // Run in order: apps and the browser first, then servers.

function listenOnce(port) {
  return new Promise((resolve, reject) => {
    const probe = net.createServer().once("error", reject);
    probe.listen(port, "127.0.0.1", () => {
      const { port: used } = probe.address();
      probe.close(() => resolve(used));
    });
  });
}

function start(command, args) {
  const child = spawn(command, args, { cwd: root, stdio: ["ignore", "ignore", "inherit"] });
  cleanups.push(() => new Promise((resolve) => {
    if (child.exitCode !== null || child.signalCode !== null) return resolve();
    child.once("exit", resolve);
    child.kill();
  }));
  return child;
}

async function waitFor(url, child) {
  for (let tries = 0; tries < 150; tries += 1) {
    if (child.exitCode !== null) throw new Error(`The process behind ${url} stopped.`);
    if (await fetch(url).then((response) => response.ok, () => false)) return;
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  throw new Error(`${url} did not start.`);
}

/** Saves the window, or the area that covers the given parts with a margin. */
async function shoot(page, name, parts = [], margin = 24) {
  const file = path.join(images, `${name}.png`);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  await page.evaluate(() => document.fonts.ready);
  let clip;
  if (parts.length) {
    const boxes = await Promise.all(parts.map((part) => part.boundingBox()));
    const view = await page.evaluate(() => ({ width: window.innerWidth, height: window.innerHeight }));
    const bottom = Math.max(...boxes.map((box) => box.y + box.height));
    if (bottom > view.height) throw new Error(`${name} ends at ${bottom}, below the window height of ${view.height}.`);
    const x = Math.max(0, Math.min(...boxes.map((box) => box.x)) - margin);
    const y = Math.max(0, Math.min(...boxes.map((box) => box.y)) - margin);
    const right = Math.min(view.width, Math.max(...boxes.map((box) => box.x + box.width)) + margin);
    clip = { x, y, width: right - x, height: Math.min(view.height, bottom + margin) - y };
  }
  await page.screenshot({ path: file, animations: "disabled", caret: "hide", clip });
  console.log(`${name}.png  ${Math.round(fs.statSync(file).size / 1024)} KB`);
}

const card = (page) => page.locator(".auth-card");
const address = (page) => page.getByLabel("Server URL or connection link");
const button = (page, name) => page.getByRole("button", { name, exact: true });

async function testConnection(page, url) {
  await address(page).fill(url);
  await button(page, "Test connection").click();
}

async function signIn(page, token) {
  await page.getByLabel("Access token").fill(token);
  await button(page, "Continue").click();
  await page.getByRole("heading", { name: "Flagged publications" }).waitFor();
}

/** Starts the desktop app with its own empty data folder. */
async function openDesktop(profile, ...args) {
  const app = await _electron.launch({
    executablePath: electronPath,
    args: [desktop, "--lang=en-US", ...args],
    env: { ...process.env, BASKR_TEST_USER_DATA: path.join(temp, profile) },
  });
  cleanups.unshift(() => app.close());
  const page = await app.firstWindow();
  await resize(page, 1100, 1200);
  await card(page).waitFor();
  return page;
}

/** Fixes the size of the page, whatever screen the script runs on. */
async function resize(page, width, height) {
  const session = await page.context().newCDPSession(page);
  await session.send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
}

async function desktopSignIn() {
  const page = await openDesktop("sign-in");
  await resize(page, 1000, 850);
  await shoot(page, "client/desktop-first-start");
  await resize(page, 1100, 1200);

  await address(page).fill(SERVER);
  await shoot(page, "connect/connect-screen", [card(page)]);
  await button(page, "Test connection").click();
  await page.getByLabel("Server status").waitFor();
  await shoot(page, "connect/test-connection-succeeded", [card(page)]);

  await page.getByLabel("Access token").fill(WORKSPACE_TOKEN);
  await shoot(page, "connect/paste-access-token", [card(page)]);
  await signIn(page, WORKSPACE_TOKEN);
  await page.getByText("Heat-tolerant symbionts delay").first().waitFor();
  await page.getByText("4 papers").waitFor();
  await resize(page, 1200, 860);
  await shoot(page, "connect/connected-feed");

  await page.getByLabel(/^Account menu/).click();
  await button(page, "Switch server").waitFor();
  await shoot(page, "connect/switch-server-menu", [page.locator(".account-dropdown")], 0);
  await resize(page, 1100, 1200);
  await button(page, "Switch server").click();
  await testConnection(page, SECOND_SERVER);
  await page.getByLabel("Server status").waitFor();
  await signIn(page, WORKSPACE_TOKEN);

  // Back on the connect screen, both servers are saved.
  await page.getByLabel(/^Account menu/).click();
  await button(page, "Switch server").click();
  await button(page, "Example Lab").click();
  await button(page, "Use saved sign-in").waitFor();
  await shoot(page, "connect/saved-servers", [card(page)]);
}

async function desktopUnreachable() {
  const page = await openDesktop("unreachable");
  await testConnection(page, NO_SERVER);
  await page.getByText("Could not reach that server.").waitFor();
  await shoot(page, "connect/test-connection-unreachable", [card(page)]);
}

async function desktopInvite() {
  // The operating system starts the app with the link as its argument.
  const page = await openDesktop("invite", INVITE_LINK);
  await page.getByRole("heading", { name: "Create your workspace" }).waitFor();
  await shoot(page, "connect/open-connection-link", [card(page)]);
  await page.getByLabel("Workspace name").fill("Kelp Forest Lab");
  await shoot(page, "connect/redeem-invite", [card(page)]);
  await button(page, "Redeem invite").click();
  await page.getByRole("heading", { name: "Save your access token" }).waitFor();
  await shoot(page, "connect/save-access-token", [card(page)]);
  await button(page, "I have saved it").click();
  await page.getByRole("heading", { name: "Flagged publications" }).waitFor();
  await page.waitForLoadState("networkidle");
  // The counters in the header load last.
  await page.waitForFunction(() => !document.querySelector("header")?.textContent.includes("—"));
  await resize(page, 1100, 760);
  await shoot(page, "connect/new-workspace");
}

async function openWeb(browser, url, height = 1500) {
  const context = await browser.newContext({ viewport: { width: 1100, height }, locale: "en-US" });
  const page = await context.newPage();
  await page.goto(url);
  return page;
}

async function webClient(browser, origin) {
  // What install-web-client opens with --server.
  const page = await openWeb(browser, `${origin}/index.html#/connect?server=${encodeURIComponent(SERVER)}`);
  await card(page).waitFor();
  await button(page, "Test connection").click();
  await page.getByLabel("Server status").waitFor();
  await shoot(page, "client/web-client-connect", [card(page)]);

  await signIn(page, OPERATOR_TOKEN);
  await page.goto(`${origin}/index.html#/team`);
  const invites = page.locator(".operator-invites");
  const team = [page.locator(".page-heading"), invites];
  await invites.getByText("Reading group").waitFor();
  await page.getByLabel("Note").fill("Kelp Forest Lab");
  await shoot(page, "connect/create-invite", team);
  await button(page, "Create invite").click();
  await invites.getByRole("heading", { name: "New invite" }).waitFor();
  await page.getByLabel("Revoke Kelp Forest Lab").waitFor();
  await shoot(page, "connect/invite-created", team);

  await page.reload();
  await page.getByLabel("Revoke Kelp Forest Lab").click();
  await invites.getByText("Revoked").waitFor();
  await shoot(page, "connect/invite-revoked", team);
}

async function webBlocked(browser, origin) {
  const page = await openWeb(browser, `${origin}/index.html#/connect`);
  await testConnection(page, SERVER);
  await page.getByText("Could not reach that server.").waitFor();
  await shoot(page, "connect/test-connection-cors-blocked", [card(page)]);
}

async function webLanding(browser, origin) {
  const page = await openWeb(browser, `${origin}/`, 700);
  await page.getByRole("heading", { level: 1 }).waitFor();
  await page.waitForLoadState("networkidle");
  await shoot(page, "client/web-client-start");
}

async function main() {
  for (const url of [SERVER, SECOND_SERVER]) {
    const { port } = new URL(url);
    await listenOnce(Number(port)).catch(() => { throw new Error(`Port ${port} is in use. Stop the program that uses it, then run this again.`); });
  }
  for (const cwd of [frontend, desktop]) execSync("npm run build --silent", { cwd, stdio: ["ignore", "ignore", "inherit"] });

  // The servers list the first web client and not the second.
  const listed = `http://127.0.0.1:${await listenOnce(0)}`;
  const unlisted = `http://127.0.0.1:${await listenOnce(0)}`;
  const serve = (origin) => start(process.execPath, ["installers/client/serve-web-client.mjs", "--port", new URL(origin).port]);
  const api = (url, name, workspace) => start(python, [
    "scripts/guides/client-guide-server.py", "--port", new URL(url).port, "--name", name, "--workspace", workspace, "--cors", listed,
  ]);
  await Promise.all([
    waitFor(`${SERVER}/api/health`, api(SERVER, "Example Lab", "Reef Ecology Group")),
    waitFor(`${SECOND_SERVER}/api/health`, api(SECOND_SERVER, "Field Station", "Coastal Survey Team")),
    waitFor(`${listed}/`, serve(listed)),
    waitFor(`${unlisted}/`, serve(unlisted)),
  ]);

  const browser = await chromium.launch();
  cleanups.unshift(() => browser.close());
  // Let every flow end before the cleanup, even if one of them fails.
  const results = await Promise.allSettled([
    desktopSignIn(), desktopUnreachable(),
    // The invite list shows how often the invite was used, so the order matters.
    desktopInvite().then(() => webClient(browser, listed)), webBlocked(browser, unlisted), webLanding(browser, listed),
  ]);
  const failures = results.filter((result) => result.status === "rejected").map((result) => result.reason);
  if (failures.length) throw new AggregateError(failures, "Some screenshots are missing.");
}

try {
  await main();
} catch (error) {
  console.error(error);
  process.exitCode = 1;
} finally {
  for (const cleanup of cleanups) await cleanup().catch((error) => console.error(error));
  fs.rmSync(temp, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
}
