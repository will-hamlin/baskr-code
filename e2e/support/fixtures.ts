import { test as base, expect, type Page } from "@playwright/test";
import { Backend, type Workspace } from "./backend";
import { Providers } from "./providers";
import { WebClient } from "./web-client";

export { expect };
export type { Backend, Workspace };

interface World {
  providers: Providers;
  /** The web client whose origin both servers allow. */
  web: WebClient;
  /** The same web client on an origin that no server allows. */
  unlisted: WebClient;
  alpha: Backend;
  beta: Backend;
}

type WorkerFixtures = { world: World } & World;

export const test = base.extend<object, WorkerFixtures>({
  world: [async ({}, use) => {
    const cleanup: (() => Promise<void>)[] = [];
    try {
      const providers = await Providers.start();
      cleanup.push(() => providers.stop());
      const [web, unlisted] = await Promise.all([WebClient.start(), WebClient.start()]);
      cleanup.push(() => web.stop(), () => unlisted.stop());
      const redis = process.env.E2E_REDIS_URLS!.split(",");
      const server = async (key: string, serverName: string, redisUrl: string) => {
        const backend = await Backend.create({
          key, serverName, redisUrl, allowedOrigins: [web.origin], providersUrl: providers.url,
        });
        cleanup.push(() => backend.dispose());
        return backend;
      };
      // Wait for both even if one fails, so that the cleanup below sees both.
      const starting = [
        server("alpha", "Alpha Lab Server", redis[0]),
        server("beta", "Beta Lab Server", redis[1]),
      ];
      await Promise.allSettled(starting);
      const [alpha, beta] = await Promise.all(starting);
      await use({ providers, web, unlisted, alpha, beta });
    } finally {
      const results = await Promise.allSettled(cleanup.reverse().map(stop => stop()));
      for (const result of results) if (result.status === "rejected") throw result.reason;
    }
  }, { scope: "worker", timeout: 180_000 }],
  providers: [({ world }, use) => use(world.providers), { scope: "worker" }],
  web: [({ world }, use) => use(world.web), { scope: "worker" }],
  unlisted: [({ world }, use) => use(world.unlisted), { scope: "worker" }],
  alpha: [({ world }, use) => use(world.alpha), { scope: "worker" }],
  beta: [({ world }, use) => use(world.beta), { scope: "worker" }],
});

// Steps that the web and desktop tests share. Both clients are the same page.

export const connectScreen = (page: Page) => page.getByRole("region", { name: "Server connection" });
export const serverField = (page: Page) => page.getByLabel("Server URL or connection link");
export const accountMenu = (page: Page, workspace: string) =>
  page.getByLabel(`Account menu for ${workspace}`, { exact: true });

export async function testConnection(page: Page, server: string): Promise<void> {
  await serverField(page).fill(server);
  await page.getByRole("button", { name: "Test connection" }).click();
}

export async function submitToken(page: Page, server: string, token: string, remember?: boolean): Promise<void> {
  await serverField(page).fill(server);
  await page.getByLabel("Access token").fill(token);
  if (remember !== undefined) await page.getByLabel("Keep me signed in on this device").setChecked(remember);
  await page.getByRole("button", { name: "Continue" }).click();
}

export async function expectWorkspace(page: Page, server: Backend, workspace: string): Promise<void> {
  await expect(accountMenu(page, workspace)).toBeVisible();
  await expect(page.getByRole("contentinfo")).toContainText(server.host);
}

export async function signIn(page: Page, server: Backend, workspace: Workspace, remember?: boolean): Promise<void> {
  await submitToken(page, server.url, workspace.token, remember);
  await expectWorkspace(page, server, workspace.name);
}

export async function openMenu(page: Page, workspace: string): Promise<void> {
  await accountMenu(page, workspace).click();
}

export async function goTo(page: Page, route: string, heading: string): Promise<void> {
  await page.evaluate(next => { window.location.hash = next; }, `#/${route}`);
  await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
}

/** Redeems the invite that is already filled in and returns the new token. */
export async function redeem(page: Page, workspace: string): Promise<string> {
  await page.getByLabel("Workspace name").fill(workspace);
  await page.getByRole("button", { name: "Redeem invite" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Save your access token" })).toBeVisible();
  const token = await page.locator(".auth-card code").innerText();
  await page.getByRole("button", { name: "I have saved it" }).click();
  return token;
}

/** Opens the connect screen from inside a workspace. */
export async function switchServer(page: Page, workspace: string): Promise<void> {
  await openMenu(page, workspace);
  await page.getByRole("button", { name: "Switch server" }).click();
  await expect(connectScreen(page)).toBeVisible();
}

export async function signOut(page: Page, workspace: string): Promise<void> {
  await openMenu(page, workspace);
  await page.getByRole("button", { name: "Log out" }).click();
  await expect(connectScreen(page)).toBeVisible();
}

/** Rotates the token in the account menu and returns the new one. */
export async function rotateToken(page: Page, workspace: string): Promise<string> {
  page.once("dialog", dialog => void dialog.accept());
  await openMenu(page, workspace);
  await page.getByText("Workspace usage and access").click();
  await page.getByRole("button", { name: "Rotate access token" }).click();
  const token = await page.locator(".account-dropdown code").innerText();
  await page.locator(".account-dropdown").getByRole("button", { name: "I have saved it" }).click();
  return token;
}

/** Everything the page has stored in this browser. */
export const browserStorage = (page: Page) => page.evaluate(() => ({
  local: Object.fromEntries(Object.entries(localStorage)) as Record<string, string>,
  session: Object.fromEntries(Object.entries(sessionStorage)) as Record<string, string>,
}));
