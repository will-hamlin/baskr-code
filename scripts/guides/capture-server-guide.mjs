// Takes the screenshots for docs/guides/server-installer.md.
//
//   cd frontend/user-platform && npm ci && npx playwright install chromium && cd ../..
//   node scripts/guides/capture-server-guide.mjs
//
// Needs Python 3.11 or newer (set PYTHON to choose one) and a free port 8000.
//
// The script runs the real installer and Setup Wizard from a temporary copy of
// the project, so it never reads or writes your .env.server. Docker is not
// used: PATH holds only the stand-in from fake_docker.py, or nothing at all for
// the "Docker is missing" picture. All keys and addresses are placeholders. The
// operator token and invite code are generated, but no server ever stores them.
//
// Images go to docs/guides/images/server/. The terminal output that the guide
// quotes is printed at the end.
import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import fs from "node:fs";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "../..");
const IMAGES = path.join(ROOT, "docs/guides/images/server");
const { chromium } = createRequire(path.join(ROOT, "frontend/user-platform/package.json"))("@playwright/test");

const WEB_CLIENT = "http://127.0.0.1:4173";
const FAKE_KEY = "example-anthropic-key";
const MAX_BYTES = 250 * 1024;

const work = fs.realpathSync.native(fs.mkdtempSync(path.join(os.tmpdir(), "baskr-server-guide-")));
const fakeBin = path.join(work, "bin");
const emptyBin = path.join(work, "empty");
const children = new Set();

function findPython() {
  const candidates = process.env.PYTHON ? [[process.env.PYTHON]] : [["py", "-3"], ["python3"], ["python"]];
  for (const [command, ...prefix] of candidates) {
    try {
      return execFileSync(command, [...prefix, "-c", "import sys; assert sys.version_info >= (3, 11); print(sys.executable)"],
        { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim();
    } catch { /* Try the next one. */ }
  }
  throw new Error("Python 3.11 or newer was not found. Set PYTHON to its path.");
}
const python = findPython();

/** A fresh copy of the files the installer needs, without any configuration. */
function stage(name) {
  const project = path.join(work, name);
  for (const file of ["installers/server/server_installer.py", "installers/server/wizard.py", "compose.server.yml",
    "Caddyfile.server.example", "backend/Dockerfile", "frontend/user-platform/public"]) {
    fs.cpSync(path.join(ROOT, file), path.join(project, file), { recursive: true });
  }
  return project;
}

/** A small environment, so that no real key, setting, or docker command gets in. */
function environment(bin, extra = {}) {
  const keep = ["SystemRoot", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "LANG"].filter((name) => process.env[name]);
  return { ...Object.fromEntries(keep.map((name) => [name, process.env[name]])), PATH: bin, PYTHONDONTWRITEBYTECODE: "1", ...extra };
}

async function startWizard(name, { bin = fakeBin, env = {} } = {}) {
  const project = stage(name);
  const child = spawn(python, [path.join(project, "installers/server/server_installer.py"), "--wizard", "--no-browser"],
    { cwd: project, env: environment(bin, env), stdio: ["ignore", "pipe", "pipe"] });
  children.add(child);
  const exited = new Promise((resolve) => child.once("exit", (code) => { children.delete(child); resolve(code); }));
  let output = "";
  child.stderr.on("data", (chunk) => { output += chunk; });
  const url = await new Promise((resolve, reject) => {
    child.stdout.on("data", (chunk) => {
      output += chunk;
      const match = output.match(/(http:\/\/127\.0\.0\.1:\d+\/#launch=[\w-]+)\r?\n/);
      if (match) resolve(match[1]);
    });
    exited.then(() => reject(new Error(`The wizard did not start:\n${output}`)));
  });
  return { url, project, exited, output: () => output, stop: async () => { child.kill(); await exited; } };
}

const privateWords = [os.homedir(), os.userInfo().username, os.hostname(), work]
  .map((word) => new RegExp(`(?<![A-Za-z0-9])${word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?![A-Za-z0-9])`, "i"));

/** Everything a reader can see, including field values and the visible part of the log. */
const visibleText = (page) => page.evaluate(() => {
  const log = document.getElementById("log");
  const box = log.getBoundingClientRect();
  const lines = [];
  let offset = 0;
  for (const line of log.textContent.split("\n")) {
    if (line && box.height) {
      const range = document.createRange();
      range.setStart(log.firstChild, offset);
      range.setEnd(log.firstChild, offset + line.length);
      const rect = range.getBoundingClientRect();
      if (rect.bottom > box.top && rect.top < box.bottom) lines.push(line);
    }
    offset += line.length + 1;
  }
  const values = [...document.querySelectorAll("input")].filter((input) => input.offsetParent && input.type !== "password")
    .map((input) => input.value);
  return [document.body.innerText.replace(log.innerText, ""), ...lines, ...values].join("\n");
});

const taken = [];
async function shot(page, name, { keepFocus = false } = {}) {
  // Start at the top: the step list follows the page when it scrolls.
  await page.evaluate(async (keep) => {
    if (!keep) document.activeElement?.blur();
    scrollTo(0, 0);
    await document.fonts.ready;
  }, keepFocus);
  const text = await visibleText(page);
  for (const word of privateWords) assert.doesNotMatch(text, word, `${name} would show a private name or path`);
  const file = path.join(IMAGES, `${name}.png`);
  await page.screenshot({ path: file, fullPage: true });
  const { size } = fs.statSync(file);
  assert.ok(size <= MAX_BYTES, `${name}.png is ${Math.round(size / 1024)} KB`);
  taken.push(`${name}.png (${Math.round(size / 1024)} KB)`);
}

const onStep = (page, step) => page.locator(`[data-step="${step}"]`).waitFor();
const next = (page, step) => page.locator(`[data-step="${step}"] .button.primary`).first().click();
const back = (page, step) => page.locator(`[data-step="${step}"] [data-back]`).click();
const choose = (page, name, value) => page.locator(`input[name="${name}"][value="${value}"]`).check();

async function open(browser, wizard) {
  // 920 CSS pixels show the desktop layout. At this scale, images are 1196 pixels wide.
  const page = await browser.newPage({ viewport: { width: 920, height: 600 }, deviceScaleFactor: 1.3, colorScheme: "light" });
  page.setDefaultTimeout(20_000);
  await page.goto(wizard.url);
  await page.locator("#checks li").first().waitFor();
  return page;
}

/** All five steps for a server on this computer, up to the credentials. */
async function captureInstall(browser) {
  const gate = path.join(work, "gate");
  const wizard = await startWizard("install", { env: { FAKE_DOCKER_GATE: gate } });
  const page = await open(browser, wizard);
  assert.equal(await page.locator('#checks .badge:not([data-level="ok"])').count(), 0, "A check failed. Is port 8000 free?");
  await shot(page, "step-1-check");
  await next(page, 1);

  await onStep(page, 2);
  await page.fill("#server_name", "Example Lab");
  await page.fill("#cors_allowed_origins", WEB_CLIENT);
  await shot(page, "step-2-server-local");
  await next(page, 2);

  await onStep(page, 3);
  await page.fill("#anthropic_api_key", FAKE_KEY);
  await page.fill("#contact_email", "contact@example.com");
  await shot(page, "step-3-ai-providers");
  await next(page, 3);

  await onStep(page, 4);
  await page.fill("#operator_name", "Example Lab IT");
  await page.fill("#operator_contact", "help@example.com");
  await page.locator("#summary li").first().waitFor();
  await shot(page, "step-4-security");
  await next(page, 4);

  await onStep(page, 5);
  await page.waitForFunction(() => document.getElementById("log").textContent.trimEnd().endsWith("Building"));
  await shot(page, "step-5-installing");
  fs.writeFileSync(gate, "");
  await page.locator("#ready").waitFor();
  await shot(page, "step-5-ready");

  await page.click("#finish");
  await onStep(page, "closed");
  assert.equal(await wizard.exited, 0);
  await page.close();
  return wizard.output().replace(/launch=[\w-]+/, "launch=<launch code>").replace(/(asks for it: )\S+/, "$1<launch code>");
}

/** Steps 2 and 4 for servers that other devices can reach, and refused values. */
async function captureVariants(browser) {
  const wizard = await startWizard("variants");
  const page = await open(browser, wizard);
  await next(page, 1);
  await onStep(page, 2);
  await page.fill("#server_name", "Example Lab");

  await choose(page, "deploy_mode", "lan");
  await page.fill("#public_server_url", "http://192.0.2.10:8000");
  await shot(page, "step-2-server-lan");
  await next(page, 2);
  await onStep(page, 3);
  await page.fill("#anthropic_api_key", FAKE_KEY);
  await next(page, 3);
  await onStep(page, 4);
  await page.locator("#summary li").first().waitFor();
  await shot(page, "step-4-security-lan");
  await back(page, 4);
  await back(page, 3);

  await choose(page, "deploy_mode", "public_https");
  await page.fill("#public_server_url", "https://baskr.example.com");
  await page.fill("#cors_allowed_origins", "https://app.example.com");
  await shot(page, "step-2-server-public-https");

  await page.fill("#public_server_url", "http://baskr.example.com");
  await page.fill("#cors_allowed_origins", "*");
  await next(page, 2);
  await page.locator("#cors_allowed_origins-error").waitFor();
  await shot(page, "step-2-refused-values", { keepFocus: true });
  await page.close();
  await wizard.stop();
}

/** Step 1 on a computer that has no docker command. */
async function captureMissingDocker(browser) {
  const wizard = await startWizard("missing", { bin: emptyBin });
  const page = await open(browser, wizard);
  await page.locator("#check-note", { hasText: "Fix the items above" }).waitFor();
  await shot(page, "step-1-docker-missing");
  await page.close();
  await wizard.stop();
}

/** Step 5 when the model download has no internet connection. */
async function captureFailedInstall(browser) {
  const wizard = await startWizard("failed", { env: { FAKE_DOCKER_FAIL: "ollama-pull" } });
  const page = await open(browser, wizard);
  await next(page, 1);
  await onStep(page, 2);
  await next(page, 2);
  await onStep(page, 3);
  await page.fill("#anthropic_api_key", FAKE_KEY);
  await next(page, 3);
  await onStep(page, 4);
  await next(page, 4);
  await page.locator("#install-error").waitFor();
  await shot(page, "step-5-stopped");
  await page.close();
  await wizard.stop();
}

/** Real terminal output. --dry-run never starts Docker. */
function dryRun() {
  const project = stage("dry-run");
  return execFileSync(python, [path.join(project, "installers/server/server_installer.py"), "--non-interactive", "--dry-run",
    "--deploy-mode", "public_https", "--enable-caddy-tls", "--public-server-url", "https://baskr.example.com"],
  { cwd: project, env: environment(emptyBin, { ANTHROPIC_API_KEY: FAKE_KEY }), encoding: "utf8" });
}

let browser;
try {
  fs.mkdirSync(IMAGES, { recursive: true });
  fs.mkdirSync(emptyBin);
  execFileSync(python, [path.join(HERE, "fake_docker.py"), "--install", fakeBin], { stdio: "inherit" });
  browser = await chromium.launch();
  // One at a time: each wizard briefly opens port 8000 to see whether it is free.
  const terminal = await captureInstall(browser);
  await captureVariants(browser);
  await captureMissingDocker(browser);
  await captureFailedInstall(browser);
  console.log(`Saved to ${path.relative(ROOT, IMAGES)}:\n  ${taken.join("\n  ")}`);
  console.log(`\n--- Wizard terminal ---\n${terminal}\n--- Dry run ---\n${dryRun()}`);
} finally {
  await browser?.close();
  for (const child of children) child.kill();
  fs.rmSync(work, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
}
