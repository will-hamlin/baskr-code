import type { Page } from "@playwright/test";
import {
  expect, expectWorkspace, goTo, redeem, serverField, signIn, test, type Backend,
} from "../support/fixtures";

async function tryInvite(page: Page, origin: string, server: Backend, code: string): Promise<void> {
  await page.goto(`${origin}/#/signin`);
  await serverField(page).fill(server.url);
  await page.getByRole("button", { name: "Have an invite code?" }).click();
  await page.getByLabel("Invite code").fill(code);
  await page.getByLabel("Workspace name").fill("Refused workspace");
  await page.getByRole("button", { name: "Redeem invite" }).click();
}

const refused = (page: Page) => expect(page.locator("#token-error")).toHaveText("This invite cannot be redeemed.");

const refusedWorkspaces = async (server: Backend) =>
  (await server.sql("SELECT id FROM tenants WHERE name = 'Refused workspace'")).length;

test("an operator creates an invite, and it opens one new workspace", async ({ browser, page, web, alpha }) => {
  await page.goto(`${web.origin}/#/connect`);
  await signIn(page, alpha, alpha.operator);
  await goTo(page, "team", "Team & access");
  await page.getByLabel("Note").fill("For the Rivera lab");
  await page.getByRole("button", { name: "Create invite" }).click();
  const created = page.locator(".invite-created code");
  await expect(created).toHaveCount(2);
  const [code, link] = await created.allInnerTexts();
  expect(code).toMatch(/\S/);
  expect(link).toBe(`baskr://connect?server=${encodeURIComponent(alpha.url)}&invite=${code}`);
  await expect(page.getByText("so it only works on the computer that runs the server")).toBeVisible();
  const row = page.getByRole("list", { name: "Invites" }).getByRole("listitem").filter({ hasText: "For the Rivera lab" });
  await expect(row).toContainText("0 / 1 uses");
  await expect(row).toContainText("Active");
  // Only the hash is stored.
  expect(JSON.stringify(await alpha.sql("SELECT * FROM workspace_invites"))).not.toContain(code);

  const guest = await browser.newContext();
  try {
    const guestPage = await guest.newPage();
    await guestPage.goto(`${web.origin}/${link.replace("baskr://", "#/")}`);
    const token = await redeem(guestPage, "Rivera lab");
    await expectWorkspace(guestPage, alpha, "Rivera lab");
    expect(guestPage.url()).toBe(`${web.origin}/#/`);
    expect(await alpha.statusOf(token)).toBe(200);

    // A member is not an operator, in the page or behind it.
    await goTo(guestPage, "team", "Team & access");
    await expect(guestPage.getByRole("heading", { name: "Invites & client connection links" })).toHaveCount(0);
    for (const [method, route] of [["GET", "/api/operator/invites"], ["POST", "/api/operator/invites"], ["POST", "/api/operator/invites/1/revoke"]])
      expect((await alpha.request(route, { token, method, json: method === "POST" ? {} : undefined })).status, route).toBe(403);
  } finally {
    await guest.close();
  }

  await page.reload();
  await expect(row).toContainText("1 / 1 uses");
  await expect(row).toContainText("Exhausted");
  await expect(row.getByRole("button", { name: /^Revoke/ })).toHaveCount(0);
});

test("a used invite cannot be redeemed again", async ({ page, web, alpha }) => {
  const { code } = await alpha.createInvite();
  const first = await alpha.request("/api/invites/redeem", { json: { code, workspace_name: "First" } });
  expect(first.status).toBe(200);
  await tryInvite(page, web.origin, alpha, code);
  await refused(page);
  expect(await refusedWorkspaces(alpha)).toBe(0);
});

test("an invite that the operator revokes stops working", async ({ browser, page, web, alpha }) => {
  const { code } = await alpha.createInvite({ note: "To be revoked" });
  await page.goto(`${web.origin}/#/connect`);
  await signIn(page, alpha, alpha.operator);
  await goTo(page, "team", "Team & access");
  await page.getByRole("button", { name: "Revoke To be revoked" }).click();
  await expect(page.getByRole("listitem").filter({ hasText: "To be revoked" })).toContainText("Revoked");

  const guest = await browser.newContext();
  try {
    const guestPage = await guest.newPage();
    await tryInvite(guestPage, web.origin, alpha, code);
    await refused(guestPage);
  } finally {
    await guest.close();
  }
  expect(await refusedWorkspaces(alpha)).toBe(0);
});

test("an expired invite stops working", async ({ page, web, alpha }) => {
  const { id, code } = await alpha.createInvite();
  await alpha.sql("UPDATE workspace_invites SET expires_at = now() - interval '1 second' WHERE id = $1", id);
  await tryInvite(page, web.origin, alpha, code);
  await refused(page);
  expect(await refusedWorkspaces(alpha)).toBe(0);
  const { invites } = await (await alpha.request("/api/operator/invites", { token: alpha.operator.token })).json() as
    { invites: { id: number; active: boolean }[] };
  expect(invites.find(invite => invite.id === id)?.active).toBe(false);
});

test("an invite for one server means nothing to another", async ({ page, web, alpha, beta }) => {
  const { code } = await alpha.createInvite();
  await tryInvite(page, web.origin, beta, code);
  await refused(page);
  expect(await refusedWorkspaces(beta)).toBe(0);
});

test("simultaneous redemptions of a single-use invite create one workspace", async ({ alpha }) => {
  const { id, code } = await alpha.createInvite();
  const statuses = await Promise.all(Array.from({ length: 8 }, async () =>
    (await alpha.request("/api/invites/redeem", { json: { code, workspace_name: "Racing workspace" } })).status));
  expect(statuses.sort()).toEqual([200, ...Array(7).fill(400)]);
  expect(await alpha.sql("SELECT uses FROM workspace_invites WHERE id = $1", id)).toEqual([{ uses: 1 }]);
  expect(await alpha.sql("SELECT name FROM tenants WHERE name = 'Racing workspace'")).toHaveLength(1);
});

test("guessing invite codes is rate limited", async ({ page, web, beta }) => {
  await beta.restart({ RATE_LIMIT_ENABLED: "true" });
  try {
    await tryInvite(page, web.origin, beta, "wrong-code");
    await refused(page);
    for (let attempt = 0; attempt < 4; attempt++)
      expect((await beta.request("/api/invites/redeem", { json: { code: "wrong", workspace_name: "x" } })).status).toBe(400);
    await page.getByRole("button", { name: "Redeem invite" }).click();
    await expect(page.locator("#token-error")).toHaveText("Too many attempts. Try again later.");
  } finally {
    await beta.restart();
  }
});
