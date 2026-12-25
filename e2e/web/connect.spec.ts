import { accountMenu, connectScreen, expect, serverField, submitToken, test, testConnection } from "../support/fixtures";
import { freePort } from "../support/process";

test("Test connection describes the server and sends no credential", async ({ page, web, alpha }) => {
  const requests: string[] = [];
  page.on("request", request => {
    if (request.url().startsWith(alpha.url)) requests.push(`${request.method()} ${request.url().slice(alpha.url.length)} ${request.headers().authorization ?? "-"}`);
  });
  await page.goto(`${web.origin}/#/connect`);
  // Choosing a server clears the token, so enter it last.
  await serverField(page).fill(alpha.url);
  await page.getByLabel("Access token").fill(alpha.operator.token);
  await page.getByRole("button", { name: "Test connection" }).click();

  const card = page.getByRole("status", { name: "Server status" });
  await expect(card.getByRole("heading", { name: "Alpha Lab Server" })).toBeVisible();
  await expect(card).toContainText(alpha.host);
  await expect(card).toContainText("ollama");
  await expect(card).toContainText("anthropic, claude-haiku-4-5");
  await expect(card).toContainText("Healthy");
  await expect(page.getByLabel("Access token")).toHaveValue(alpha.operator.token);
  expect(requests.sort()).toEqual(["GET /api/health -", "GET /api/server/info -"]);
});

test("Test connection explains an address without a baskr server", async ({ page, web, unlisted }) => {
  await page.goto(`${web.origin}/#/connect`);
  await testConnection(page, `http://127.0.0.1:${await freePort()}`);
  await expect(connectScreen(page).getByRole("alert")).toHaveText(/^Could not reach that server\./);

  // The page's own site answers, but it is a web client and not a server.
  await testConnection(page, "");
  await expect(connectScreen(page).getByRole("alert")).toHaveText("That address did not respond like a baskr server.");

  await testConnection(page, `${unlisted.origin}/path`);
  await expect(connectScreen(page).getByRole("alert")).toHaveText("Enter only the server address, without a path.");
});

test("a server refuses a web client whose origin it does not list", async ({ page, unlisted, alpha }) => {
  await page.goto(`${unlisted.origin}/#/connect`);
  await testConnection(page, alpha.url);
  await expect(connectScreen(page).getByRole("alert")).toHaveText(/^Could not reach that server\./);

  // A valid token does not help, because the browser never hands over the answer.
  await submitToken(page, alpha.url, alpha.operator.token);
  await expect(page.locator("#token-error")).toHaveText("Could not reach the server. Check the address and your connection.");
  await expect(accountMenu(page, alpha.operator.name)).toHaveCount(0);
  expect(await page.evaluate(() => JSON.stringify({ ...localStorage, ...sessionStorage }))).not.toContain(alpha.operator.token);
});

test("CORS answers list the allowed origin only, without credentials", async ({ web, unlisted, alpha }) => {
  const preflight = (origin: string) => alpha.request("/api/context/text", {
    method: "OPTIONS",
    headers: { Origin: origin, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "authorization,content-type" },
  });
  const allowed = await preflight(web.origin);
  expect(allowed.status).toBe(200);
  expect(allowed.headers.get("access-control-allow-origin")).toBe(web.origin);
  expect(allowed.headers.get("access-control-allow-credentials")).toBeNull();

  for (const origin of [unlisted.origin, web.origin.replace("127.0.0.1", "localhost"), `${web.origin}0`, "null"]) {
    const refused = await preflight(origin);
    expect(refused.status, origin).toBe(400);
    expect(refused.headers.get("access-control-allow-origin"), origin).toBeNull();
    const answered = await alpha.request("/api/health", { headers: { Origin: origin } });
    expect(answered.headers.get("access-control-allow-origin"), origin).toBeNull();
  }
});

test("a connection link only fills in the form until the person continues", async ({ page, web, alpha }) => {
  const contacted: string[] = [];
  page.on("request", request => { if (request.url().startsWith(alpha.url)) contacted.push(request.url()); });
  const { code, connect_uri } = await alpha.createInvite();
  expect(connect_uri).toBe(`baskr://connect?server=${encodeURIComponent(alpha.url)}&invite=${code}`);

  // The web client accepts the same query as a page address...
  await page.goto(`${web.origin}/${connect_uri.replace("baskr://", "#/")}`);
  await expect(serverField(page)).toHaveValue(alpha.url);
  await expect(page.getByLabel("Invite code")).toHaveValue(code);

  // ...and the link itself in the server field.
  await page.goto(`${web.origin}/#/signin`);
  await serverField(page).fill(connect_uri);
  await expect(serverField(page)).toHaveValue(alpha.url);
  await expect(page.getByLabel("Invite code")).toHaveValue(code);
  expect(contacted).toEqual([]);
});
