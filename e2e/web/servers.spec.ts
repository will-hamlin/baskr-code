import type { Page } from "@playwright/test";
import {
  browserStorage, connectScreen, expect, expectWorkspace, goTo, rotateToken, serverField, signIn, signOut, switchServer, test, testConnection,
  type Backend,
} from "../support/fixtures";

/** Records what this page sends to each server. */
function record(page: Page, servers: Backend[]) {
  const sent = new Map<Backend, string[]>(servers.map(server => [server, []]));
  page.on("request", request => {
    for (const server of servers)
      if (new URL(request.url()).origin === server.url)
        sent.get(server)!.push(`${request.url()} ${JSON.stringify(request.headers())} ${request.postData() ?? ""}`);
  });
  return (server: Backend) => sent.get(server)!.join("\n");
}

test("two servers share a browser without sharing credentials or data", async ({ page, web, alpha, beta }) => {
  const onAlpha = await alpha.createWorkspace("Plant lab");
  const onBeta = await beta.createWorkspace("Protein lab");
  await alpha.addContext(onAlpha, "How do roots sense drought?");
  await beta.addContext(onBeta, "How do chaperones refold proteins?");
  const sentTo = record(page, [alpha, beta]);

  await page.goto(`${web.origin}/#/connect`);
  await testConnection(page, alpha.url);
  await expect(page.getByRole("status", { name: "Server status" })).toContainText("Alpha Lab Server");
  await signIn(page, alpha, onAlpha, true);
  await expect(page.getByRole("contentinfo")).toContainText(`Alpha Lab Server (${alpha.host})`);
  await goTo(page, "lab-context", "Lab context");
  await expect(page.getByRole("heading", { name: "How do roots sense drought?" })).toBeVisible();

  await switchServer(page, onAlpha.name);
  await testConnection(page, beta.url);
  await expect(page.getByRole("status", { name: "Server status" })).toContainText("Beta Lab Server");
  await signIn(page, beta, onBeta, true);
  await goTo(page, "lab-context", "Lab context");
  await expect(page.getByRole("heading", { name: "How do chaperones refold proteins?" })).toBeVisible();
  await expect(page.getByText("How do roots sense drought?")).toHaveCount(0);

  // Back to the first server with the sign-in that this browser kept.
  await switchServer(page, onBeta.name);
  await page.getByRole("group", { name: "Saved servers" }).getByRole("button", { name: "Alpha Lab Server", exact: true }).click();
  await page.getByRole("button", { name: "Use saved sign-in" }).click();
  await expectWorkspace(page, alpha, onAlpha.name);
  await goTo(page, "lab-context", "Lab context");
  await expect(page.getByRole("heading", { name: "How do roots sense drought?" })).toBeVisible();
  await expect(page.getByText("How do chaperones refold proteins?")).toHaveCount(0);

  // Rotation on one server leaves the other alone.
  const rotated = await rotateToken(page, onAlpha.name);
  expect(await beta.statusOf(onBeta.token)).toBe(200);
  const { local } = await browserStorage(page);
  expect(local[`baskr:auth-token:${alpha.url}`]).toBe(rotated);
  expect(local[`baskr:auth-token:${beta.url}`]).toBe(onBeta.token);

  expect(sentTo(alpha)).toContain(onAlpha.token);
  expect(sentTo(beta)).toContain(onBeta.token);
  for (const secret of [onBeta.token, onBeta.id, onBeta.name, "chaperones"]) expect(sentTo(alpha)).not.toContain(secret);
  for (const secret of [onAlpha.token, rotated, onAlpha.id, onAlpha.name, "drought"]) expect(sentTo(beta)).not.toContain(secret);

  // A token is not valid anywhere else, and no server writes one to its log.
  expect(await alpha.statusOf(onBeta.token)).toBe(401);
  expect(await beta.statusOf(rotated)).toBe(401);
  for (const token of [onAlpha.token, rotated, onBeta.token]) {
    expect(alpha.log()).not.toContain(token);
    expect(beta.log()).not.toContain(token);
  }
});

test("what was typed for one server is cleared when another is chosen", async ({ page, web, alpha, beta }) => {
  await page.goto(`${web.origin}/#/connect`);
  await serverField(page).fill(alpha.url);
  await page.getByLabel("Access token").fill("typed-for-alpha");
  await serverField(page).fill(beta.url);
  await expect(page.getByLabel("Access token")).toHaveValue("");

  await page.getByRole("button", { name: "Have an invite code?" }).click();
  await page.getByLabel("Invite code").fill("invite-for-beta");
  await serverField(page).fill(alpha.url);
  await expect(page.getByLabel("Access token")).toHaveValue("");
  await page.getByRole("button", { name: "Have an invite code?" }).click();
  await expect(page.getByLabel("Invite code")).toHaveValue("");
});

test("signing out of one server or removing it keeps the other", async ({ page, web, alpha, beta }) => {
  const onAlpha = await alpha.createWorkspace("Kept");
  const onBeta = await beta.createWorkspace("Removed");
  await page.goto(`${web.origin}/#/connect`);
  await signIn(page, alpha, onAlpha, true);
  await expect(page.getByRole("contentinfo")).toContainText(alpha.name);
  await switchServer(page, onAlpha.name);
  await signIn(page, beta, onBeta, true);
  await expect(page.getByRole("contentinfo")).toContainText(beta.name);
  await signOut(page, onBeta.name);
  let stored = await browserStorage(page);
  expect(JSON.stringify(stored)).not.toContain(onBeta.token);
  expect(stored.local[`baskr:auth-token:${alpha.url}`]).toBe(onAlpha.token);

  // Saved under the names the servers gave, though neither was tested.
  const servers = page.getByRole("group", { name: "Saved servers" });
  page.once("dialog", dialog => void dialog.accept());
  await servers.getByRole("button", { name: `Remove ${beta.name}` }).click();
  await expect(servers.getByRole("button", { name: beta.name, exact: true })).toHaveCount(0);
  stored = await browserStorage(page);
  expect(JSON.stringify(stored)).not.toContain(beta.url);

  await servers.getByRole("button", { name: alpha.name, exact: true }).click();
  await page.getByRole("button", { name: "Use saved sign-in" }).click();
  await expectWorkspace(page, alpha, onAlpha.name);
});

test("opening a link to another server keeps the current sign-in until it changes", async ({ page, web, alpha, beta }) => {
  const workspace = await alpha.createWorkspace("Staying");
  const { connect_uri } = await beta.createInvite();
  await page.goto(`${web.origin}/#/connect`);
  await signIn(page, alpha, workspace);
  await page.evaluate(hash => { window.location.hash = hash; }, connect_uri.replace("baskr://", "#/"));
  await expect(connectScreen(page)).toBeVisible();
  await expect(serverField(page)).toHaveValue(beta.url);
  await page.getByRole("link", { name: "Back to Staying" }).click();
  await expectWorkspace(page, alpha, workspace.name);
});
