import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { AuthProvider, AUTH_TOKEN_KEY } from "../auth";
import App from "../App";
import { fetchAllFlagged } from "../api";
import { sourceUrl } from "./shared";
import type { FlaggedPaper } from "../types";

const paper = {
  id: "paper:1",
  title: "A real response shape",
  authors: ["Researcher"],
  source: "arxiv",
  label: "ANSWERS",
  reason: "Addresses the question",
  flagged_at: "2026-09-08T12:00:00Z",
  published_at: "2026-09-01T00:00:00Z",
  url: "https://example.org/paper",
  top_similarity: 0.78,
  matched_context: [
    { id: "c1", type: "question", text: "The recorded question", score: 0.78 },
  ],
} as FlaggedPaper;
let saved: boolean;
let failDismiss = false;
let failSave: boolean;
let note: string;
let calls: { path: string; method: string }[];
const json = (body: unknown, status = 200) =>
  ({
    ok: status < 400,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
  }) as Response;
beforeEach(() => {
  failDismiss = false;
  saved = false;
  failSave = false;
  note = "";
  calls = [];
  window.location.hash = "#/";
  window.sessionStorage.setItem(AUTH_TOKEN_KEY, "token-a");
  HTMLDialogElement.prototype.showModal = function () {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function () {
    this.removeAttribute("open");
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      calls.push({ path, method });
      if (path === "/api/workspace/disclosure") return json({ acknowledged: true });
      if (path === "/api/auth/session")
        return json({ tenant: { id: "a", name: "Test lab", kind: "lab" } });
      if (path === "/api/metrics/activity")
        return json({
          screened_24h: 20,
          saved_total: saved ? 1 : 0,
          as_of: "2026-09-08T12:00:00Z",
        });
      if (path.startsWith("/api/papers/flagged?"))
        return json({ items: [paper], total: 1 });
      if (path === "/api/papers/archive")
        return json({ items: saved ? [paper] : [] });
      if (path.endsWith("/save")) {
        if (failSave) return json({ detail: "Save unavailable" }, 503);
        saved = method === "POST";
        return json({ status: "ok" });
      }
      if (path === "/api/feedback/quality") return json({ flagged: 10, useful: 4, irrelevant: 2 });
      if (path.endsWith("/feedback")) return json({ feedback: null });
      if (path.endsWith("/dismiss") || path.endsWith("/restore"))
        return failDismiss ? json({ detail: "Action unavailable" }, 503) : json({ status: "ok" });
      if (path.endsWith("/note")) {
        if (method === "PUT") note = JSON.parse(init?.body as string).note;
        return json({ note });
      }
      if (path === "/api/context")
        return json({
          items: [{ id: "c1", type: "question", text: "Current question" }],
          auto_questions: [
            { id: "auto", type: "question", text: "Generated question" },
          ],
        });
      if (path === "/api/context/c1")
        return json({ id: "c1", ...JSON.parse(init?.body as string) });
      throw Error(`Unexpected request: ${method} ${path}`);
    }),
  );
});
const open = () =>
  render(
    <AuthProvider>
      <App />
    </AuthProvider>,
  );
it("persists save and remove through the server across page reloads", async () => {
  let view = open();
  fireEvent.click(
    await screen.findByRole("button", { name: "Save A real response shape" }),
  );
  await screen.findByRole("button", {
    name: "Remove A real response shape from saved papers",
  });
  expect(saved).toBe(true);
  view.unmount();
  window.location.hash = "#/saved";
  view = open();
  const remove = await screen.findByRole("button", {
    name: "Remove A real response shape from saved papers",
  });
  fireEvent.click(remove);
  await screen.findByText("No saved papers yet");
  expect(saved).toBe(false);
  expect(calls).toContainEqual({
    path: "/api/papers/paper%3A1/save",
    method: "DELETE",
  });
  view.unmount();
  open();
  await screen.findByText("No saved papers yet");
});
it("keeps failed saves unsaved and surfaces the error", async () => {
  failSave = true;
  open();
  fireEvent.click(
    await screen.findByRole("button", { name: "Save A real response shape" }),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Save unavailable",
  );
  expect(saved).toBe(false);
  expect(
    screen.getByRole("button", { name: "Save A real response shape" }),
  ).toBeEnabled();
});
it("loads and saves durable notes without preview defaults", async () => {
  note = "Existing note";
  open();
  fireEvent.click(await screen.findByRole("button", { name: paper.title }));
  const field = await screen.findByDisplayValue("Existing note");
  fireEvent.change(field, { target: { value: "Updated note" } });
  fireEvent.click(screen.getByRole("button", { name: "Save note" }));
  await screen.findByText("Note saved.");
  expect(note).toBe("Updated note");
  expect(screen.queryByText("Neurobiology lab")).not.toBeInTheDocument();
});
it("edits real context and leaves generated questions read-only", async () => {
  window.location.hash = "#/lab-context";
  open();
  fireEvent.click(
    await screen.findByRole("button", { name: "Edit Current question" }),
  );
  fireEvent.change(screen.getByLabelText("Research context"), {
    target: { value: "Revised question" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Save context" }));
  await waitFor(() =>
    expect(calls).toContainEqual({ path: "/api/context/c1", method: "PUT" }),
  );
  expect(
    screen.queryByRole("button", { name: "Edit Generated question" }),
  ).not.toBeInTheDocument();
});
it("continues pagination past pages emptied by backend label filtering", async () => {
  vi.mocked(fetch)
    .mockResolvedValueOnce(json({ items: [], total: 201 }))
    .mockResolvedValueOnce(json({ items: [], total: 201 }))
    .mockResolvedValueOnce(json({ items: [paper], total: 201 }));
  expect(await fetchAllFlagged()).toEqual([paper]);
  expect(fetch).toHaveBeenCalledTimes(3);
});
it("rejects unsafe source URLs and falls back to a DOI", () => {
  expect(
    sourceUrl({ ...paper, url: "javascript:alert(1)", doi: "10.1/test" }),
  ).toBe("https://doi.org/10.1/test");
  expect(
    sourceUrl({
      ...paper,
      url: "javascript:alert(1)",
      doi: null,
      pdf_url: null,
    }),
  ).toBeNull();
});

it("reviews PDF candidates before creating context", async () => {
  const original = vi.mocked(fetch).getMockImplementation()!;
  vi.mocked(fetch).mockImplementation(async (...args) => {
    if (args[0] === "/api/context/pdf")
      return json({
        items: [{ type: "question", text: "Extracted question" }],
      });
    if (args[0] === "/api/context/text") {
      calls.push({ path: String(args[0]), method: "POST" });
      return json({ id: "new", text: "Reviewed question", type: "question" });
    }
    return original(...args);
  });
  window.location.hash = "#/lab-context";
  open();
  await screen.findByRole("button", { name: "Add context" });
  fireEvent.change(screen.getByLabelText("PDF file"), {
    target: {
      files: [new File(["pdf"], "context.pdf", { type: "application/pdf" })],
    },
  });
  const field = await screen.findByDisplayValue("Extracted question");
  expect(calls.some((c) => c.path === "/api/context/text")).toBe(false);
  fireEvent.change(field, { target: { value: "Reviewed question" } });
  fireEvent.click(
    screen.getByRole("button", { name: "Save selected context" }),
  );
  await waitFor(() =>
    expect(calls).toContainEqual({ path: "/api/context/text", method: "POST" }),
  );
});

it("preserves legacy semantic-search links using the authenticated search API", async () => {
  const original = vi.mocked(fetch).getMockImplementation()!;
  vi.mocked(fetch).mockImplementation(async (...args) => {
    if (args[0] === "/api/search") {
      expect(JSON.parse(args[1]?.body as string)).toEqual({
        question: "neural inflammation",
      });
      return json([{ paper }]);
    }
    return original(...args);
  });
  window.location.hash = "#/search?q=neural%20inflammation";
  open();
  await screen.findByRole("heading", { name: "Search results" });
  await screen.findByRole("button", { name: paper.title });
});
it("clears the app on expired authorization", async () => {
  open();
  await screen.findByRole("button", { name: paper.title });
  vi.mocked(fetch).mockResolvedValue(json({ detail: "Unauthorized" }, 401));
  fireEvent.click(
    screen.getByRole("button", { name: "Save A real response shape" }),
  );
  await screen.findByLabelText("Access token");
  expect(
    screen.queryByRole("button", { name: paper.title }),
  ).not.toBeInTheDocument();
  expect(sessionStorage.getItem(AUTH_TOKEN_KEY)).toBeNull();
});

it("shows the 24-hour count and refreshes the all-date saved total after saving", async () => {
  open();
  const screened = await screen.findByText("Screened · past 24h");
  const savedTotal = await screen.findByText("Total papers saved · all time");
  await waitFor(() =>
    expect(screened.nextElementSibling).toHaveTextContent("20"),
  );
  expect(savedTotal.nextElementSibling).toHaveTextContent("0");
  fireEvent.click(
    await screen.findByRole("button", { name: "Save A real response shape" }),
  );
  await waitFor(() =>
    expect(savedTotal.nextElementSibling).toHaveTextContent("1"),
  );
  expect(calls.some((call) => call.path === "/api/metrics/tenant")).toBe(false);
});

it("keeps saved totals during a backend rollout without substituting lifetime screenings", async () => {
  const original = globalThis.fetch;
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string, init?: RequestInit) =>
      path === "/api/metrics/activity"
        ? Promise.resolve(json({ detail: "Unavailable" }, 503))
        : original(path, init),
    ),
  );
  open();
  await screen.findByRole("button", { name: "Save A real response shape" });
  const screened = await screen.findByText("Screened · past 24h");
  await waitFor(() =>
    expect(screened.nextElementSibling).toHaveTextContent("—"),
  );
  expect(
    screen.getByText("Total papers saved · all time").nextElementSibling,
  ).toHaveTextContent("0");
  expect(calls.some((call) => call.path === "/api/metrics/tenant")).toBe(false);
});

it("keeps the publication header bar when the feed is empty", async () => {
  const original = globalThis.fetch;
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string, init?: RequestInit) =>
      path.startsWith("/api/papers/flagged?")
        ? Promise.resolve(json({ items: [], total: 0 }))
        : original(path, init),
    ),
  );
  open();
  await screen.findByText("No flagged publications yet");
  expect(screen.getByText("Publication")).toBeVisible();
  expect(screen.getByText("Matched context & relevance score")).toBeVisible();
});

it("invites adding context only when the server confirms context is empty", async () => {
  const original = globalThis.fetch;
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string, init?: RequestInit) =>
      path === "/api/context"
        ? Promise.resolve(json({ items: [], auto_questions: [] }))
        : path.startsWith("/api/papers/flagged?")
          ? Promise.resolve(json({ items: [], total: 0 }))
          : original(path, init),
    ),
  );
  open();
  expect(
    await screen.findByRole("link", {
      name: "Add context to start flagging papers",
    }),
  ).toHaveAttribute("href", "#/lab-context");
  expect(
    await screen.findByText("0 papers · Newest first"),
  ).toBeInTheDocument();
});

it("does not claim context is missing when its request fails", async () => {
  const original = globalThis.fetch;
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string, init?: RequestInit) =>
      path === "/api/context"
        ? Promise.resolve(json({ detail: "Unavailable" }, 503))
        : path.startsWith("/api/papers/flagged?")
          ? Promise.resolve(json({ items: [], total: 0 }))
          : original(path, init),
    ),
  );
  open();
  await screen.findByText("No flagged publications yet");
  expect(
    screen.queryByText("Add context to start flagging papers"),
  ).not.toBeInTheDocument();
  expect(
    screen.getAllByText(
      "Monitoring status could not be loaded. Check the backend connection.",
    )[0],
  ).toBeVisible();
});

it("updates the edition with the filtered paper count", async () => {
  open();
  await screen.findByText("1 paper · Newest first");
  fireEvent.change(
    screen.getByPlaceholderText("Search titles, authors, or topics"),
    { target: { value: "no-such-title" } },
  );
  await screen.findByText("0 papers · Newest first");
});

it("uses the saved list order and simplifies its empty-state copy", async () => {
  saved = true;
  window.location.hash = "#/saved";
  open();
  await screen.findByText("1 paper · Newest first");
  fireEvent.change(screen.getByLabelText("Sort"), {
    target: { value: "relevance" },
  });
  await screen.findByText("1 paper · Most relevant first");
  fireEvent.click(
    screen.getByRole("button", {
      name: "Remove A real response shape from saved papers",
    }),
  );
  await screen.findByText("Save a publication to revisit it here.");
  await screen.findByText("0 papers · Most relevant first");
});

it("shows the recorded match, workspace judgments and confirmed dismissal with undo", async () => {
  open();
  await screen.findByText("Of 10 flagged papers, you marked 4 useful and 2 not relevant.");
  expect(await screen.findByRole("link", { name: "The recorded question" })).toHaveAttribute("href", "#/lab-context?item=c1");
  expect(screen.getByText(/ANSWERS.*Proposed answer/)).toBeVisible();
  expect(screen.getByText(paper.reason)).toBeVisible();
  failDismiss = true;
  fireEvent.click(screen.getByText("Dismiss"));
  await screen.findByText(/Action unavailable/);
  failDismiss = false;
  fireEvent.click(screen.getByText("Dismiss"));
  const undo = await screen.findByText("Undo");
  expect(screen.queryByText(paper.title)).toBeNull();
  failDismiss = true;
  fireEvent.click(undo);
  await screen.findByText(/Action unavailable/);
  failDismiss = false;
  fireEvent.click(undo);
  await screen.findByText(paper.title);
});

it("hides installation settings from an ordinary workspace", async () => {
  window.location.hash = "#/instance";
  open();
  await screen.findByRole("heading", { name: "Workspace settings" });
  expect(screen.queryByRole("heading", { name: "Global defaults" })).toBeNull();
  expect(calls.some(call => call.path === "/api/settings")).toBe(false);
});
