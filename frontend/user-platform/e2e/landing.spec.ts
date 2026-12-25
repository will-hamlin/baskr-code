import { expect, test, type Locator, type Page } from "@playwright/test";

const HEADLINE = "New papers, read against your questions.";

/** Signed-out visitor. The API is mocked because the preview has no backend. */
async function open(page: Page, { offline = false } = {}) {
  await page.context().route("**/api/**", route => {
    if (offline) return route.abort();
    if (route.request().url().endsWith("/api/workspace/instance")) return route.fulfill({ json: { local_mode: false } });
    return route.fulfill({ status: 401, json: {} });
  });
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(HEADLINE);
}

const siteNav = (page: Page) => page.getByRole("navigation", { name: "Site" });

const overflows = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);

test("hero, example feed, and accessible names", async ({ page }) => {
  await open(page);
  const actions = page.locator(".lp-hero .lp-actions");
  await expect(actions.getByRole("link", { name: "Connect to a server" })).toHaveAttribute("href", "#/connect");
  await expect(actions.getByRole("link", { name: "Install server & client" })).toHaveAttribute("href", "#self-host");
  await expect(actions.getByRole("link", { name: "Read the source" })).toHaveAttribute("href", /^https:\/\/github\.com\//);
  await expect(page.locator(".lp-flag .relation")).toHaveText([/^ANSWERS/, /^EXTENDS/, /^CONTRADICTS/]);

  for (const control of await page.locator("a, button").all())
    await expect(control).toHaveAccessibleName(/\S/);
});

test("section links stay on the landing page", async ({ page }) => {
  await open(page);
  for (const [name, id] of [["Architecture", "architecture"], ["How it works", "how"], ["Install", "self-host"]]) {
    await siteNav(page).getByRole("link", { name, exact: true }).click();
    await expect(page).toHaveURL(new RegExp(`#${id}$`));
    await expect(page.locator(`#${id}`).getByRole("heading", { level: 2 })).toBeInViewport();
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(HEADLINE);
  }
});

test("a link to a section works in a new tab, before the server has answered", async ({ page }) => {
  await page.route("**/api/**", async route => {
    await new Promise(resolve => setTimeout(resolve, 500));
    await route.fulfill({ status: 401, json: {} });
  });
  await page.goto("/#install");
  await expect(page.getByRole("heading", { name: "Install the server, then connect your client." })).toBeInViewport();
});

test("architecture diagram", async ({ page }) => {
  await open(page);
  const diagram = page.locator("#architecture").getByRole("figure");
  await expect(diagram).toBeVisible();
  await expect(diagram).toHaveAccessibleName(/The server fetches each paper once/);
  await expect(diagram.getByRole("heading")).toHaveText(["Academic sources", "baskr Server", "baskr Clients"]);
  for (const text of [
    "PubMed, arXiv, bioRxiv, medRxiv, and OpenAlex", "PostgreSQL", "Redis Stack", "Local Ollama, or OpenAI",
    "Claude", "Windows, macOS, and Linux", "Browser web client", "baskr://connect", "OS keychain",
  ]) await expect(diagram).toContainText(text);
});

test("server and client install commands", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await open(page);

  const check = async (block: Locator, tab: string, script: string) => {
    await block.getByRole("tab", { name: tab, exact: true }).click();
    await expect(block.getByRole("tab", { selected: true })).toHaveText(tab);
    const panel = block.getByRole("tabpanel", { name: tab, exact: true });
    await expect(panel).toHaveText(new RegExp(`^${script.replace(/[\\.]/g, "\\$&")}$`));
    // Clear first, so that a copy that does nothing cannot pass.
    await page.evaluate(() => navigator.clipboard.writeText("nothing copied"));
    await block.getByRole("button", { name: /^(Copy|Copied) / }).click();
    await expect(block.getByRole("button", { name: /^Copied / })).toBeVisible();
    const copied = await page.evaluate(() => navigator.clipboard.readText());
    expect(copied.replace(/\r\n/g, "\n")).toBe(await panel.innerText());
  };

  await expect(page.getByRole("group", { name: "Download install commands" }).getByRole("tabpanel"))
    .toHaveText(/^git clone https:\/\/\S+\.git baskr\s+cd baskr$/);
  const server = page.getByRole("group", { name: "Server install commands" });
  await check(server, "Windows", ".\\installers\\server\\install-server.cmd");
  await check(server, "macOS / Linux", "bash installers/server/install-server.sh");

  const client = page.getByRole("group", { name: "Client install commands" });
  await check(client, "Desktop (Windows)", ".\\installers\\client\\install-client.cmd");
  await check(client, "Web client (local)", "bash installers/client/install-web-client.sh");
  await check(client, "Desktop (macOS / Linux)", "bash installers/client/install-client.sh");

  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("ArrowRight");
  await expect(client.getByRole("tab", { name: "Desktop (Windows)" })).toBeFocused();
  await expect(client.getByRole("tabpanel")).toContainText("install-client.cmd");
  // The two blocks are independent.
  await expect(server.getByRole("tab", { selected: true })).toHaveText("macOS / Linux");
});

test("setup guide links", async ({ page }) => {
  await open(page);
  for (const [name, file] of [
    ["Server installer guide", "server-installer.md"],
    ["Client installer guide", "client-installer.md"],
    ["Connecting server and client", "connecting-server-and-client.md"],
  ]) await expect(page.locator("#self-host").getByRole("link", { name, exact: true }))
    .toHaveAttribute("href", new RegExp(`/blob/main/docs/guides/${file.replace(".", "\\.")}$`));
});

test("no horizontal overflow on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page);
  expect(await overflows(page)).toBe(false);
  // The page clips its own overflow, so also look for anything past the edge.
  // Long commands scroll inside their own box.
  const outside = await page.locator(".lp *:not(.lp-code *)").evaluateAll(nodes =>
    nodes.filter(node => node.getBoundingClientRect().right > window.innerWidth + 0.5).map(node => node.className || node.tagName));
  expect(outside).toEqual([]);

  const boxes = await page.locator("#architecture .lp-node").evaluateAll(nodes =>
    nodes.map(node => node.getBoundingClientRect()).map(({ top, bottom }) => ({ top, bottom })));
  expect(boxes).toHaveLength(3);
  expect(boxes[1].top).toBeGreaterThan(boxes[0].bottom);
  expect(boxes[2].top).toBeGreaterThan(boxes[1].bottom);
});

test("connect, sign-in, and invite entry", async ({ page }) => {
  await open(page);
  await page.locator(".lp-hero").getByRole("link", { name: "Connect to a server" }).click();
  await expect(page).toHaveURL(/#\/connect$/);
  await expect(page.getByLabel(/^Server URL/)).toBeVisible();

  await page.goBack();
  await siteNav(page).getByRole("link", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/#\/signin$/);
  await expect(page.getByLabel("Access token")).toBeVisible();

  await page.goto("/#/invite/browser-test");
  await expect(page.getByLabel("Invite code")).toHaveValue("browser-test");
  await expect(page.getByLabel("Workspace name")).toBeVisible();
});

test("unreachable backend still shows the landing page", async ({ page }) => {
  await open(page, { offline: true });
  await expect(page.locator("#architecture").getByRole("figure")).toBeVisible();
  await page.locator(".lp-hero").getByRole("link", { name: "Connect to a server" }).click();
  await expect(page.getByLabel(/^Server URL/)).toBeVisible();
});
