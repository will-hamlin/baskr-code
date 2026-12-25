import { browserStorage, connectScreen, expect, expectWorkspace, goTo, signIn, test, testConnection } from "../support/fixtures";

test("a sign-in survives its server going down and coming back", async ({ page, web, alpha }) => {
  const workspace = await alpha.createWorkspace("Patient lab");
  await alpha.addContext(workspace, "Does this survive a restart?");
  await page.goto(`${web.origin}/#/connect`);
  await signIn(page, alpha, workspace);

  await alpha.stop();
  try {
    // An open page reports the failure but does not sign out.
    await page.evaluate(() => { window.location.hash = "#/lab-context"; });
    await expect(page.locator(".load-status[role=alert]")).toBeVisible();
    await expectWorkspace(page, alpha, workspace.name);

    await page.reload();
    await expect(page.getByRole("heading", { name: "Cannot reach the baskr backend" })).toBeVisible();
    await expect(page.locator(".auth-card")).toContainText(alpha.host);
    await page.getByRole("button", { name: "Retry" }).click();
    await expect(page.getByRole("heading", { name: "Cannot reach the baskr backend" })).toBeVisible();
    expect((await browserStorage(page)).session[`baskr:auth-token:${alpha.url}`]).toBe(workspace.token);
  } finally {
    await alpha.start();
  }

  await page.getByRole("button", { name: "Retry" }).click();
  await expectWorkspace(page, alpha, workspace.name);
  await goTo(page, "lab-context", "Lab context");
  await expect(page.getByRole("heading", { name: "Does this survive a restart?" })).toBeVisible();
});

test("another server can be used while one is down", async ({ page, web, alpha, beta }) => {
  const onAlpha = await alpha.createWorkspace("Offline lab");
  const onBeta = await beta.createWorkspace("Online lab");
  await page.goto(`${web.origin}/#/connect`);
  await signIn(page, alpha, onAlpha, true);
  await alpha.stop();
  try {
    await page.reload();
    await page.getByRole("button", { name: "Connect to another server" }).click();
    await testConnection(page, alpha.url);
    await expect(connectScreen(page).getByRole("alert")).toHaveText(/^Could not reach that server\./);
    await signIn(page, beta, onBeta);
    expect((await browserStorage(page)).local[`baskr:auth-token:${alpha.url}`]).toBe(onAlpha.token);
  } finally {
    await alpha.start();
  }
});

test("an open page keeps working after its server restarts", async ({ page, web, alpha }) => {
  const workspace = await alpha.createWorkspace("Rebooting");
  await page.goto(`${web.origin}/#/connect`);
  await signIn(page, alpha, workspace);
  await alpha.restart();
  await goTo(page, "lab-context", "Lab context");
  await expect(page.getByRole("heading", { name: "Add your research context" })).toBeVisible();
});
