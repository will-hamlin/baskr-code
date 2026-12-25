import { spawn } from "node:child_process";
import { electronArgs, electronPath, test } from "../support/desktop";
import { accountMenu, connectScreen, expect, expectWorkspace, redeem, serverField, signIn, submitToken, testConnection } from "../support/fixtures";
import { freePort } from "../support/process";

test("connects without CORS, through the main process only", async ({ launch, alpha }) => {
  const workspace = await alpha.createWorkspace("Desktop lab");
  const { page } = await launch();
  await testConnection(page, alpha.url);
  const card = page.getByRole("status", { name: "Server status" });
  await expect(card).toContainText("Alpha Lab Server");
  await expect(card).toContainText("Healthy");
  await signIn(page, alpha, workspace);
  await expect(page.getByRole("contentinfo")).toContainText(`Alpha Lab Server (${alpha.host})`);

  // The page itself cannot reach the server, or any other address.
  expect(new URL(page.url()).protocol).toBe("baskr-app:");
  expect(await page.evaluate(url => fetch(url).then(() => "answered", () => "blocked"), `${alpha.url}/api/health`)).toBe("blocked");
});

test("explains a server that is unreachable and a token that is wrong", async ({ launch, alpha }) => {
  const { page } = await launch();
  await testConnection(page, `http://127.0.0.1:${await freePort()}`);
  await expect(connectScreen(page).getByRole("alert")).toHaveText(/^Could not reach that server\./);
  await submitToken(page, alpha.url, "not-a-real-token");
  await expect(page.locator("#token-error")).toHaveText("That access token was not accepted.");
});

test("a baskr:// link that starts the client fills in the server and invite", async ({ launch, alpha }) => {
  const { code, connect_uri } = await alpha.createInvite();
  const client = await launch({ args: [connect_uri] });
  await expect(serverField(client.page)).toHaveValue(alpha.url);
  await expect(client.page.getByLabel("Invite code")).toHaveValue(code);
  // Opening a link sends nothing by itself.
  expect(await client.sent()).toEqual([]);
  const token = await redeem(client.page, "Linked lab");
  await expectWorkspace(client.page, alpha, "Linked lab");
  expect(await alpha.statusOf(token)).toBe(200);
});

test("a baskr:// link reaches the running client from a second process", async ({ launch, userData, alpha, beta }) => {
  const workspace = await alpha.createWorkspace("Already open");
  const { code, connect_uri } = await beta.createInvite();
  const { page } = await launch({ locked: true });
  await signIn(page, alpha, workspace);

  const open = async (link: string) => {
    // This is what the operating system does when someone clicks a link.
    const second = spawn(electronPath(), electronArgs(userData, link), { stdio: "ignore" });
    // The second process hands the link over and ends.
    await new Promise<void>((resolve, reject) => { second.once("exit", () => resolve()); second.once("error", reject); });
  };
  // Links that name no valid server are ignored.
  await open("baskr://connect?server=file%3A%2F%2F%2Fetc%2Fpasswd");
  await open("baskr://connect?server=https%3A%2F%2Fuser%3Apass%40evil.example");
  await expect(accountMenu(page, workspace.name)).toBeVisible();

  await open(connect_uri);
  await expect(serverField(page)).toHaveValue(beta.url);
  await expect(page.getByLabel("Invite code")).toHaveValue(code);
  // The open workspace is still signed in.
  await page.getByRole("link", { name: "Back to Already open" }).click();
  await expectWorkspace(page, alpha, workspace.name);
});
