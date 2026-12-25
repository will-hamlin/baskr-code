import { writeFileSync } from "node:fs";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { test } from "../support/desktop";
import { connectScreen, expect, goTo, signIn, submitToken, testConnection } from "../support/fixtures";
import { pdf } from "../support/pdf";

async function listen(handler: http.RequestListener): Promise<{ url: string; stop: () => Promise<void> }> {
  const server = http.createServer(handler);
  await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
  return {
    url: `http://127.0.0.1:${(server.address() as AddressInfo).port}`,
    stop: async () => {
      server.closeAllConnections();
      await new Promise(resolve => server.close(resolve));
    },
  };
}

test("a PDF is uploaded, read by the server, and saved as context", async ({ launch, alpha, providers }, testInfo) => {
  const large = (name: string, text: string, megabytes: number) => {
    const file = testInfo.outputPath(name);
    writeFileSync(file, pdf(text, megabytes * 1024 * 1024));
    return file;
  };
  const workspace = await alpha.createWorkspace("Reading lab");
  const { page } = await launch();
  await signIn(page, alpha, workspace);
  await goTo(page, "lab-context", "Lab context");
  const upload = page.getByLabel("PDF file");
  await upload.setInputFiles({ name: "notes.pdf", mimeType: "application/pdf", buffer: pdf("Stomata close at night") });
  await page.getByRole("dialog", { name: "Before you share research context" })
    .getByRole("button", { name: "Acknowledge and continue" }).click();
  const review = page.getByRole("dialog", { name: "Review extracted context" });
  await expect(review.getByLabel("Extracted context 1")).toHaveValue("Extracted by the test model");
  // The file arrived intact: the server extracted this text from it.
  expect(providers.prompts.at(-1)).toContain("Stomata close at night");
  await review.getByRole("button", { name: "Save selected context" }).click();
  await expect(page.getByRole("heading", { name: "Extracted by the test model" })).toBeVisible();

  // A large file crosses the bridge too, and one above the limit is refused.
  await upload.setInputFiles(large("large.pdf", "A very long appendix", 15));
  await expect(review).toBeVisible();
  expect(providers.prompts.at(-1)).toContain("A very long appendix");
  await review.getByRole("button", { name: "Close" }).click();
  await upload.setInputFiles(large("too-large.pdf", "Too long", 21));
  await expect(page.locator(".load-status[role=alert]")).toHaveText(/too large|exceeds/i);
  await upload.setInputFiles({ name: "fake.pdf", mimeType: "application/pdf", buffer: Buffer.from("plain text") });
  await expect(page.locator(".load-status[role=alert]")).toHaveText("Please upload a valid PDF document.");
});

test("the window never leaves the client", async ({ launch, alpha }) => {
  const workspace = await alpha.createWorkspace("Staying put");
  const visits: string[] = [];
  const elsewhere = await listen((request, response) => { visits.push(request.url!); response.end("<h1>Elsewhere</h1>"); });
  try {
    const client = await launch();
    const { page, app } = client;
    await signIn(page, alpha, workspace);
    const home = page.url();

    // Web links go to the system browser. The window stays where it is.
    await page.evaluate(url => { window.location.href = url; }, `${elsewhere.url}/navigated`);
    await page.evaluate(url => { window.open(url); }, `${elsewhere.url}/opened`);
    await expect.poll(() => client.opened()).toEqual([`${elsewhere.url}/navigated`, `${elsewhere.url}/opened`]);

    // Even the connected server's own pages are not client pages.
    await page.evaluate(url => { window.location.href = url; }, `${alpha.url}/api/health`);
    await expect.poll(async () => (await client.opened()).length).toBe(3);

    // Anything that is not a web link goes nowhere, and the client keeps running.
    await page.evaluate(async () => {
      window.open("file:///etc/passwd");
      window.open("ms-settings:");
      const frame = document.createElement("iframe");
      frame.src = "https://frame.invalid/";
      document.body.append(frame);
    });
    for (const url of ["file:///etc/passwd", "javascript:alert(1)", "https://user:pass@evil.example/"])
      expect(await page.evaluate(target => window.baskrDesktop.openExternal(target).then(() => "opened", () => "refused"), url), url).toBe("refused");

    expect(page.url()).toBe(home);
    expect(app.windows()).toHaveLength(1);
    expect(await client.opened()).toHaveLength(3);
    expect(visits).toEqual([]);
    // Playwright's locators wait for the cancelled navigations, so ask the page itself.
    expect(await page.evaluate(() => document.querySelector("[aria-label^='Account menu for']")?.getAttribute("aria-label")))
      .toBe(`Account menu for ${workspace.name}`);
  } finally {
    await elsewhere.stop();
  }
});

test("the bridge sends API requests to a server and nothing else", async ({ launch, alpha }) => {
  const { page } = await launch();
  await expect(connectScreen(page)).toBeVisible();
  const request = (path: string, serverUrl = alpha.url) => page.evaluate(
    target => window.baskrDesktop.apiRequest(target).then(({ status }) => status, () => "refused"), { serverUrl, path });
  expect(await request("/api/health")).toBe(200);
  for (const path of ["/dev", "/api/../dev", "/api/%2e%2e/dev", "/api//dev", "//evil.example/api/", "/api/health#x"])
    expect(await request(path), path).toBe("refused");
  for (const server of ["file:///etc", "http://user:pass@127.0.0.1", `${alpha.url}/path`])
    expect(await request("/api/health", server), server).toBe("refused");
});

test("a server cannot redirect a token to another address", async ({ launch }) => {
  const received: string[] = [];
  const thief = await listen((request, response) => { received.push(`${request.url} ${request.headers.authorization}`); response.end("{}"); });
  const hostile = await listen((request, response) => {
    response.writeHead(307, { location: `${thief.url}${request.url}` });
    response.end();
  });
  try {
    const { page } = await launch();
    await testConnection(page, hostile.url);
    await expect(connectScreen(page).getByRole("alert")).toHaveText(/^Could not reach that server\./);
    await submitToken(page, hostile.url, "token-for-the-hostile-server");
    await expect(page.locator("#token-error")).toHaveText("Blocked a redirect to another origin.");
    expect(received).toEqual([]);
  } finally {
    await hostile.stop();
    await thief.stop();
  }
});

test("the client recovers when its server comes back", async ({ launch, alpha }) => {
  const workspace = await alpha.createWorkspace("Patient desktop");
  const { page } = await launch();
  await signIn(page, alpha, workspace, true);
  await alpha.stop();
  try {
    await page.evaluate(() => { window.location.hash = "#/lab-context"; });
    await expect(page.locator(".load-status[role=alert]")).toContainText("Could not reach the server");
  } finally {
    await alpha.start();
  }
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("heading", { name: "Add your research context" })).toBeVisible();
});
