import { expect, test } from "@playwright/test";

test("first local workspace", async ({ page, baseURL }) => {
  const errors: string[] = [];
  page.on("console", msg => { if (msg.type() === "error") errors.push(msg.text()); });
  page.on("pageerror", error => errors.push(error.message));
  page.on("response", res => {
    if (res.url().startsWith(baseURL + "/") && res.status() >= 400)
      errors.push(res.status() + " " + res.url());
  });
  page.on("requestfailed", req => {
    if (req.url().startsWith(baseURL + "/") && req.failure()?.errorText !== "net::ERR_ABORTED")
      errors.push(req.url());
  });
  await page.goto("/#/");
  await expect(page.getByLabel("Research question")).toBeVisible();
  await expect(page.getByRole("heading", { name: "No flagged publications yet" })).toBeVisible();
  await page.getByRole("button", { name: "Close guide" }).click();
  await page.goto("/#/lab-context");
  await page.getByRole("button", { name: "Add context" }).click();
  const question = "How does light affect seed germination?";
  await page.getByRole("dialog").getByLabel("Type", { exact: true }).selectOption("question");
  await page.getByLabel("Research context").fill(question);
  await page.getByRole("button", { name: "Save context" }).click();
  const item = page.getByRole("heading", { name: question });
  await expect(item).toBeVisible();
  await expect(page.getByRole("dialog", { name: "Before you share research context" })).toHaveCount(0);
  await page.reload();
  await expect(item).toBeVisible();
  for (const [route, heading] of Object.entries({
    "": "Flagged publications", search: "Search results", saved: "Saved papers",
    account: "Account settings", instance: "Workspace settings",
    notifications: "Notifications", team: "Team & access",
  })) {
    await page.goto("/#/" + route);
    await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
    await page.waitForLoadState("networkidle");
  }
  expect(errors).toEqual([]);
});
