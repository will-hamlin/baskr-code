import {
  accountMenu, browserStorage, connectScreen, expect, expectWorkspace, goTo, signIn, submitToken, test,
} from "../support/fixtures";

test("two workspaces on one server never see each other", async ({ browser, page, web, alpha }) => {
  const first = await alpha.createWorkspace("First tenant");
  const second = await alpha.createWorkspace("Second tenant");
  await page.goto(`${web.origin}/#/connect`);
  await signIn(page, alpha, first);

  // Context added in the page, including the disclosure that comes first.
  const question = "Which genes control petal colour?";
  await goTo(page, "lab-context", "Lab context");
  await page.getByRole("button", { name: "Add context" }).click();
  await page.getByLabel("Research context", { exact: true }).fill(question);
  await page.getByRole("button", { name: "Save context" }).click();
  const disclosure = page.getByRole("dialog", { name: "Before you share research context" });
  await expect(disclosure).toContainText("ollama");
  await disclosure.getByRole("button", { name: "Acknowledge and continue" }).click();
  await expect(page.getByRole("heading", { name: question })).toBeVisible();
  const paper = await alpha.flagPaper(first, "Anthocyanin regulation in petunia");
  await goTo(page, "", "Flagged publications");
  await expect(page.getByText("Anthocyanin regulation in petunia").first()).toBeVisible();

  const other = await browser.newContext();
  try {
    const otherPage = await other.newPage();
    await otherPage.goto(`${web.origin}/#/connect`);
    await signIn(otherPage, alpha, second);
    await expect(otherPage.getByRole("heading", { name: "No flagged publications yet" })).toBeVisible();
    await goTo(otherPage, "lab-context", "Lab context");
    await expect(otherPage.getByRole("heading", { name: "Add your research context" })).toBeVisible();
    await expect(otherPage.getByText(question)).toHaveCount(0);
  } finally {
    await other.close();
  }

  const saved = await alpha.flagPaper(first, "Anthocyanin transport in snapdragon");
  expect((await alpha.request(`/api/papers/${saved}/save`, { token: first.token, method: "POST" })).status).toBe(200);

  // Knowing an identifier is not enough either.
  const { items } = await (await alpha.request("/api/context", { token: first.token })).json() as { items: { id: string }[] };
  const item = items[0].id;
  await alpha.request("/api/workspace/disclosure", { token: second.token, method: "POST" });
  for (const [method, route, json] of [
    ["PUT", `/api/context/${item}`, { text: "taken over", type: "note" }],
    ["DELETE", `/api/context/${item}`, undefined],
    ["GET", `/api/context/${item}/evidence`, undefined],
    ["POST", `/api/context/${item}/backfill`, undefined],
    ["POST", `/api/papers/${paper}/save`, undefined],
    ["GET", `/api/papers/${paper}/note`, undefined],
    ["PUT", `/api/papers/${paper}/note`, { note: "taken over" }],
  ] as const) {
    const response = await alpha.request(route, { token: second.token, method, json });
    expect(response.status, `${method} ${route}`).toBe(404);
  }
  for (const route of ["/api/context", "/api/papers/flagged", "/api/papers/archive", "/api/profile"]) {
    const response = await alpha.request(route, { token: second.token });
    expect(response.status, route).toBe(200);
    const body = await response.text();
    // The owner's answer has the text, so its absence here means something.
    const own = await alpha.request(route, { token: first.token });
    expect(own.status, route).toBe(200);
    expect(await own.text(), route).toMatch(route === "/api/papers/archive" ? /snapdragon/ : /petal|Anthocyanin/);
    expect(body, route).not.toContain("petal");
    expect(body, route).not.toContain("Anthocyanin");
  }
  expect((await alpha.sql("SELECT text FROM context_items WHERE id = $1", item))).toEqual([{ text: question }]);
});

test("deleting a workspace erases it, signs out, and spares the others", async ({ page, web, alpha }) => {
  const doomed = await alpha.createWorkspace("Doomed lab");
  const neighbour = await alpha.createWorkspace("Neighbour lab");
  await alpha.addContext(doomed, "What is forgotten?");
  await alpha.flagPaper(doomed, "A paper to forget");
  await alpha.addContext(neighbour, "What remains?");

  await page.goto(`${web.origin}/#/connect`);
  await signIn(page, alpha, doomed, true);
  await goTo(page, "account", "Account settings");
  await page.getByRole("button", { name: "Delete my workspace" }).click();
  const confirm = page.getByRole("button", { name: "Permanently delete workspace" });
  await page.getByLabel("Type Doomed lab to confirm irreversible deletion").fill("doomed lab");
  await expect(confirm).toBeDisabled();
  await page.getByLabel("Type Doomed lab to confirm irreversible deletion").fill("Doomed lab");
  await confirm.click();

  await expect(connectScreen(page)).toBeVisible();
  expect(JSON.stringify(await browserStorage(page))).not.toContain(doomed.token);
  await submitToken(page, alpha.url, doomed.token);
  await expect(page.locator("#token-error")).toHaveText("That access token was not accepted.");
  await expect(accountMenu(page, doomed.name)).toHaveCount(0);

  for (const table of ["tenants WHERE id", "context_items WHERE tenant_id", "flagged_papers WHERE tenant_id"])
    expect(await alpha.sql(`SELECT 1 FROM ${table} = $1`, doomed.id), table).toEqual([]);
  await signIn(page, alpha, neighbour);
  await expectWorkspace(page, alpha, neighbour.name);
  await goTo(page, "lab-context", "Lab context");
  await expect(page.getByRole("heading", { name: "What remains?" })).toBeVisible();
});
