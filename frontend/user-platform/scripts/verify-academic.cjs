// Browser contract checks with controlled API fixtures. No live account/data writes.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const output =
  process.env.BASKR_BROWSER_OUTPUT ||
  path.join(require("node:os").tmpdir(), "baskr-academic-review");
fs.mkdirSync(output, { recursive: true });
(async () => {
  const browser = await chromium.launch({
    headless: true,
    executablePath: process.env.BASKR_BROWSER_EXECUTABLE,
  });
  const page = await browser.newPage({
    viewport: { width: 1569, height: 1000 },
  });
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  let emptyFeed = false;
  let saved = new Set(["p2"]);
  const notes = {};
  let contexts = [
    {
      id: "c1",
      type: "question",
      text: "Which microbial signals affect neural inflammation?",
      created_at: "2026-09-01T00:00:00Z",
    },
  ];
  let preferences = {
    vector_threshold: 0.35,
    label_filter: ["ANSWERS", "EXTENDS", "CONTRADICTS", "BACKGROUND"],
    discard_labels: ["BACKGROUND"],
  };
  const papers = [
    {
      id: "p1",
      title:
        "Microbial metabolites reshape inflammatory responses in neural tissue",
      authors: ["M. Chen", "A. Patel"],
      source: "pubmed",
      label: "CONTRADICTS",
      reason:
        "The response varies by age and concentration, challenging the current working assumption.",
      top_similarity: 0.78,
      published_at: "2026-09-08T00:00:00Z",
      matched_context: [
        {
          id: "c1",
          type: "assumption",
          text: "Butyrate consistently suppresses microglial activation.",
          score: 0.78,
        },
      ],
    },
    {
      id: "p2",
      title: "A single-cell atlas of the gut–brain immune axis",
      authors: ["R. Okafor"],
      source: "arxiv",
      label: "EXTENDS",
      reason:
        "A reference for distinguishing immune-cell populations across experiments.",
      top_similarity: 0.83,
      published_at: "2026-09-07T00:00:00Z",
      matched_context: [
        {
          id: "c2",
          type: "question",
          text: "Which microglial states mediate the gut–brain response?",
          score: 0.83,
        },
      ],
    },
    {
      id: "p3",
      title: "Longitudinal variation in metabolite exposure",
      authors: ["S. Ahmed"],
      source: "openalex",
      label: "ANSWERS",
      reason:
        "Addresses sampling intervals and the stability of metabolite exposure.",
      top_similarity: null,
      published_at: null,
      matched_context: [],
    },
  ].map((p) => ({
    ...p,
    url: "https://example.org/papers/" + p.id,
    abstract:
      "A controlled browser fixture for validating the live application contracts and layout.",
    flagged_at: "2026-09-08T12:00:00Z",
  }));
  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const method = req.method();
    const body = req.postDataJSON();
    assert.equal(req.headers()["authorization"], "Bearer browser-test");
    let data;
    if (url.pathname === "/api/auth/session")
      data = {
        tenant: {
          id: "test-lab",
          name: "Browser verification lab",
          kind: "lab",
        },
      };
    else if (url.pathname === "/api/metrics/activity")
      data = {
        screened_24h: 1284,
        saved_total: saved.size,
        as_of: new Date(Date.now() - 12 * 60_000).toISOString(),
      };
    else if (url.pathname === "/api/papers/flagged")
      data = {
        items: emptyFeed ? [] : papers,
        total: emptyFeed ? 0 : papers.length,
      };
    else if (url.pathname === "/api/papers/archive")
      data = { items: papers.filter((p) => saved.has(p.id)) };
    else if (url.pathname.endsWith("/save")) {
      const id = url.pathname.split("/")[3];
      if (method === "POST") saved.add(id);
      else saved.delete(id);
      data = { status: "ok" };
    } else if (url.pathname.endsWith("/note")) {
      const id = url.pathname.split("/")[3];
      if (method === "PUT") notes[id] = body.note;
      data = { note: notes[id] || "" };
    } else if (url.pathname === "/api/context")
      data = { items: contexts, auto_questions: [] };
    else if (url.pathname === "/api/context/text") {
      data = { id: "c" + (contexts.length + 1), ...body };
      contexts.push(data);
    } else if (url.pathname.startsWith("/api/context/")) {
      const id = url.pathname.split("/")[3];
      if (method === "PUT") {
        contexts = contexts.map((c) => (c.id === id ? { ...c, ...body } : c));
        data = contexts.find((c) => c.id === id);
      } else {
        contexts = contexts.filter((c) => c.id !== id);
        data = { status: "deleted" };
      }
    } else if (url.pathname === "/api/settings/tenant") {
      if (method === "PUT") preferences = body;
      data = preferences;
    } else
      throw Error("Unexpected API request: " + method + " " + url.pathname);
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(data),
    });
  });
  await page.goto(process.env.BASKR_BROWSER_URL || "http://127.0.0.1:5185");
  await page.setViewportSize({ width: 655, height: 678 });
  const tokenInput = page.getByLabel("Access token", { exact: true });
  await tokenInput.waitFor();
  assert.equal(await page.locator(".auth-card label").count(), 0);
  assert.equal(
    await tokenInput.evaluate((e) => getComputedStyle(e).outlineStyle),
    "none",
  );
  assert.equal(
    await page
      .locator(".auth-card")
      .evaluate((e) => getComputedStyle(e).backgroundColor),
    "rgb(241, 242, 240)",
  );
  await page.screenshot({
    path: path.join(output, "signin-655.png"),
    fullPage: true,
  });
  await tokenInput.fill("browser-test");
  assert.equal(
    await page
      .getByRole("button", { name: "Continue", exact: true })
      .evaluate((e) => getComputedStyle(e).backgroundColor),
    "rgb(32, 59, 85)",
  );
  await page.setViewportSize({ width: 320, height: 678 });
  await page.screenshot({
    path: path.join(output, "signin-320.png"),
    fullPage: true,
  });
  await page.setViewportSize({ width: 1569, height: 1000 });
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await page
    .getByRole("heading", { name: "Flagged publications", exact: true })
    .waitFor();
  await page
    .getByRole("button", { name: papers[0].title, exact: true })
    .waitFor();
  await page.getByText("Screened · past 24h", { exact: true }).waitFor();
  await page
    .getByText("Total papers saved · all time", { exact: true })
    .waitFor();
  assert.equal(await page.locator(".activity dd").nth(0).innerText(), "1,284");
  assert.equal(await page.locator(".activity dd").nth(1).innerText(), "1");
  await page.screenshot({
    path: path.join(output, "research-desktop.png"),
    fullPage: true,
  });
  await page
    .getByRole("button", { name: "Save " + papers[0].title, exact: true })
    .click();
  await page
    .getByRole("button", {
      name: "Remove " + papers[0].title + " from saved papers",
      exact: true,
    })
    .waitFor();
  await page.reload();
  await page
    .getByRole("button", {
      name: "Remove " + papers[0].title + " from saved papers",
      exact: true,
    })
    .waitFor();
  await page
    .getByRole("button", { name: papers[0].title, exact: true })
    .click();
  await page
    .getByLabel("Reading note", { exact: true })
    .fill("Revisit the dose response.");
  await page.getByRole("button", { name: "Save note", exact: true }).click();
  await page.getByText("Note saved.", { exact: true }).waitFor();
  await page.getByRole("button", { name: "Close ×", exact: true }).click();
  await page.getByRole("link", { name: "Saved papers", exact: true }).click();
  await page
    .getByRole("button", { name: papers[0].title, exact: true })
    .waitFor();
  await page
    .getByLabel("Saved paper view", { exact: true })
    .selectOption("condensed");
  await page.screenshot({
    path: path.join(output, "saved-desktop.png"),
    fullPage: true,
  });
  await page.getByLabel("Sort", { exact: true }).selectOption("relevance");
  assert.equal(
    await page.locator("tbody tr").first().locator(".paper-title").innerText(),
    papers[1].title,
  );
  await page
    .getByLabel("Saved paper view", { exact: true })
    .selectOption("detailed");
  await page
    .getByRole("button", {
      name: "Remove " + papers[0].title + " from saved papers",
      exact: true,
    })
    .click();
  await page
    .getByRole("button", { name: papers[0].title, exact: true })
    .waitFor({ state: "hidden" });
  await page.getByRole("link", { name: "Lab context", exact: true }).click();
  await page
    .getByRole("button", { name: "Edit " + contexts[0].text, exact: true })
    .click();
  await page
    .getByLabel("Research context", { exact: true })
    .fill("Revised research question");
  await page.getByRole("button", { name: "Save context", exact: true }).click();
  await page
    .getByRole("heading", { name: "Revised research question", exact: true })
    .waitFor();
  await page.getByRole("button", { name: "Add context", exact: true }).click();
  await page
    .getByLabel("Research context", { exact: true })
    .fill("A new research question");
  await page.getByRole("button", { name: "Save context", exact: true }).click();
  await page
    .getByRole("heading", { name: "A new research question", exact: true })
    .waitFor();
  await page.screenshot({
    path: path.join(output, "context-desktop.png"),
    fullPage: true,
  });
  for (const width of [
    1569, 1294, 1151, 1100, 1007, 1000, 921, 851, 780, 655, 600, 560, 372, 320,
  ]) {
    await page.setViewportSize({ width, height: 900 });
    for (const [link, name] of [
      ["Research review", "research"],
      ["Saved papers", "saved"],
      ["Lab context", "context"],
    ]) {
      await page.getByRole("link", { name: link, exact: true }).click();
      await page.locator(".load-status").waitFor({ state: "hidden" });
      const size = await page.evaluate(() => ({
        width: document.documentElement.clientWidth,
        scroll: document.documentElement.scrollWidth,
      }));
      assert.ok(
        size.scroll <= size.width,
        name + " overflows at " + width + ": " + JSON.stringify(size),
      );
      assert.ok(
        await page.locator(".edition").isVisible(),
        "date hidden at " + width,
      );
      assert.ok(
        await page.locator(".activity").isVisible(),
        "stats hidden at " + width,
      );
      const boxes = await page
        .locator(
          ".site-header > .brand, .site-header > nav, .site-header > .review-summary, .site-header > .account-menu",
        )
        .evaluateAll((elements) =>
          elements.map((e) => {
            const r = e.getBoundingClientRect();
            return {
              left: r.left,
              right: r.right,
              top: r.top,
              bottom: r.bottom,
            };
          }),
        );
      for (let i = 0; i < boxes.length; i++)
        for (let j = i + 1; j < boxes.length; j++) {
          const a = boxes[i],
            b = boxes[j];
          assert.ok(
            Math.min(a.right, b.right) - Math.max(a.left, b.left) <= 1 ||
              Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) <= 1,
            "header overlap at " + width,
          );
        }
      await page.screenshot({
        path: path.join(output, name + "-" + width + ".png"),
        fullPage: true,
      });
    }
  }
  emptyFeed = true;
  contexts = [];
  await page.setViewportSize({ width: 1294, height: 958 });
  await page
    .getByRole("link", { name: "Research review", exact: true })
    .click();
  await page
    .getByText("No flagged publications yet", { exact: true })
    .waitFor();
  assert.ok(await page.locator(".review-columns").isVisible());
  await page
    .getByRole("link", {
      name: "Add context to start flagging papers",
      exact: true,
    })
    .waitFor();
  assert.equal(
    await page.locator(".edition-detail").innerText(),
    "0 papers · Newest first",
  );
  assert.match(
    await page.locator(".activity dd").nth(2).innerText(),
    /^12m ago$/,
  );
  await page.screenshot({
    path: path.join(output, "empty-1294.png"),
    fullPage: true,
  });
  await page
    .getByLabel("Account menu for Browser verification lab", { exact: true })
    .click();
  await page
    .getByRole("link", { name: "Workspace settings", exact: true })
    .click();
  await page.getByLabel("Minimum relevance (0–1)", { exact: true }).fill(".55");
  await page.getByRole("button", { name: "Save changes", exact: true }).click();
  await page.getByText("Workspace settings saved.", { exact: true }).waitFor();
  assert.equal(preferences.vector_threshold, 0.55);
  await page
    .getByLabel("Account menu for Browser verification lab", { exact: true })
    .click();
  await page.getByRole("button", { name: "Log out", exact: true }).click();
  await page.getByLabel("Access token", { exact: true }).waitFor();
  assert.deepEqual(errors, []);
  console.log(
    JSON.stringify(
      {
        result: "passed",
        screenshots: output,
        checks:
          "authentication, save/reload/remove, notes, context add/edit, relevance sort, settings, logout, desktop/tablet/mobile overflow",
      },
      null,
      2,
    ),
  );
  await browser.close();
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
