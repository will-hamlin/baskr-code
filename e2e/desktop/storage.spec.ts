import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { filesContaining, test } from "../support/desktop";
import {
  connectScreen, expect, expectWorkspace, goTo, rotateToken, signIn, signOut, submitToken, switchServer,
} from "../support/fixtures";

test("this computer has the keychain that its system should have", async ({ launch }) => {
  // The other tests check a different promise on each side, so be sure which one runs.
  expect(await (await launch()).hasKeychain()).toBe(process.platform !== "linux");
});

test("a remembered token is encrypted at rest and survives a restart", async ({ launch, userData, alpha }) => {
  const workspace = await alpha.createWorkspace("Encrypted lab");
  const first = await launch();
  await signIn(first.page, alpha, workspace, true);
  const keychain = await first.hasKeychain();
  await first.close();

  expect(filesContaining(userData, workspace.token)).toEqual([]);
  const tokenFile = path.join(userData, "tokens.json");
  if (keychain) expect(Object.values(JSON.parse(readFileSync(tokenFile, "utf8")))).toHaveLength(1);
  // Without a keychain the token was only ever in memory.
  else expect(existsSync(tokenFile)).toBe(false);

  const second = await launch();
  if (keychain) await expectWorkspace(second.page, alpha, workspace.name);
  else {
    // The server is remembered, and the person signs in again.
    await expect(second.page.getByLabel("Server URL or connection link")).toHaveValue(alpha.url);
    await signIn(second.page, alpha, workspace);
  }
});

test("a token that is not remembered is gone after a restart", async ({ launch, userData, alpha }) => {
  const workspace = await alpha.createWorkspace("Forgetful lab");
  const first = await launch();
  await signIn(first.page, alpha, workspace, false);
  await first.close();
  expect(filesContaining(userData, workspace.token)).toEqual([]);
  expect(existsSync(path.join(userData, "tokens.json"))).toBe(false);
  const second = await launch();
  await expect(connectScreen(second.page)).toBeVisible();
  await expect(second.page.getByRole("button", { name: "Use saved sign-in" })).toHaveCount(0);
});

test("a rotated token replaces the saved one", async ({ launch, userData, alpha }) => {
  const workspace = await alpha.createWorkspace("Rotating desktop");
  const first = await launch();
  await signIn(first.page, alpha, workspace, true);
  const keychain = await first.hasKeychain();
  const next = await rotateToken(first.page, workspace.name);
  expect(await alpha.statusOf(workspace.token)).toBe(401);
  await goTo(first.page, "lab-context", "Lab context");
  await first.close();
  expect(filesContaining(userData, next)).toEqual([]);

  const second = await launch();
  if (!keychain) await submitToken(second.page, alpha.url, next);
  await expectWorkspace(second.page, alpha, workspace.name);
});

test("switching servers keeps each token with its own server", async ({ launch, alpha, beta }) => {
  const onAlpha = await alpha.createWorkspace("Alpha desktop");
  const onBeta = await beta.createWorkspace("Beta desktop");
  await alpha.addContext(onAlpha, "Only on alpha");
  await beta.addContext(onBeta, "Only on beta");
  const client = await launch();
  const { page } = client;
  await signIn(page, alpha, onAlpha, true);
  await expect(page.getByRole("contentinfo")).toContainText(alpha.name);
  await switchServer(page, onAlpha.name);
  await signIn(page, beta, onBeta, true);
  await expect(page.getByRole("contentinfo")).toContainText(beta.name);
  await goTo(page, "lab-context", "Lab context");
  await expect(page.getByRole("heading", { name: "Only on beta" })).toBeVisible();
  await expect(page.getByText("Only on alpha")).toHaveCount(0);

  await switchServer(page, onBeta.name);
  await page.getByRole("group", { name: "Saved servers" }).getByRole("button", { name: alpha.name, exact: true }).click();
  await page.getByRole("button", { name: "Use saved sign-in" }).click();
  await expectWorkspace(page, alpha, onAlpha.name);
  await goTo(page, "lab-context", "Lab context");
  await expect(page.getByRole("heading", { name: "Only on alpha" })).toBeVisible();

  const sent = await client.sent();
  for (const [server, workspace] of [[alpha, onAlpha], [beta, onBeta]] as const)
    expect(sent.some(({ url, authorization }) => url.startsWith(`${server.url}/`) && authorization === `Bearer ${workspace.token}`), server.name).toBe(true);
  for (const { url, authorization } of sent) {
    const own = url.startsWith(`${alpha.url}/`) ? onAlpha : onBeta;
    expect(url.startsWith(`${alpha.url}/`) || url.startsWith(`${beta.url}/`), url).toBe(true);
    expect(["", `Bearer ${own.token}`], url).toContain(authorization);
  }

  // Even the page cannot read a token by naming another server's address.
  const read = (id: number, origin: string) => page.evaluate(async ([index, expected]) => {
    const { servers } = await window.baskrDesktop.getState();
    return window.baskrDesktop.getToken(servers[index as number].id, expected as string);
  }, [id, origin]);
  expect(await read(0, alpha.url)).toBe(onAlpha.token);
  expect(await read(0, beta.url)).toBeNull();
  expect(await read(1, alpha.url)).toBeNull();

  await signOut(page, onAlpha.name);
  expect(await read(0, alpha.url)).toBeNull();
  expect(await read(1, beta.url)).toBe(onBeta.token);
});

declare global {
  interface Window {
    baskrDesktop: {
      getState(): Promise<{ servers: { id: string; url: string }[] }>;
      getToken(serverId: string, origin: string): Promise<string | null>;
      apiRequest(request: Record<string, unknown>): Promise<{ status: number }>;
      openExternal(url: string): Promise<void>;
    };
  }
}
