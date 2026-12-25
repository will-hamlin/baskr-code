import {
  accountMenu, browserStorage, connectScreen, expect, expectWorkspace, goTo, rotateToken, signIn, signOut, submitToken, test,
} from "../support/fixtures";

test("a token opens its workspace and lasts as long as the tab", async ({ context, page, web, alpha }) => {
  const workspace = await alpha.createWorkspace("Tab only");
  await page.goto(`${web.origin}/#/connect`);
  await signIn(page, alpha, workspace);
  await page.reload();
  await expectWorkspace(page, alpha, workspace.name);
  const stored = await browserStorage(page);
  expect(JSON.stringify(stored.local)).not.toContain(workspace.token);
  expect(stored.session[`baskr:auth-token:${alpha.url}`]).toBe(workspace.token);

  const otherTab = await context.newPage();
  await otherTab.goto(`${web.origin}/#/connect`);
  await expect(connectScreen(otherTab)).toBeVisible();
  await expect(accountMenu(otherTab, workspace.name)).toHaveCount(0);
});

test("a remembered token opens the workspace in a new tab", async ({ context, page, web, alpha }) => {
  const workspace = await alpha.createWorkspace("Remembered");
  await page.goto(`${web.origin}/#/connect`);
  await signIn(page, alpha, workspace, true);
  await page.close();
  const next = await context.newPage();
  await next.goto(`${web.origin}/`);
  await expectWorkspace(next, alpha, workspace.name);
});

test("a wrong token is refused and nothing is saved", async ({ page, web, alpha }) => {
  await page.goto(`${web.origin}/#/connect`);
  await submitToken(page, alpha.url, "not-a-real-token", true);
  await expect(page.locator("#token-error")).toHaveText("That access token was not accepted.");
  const { local, session } = await browserStorage(page);
  expect(session).toEqual({});
  // Only a digest stays, so that other tabs can drop a rejected token as well.
  expect(Object.keys(local)).toEqual(["baskr:revoked-rotations"]);
  expect(local["baskr:revoked-rotations"]).not.toContain("not-a-real-token");
  await page.reload();
  await expect(connectScreen(page)).toBeVisible();
});

test("rotation replaces the token here and signs out other browsers", async ({ browser, page, web, alpha }) => {
  const workspace = await alpha.createWorkspace("Rotating");
  await page.goto(`${web.origin}/#/connect`);
  await signIn(page, alpha, workspace, true);
  const other = await browser.newContext();
  try {
    const otherPage = await other.newPage();
    await otherPage.goto(`${web.origin}/#/connect`);
    await signIn(otherPage, alpha, workspace, true);

    const next = await rotateToken(page, workspace.name);
    expect(next).not.toBe(workspace.token);
    expect(await alpha.statusOf(workspace.token)).toBe(401);
    expect(await alpha.statusOf(next)).toBe(200);

    // This browser carries on, now and after a reload, with the new token only.
    await goTo(page, "lab-context", "Lab context");
    await page.reload();
    await expectWorkspace(page, alpha, workspace.name);
    const stored = await browserStorage(page);
    expect(stored.local[`baskr:auth-token:${alpha.url}`]).toBe(next);
    expect(JSON.stringify(stored)).not.toContain(workspace.token);

    // The other browser finds out with its next request.
    await otherPage.evaluate(() => { window.location.hash = "#/lab-context"; });
    await expect(connectScreen(otherPage)).toBeVisible();
    expect(JSON.stringify(await browserStorage(otherPage))).not.toContain(workspace.token);
  } finally {
    await other.close();
  }
});

test("signing out removes the token from this browser", async ({ page, web, alpha }) => {
  const workspace = await alpha.createWorkspace("Leaving");
  await page.goto(`${web.origin}/#/connect`);
  await signIn(page, alpha, workspace, true);
  await signOut(page, workspace.name);
  expect(JSON.stringify(await browserStorage(page))).not.toContain(workspace.token);
  await page.reload();
  await expect(connectScreen(page)).toBeVisible();
  await expect(page.getByRole("button", { name: "Use saved sign-in" })).toHaveCount(0);
  // Signing out is local. The workspace and its token are still there.
  expect(await alpha.statusOf(workspace.token)).toBe(200);
});
