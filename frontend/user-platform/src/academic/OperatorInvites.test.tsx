import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { AuthProvider, AUTH_TOKEN_KEY } from "../auth";
import { CLIENT_STATE_KEY } from "../clientConfig";
import AccountPage from "./AccountPage";

const invite = (id: number, extra: object = {}) => ({
  id, note: `Invite for lab ${id}`, expires_at: "2027-01-03T00:00:00Z", max_uses: 3, uses: 1, revoked: false, active: true, ...extra,
});
let invites: ReturnType<typeof invite>[];
let operator: boolean;
let open: boolean;
let connectUri: string;
let calls: { path: string; method: string; body?: string }[];

beforeEach(() => {
  window.location.hash = "#/team";
  sessionStorage.setItem(AUTH_TOKEN_KEY, "operator-token");
  operator = true;
  open = false;
  connectUri = "";
  calls = [];
  invites = [
    invite(1), invite(2, { revoked: true, active: false }), invite(3, { active: false }),
    invite(4, { uses: 3, active: false }),
  ];
  vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
    const path = input.replace(/^https?:\/\/[^/]+/, "");
    const method = init?.method ?? "GET";
    const signedIn = new Headers(init?.headers).has("Authorization");
    calls.push({ path, method, body: init?.body as string });
    if (path === "/api/auth/session") return signedIn || open
      ? Response.json({ tenant: { id: "a", name: "Operators", kind: "lab", is_operator: operator } })
      : Response.json({}, { status: 401 });
    if (path === "/api/operator/invites" && method === "POST") {
      const body = JSON.parse(init!.body as string);
      invites = [invite(5, { note: body.note, uses: 0, max_uses: body.max_uses }), ...invites];
      return Response.json({ id: 5, code: "fresh-code", note: body.note, expires_at: "2027-01-03T00:00:00Z", max_uses: body.max_uses, connect_uri: connectUri });
    }
    if (path === "/api/operator/invites") return Response.json({ invites });
    if (path.endsWith("/revoke")) {
      invites = invites.map(item => path.includes(`/${item.id}/`) ? { ...item, revoked: true, active: false } : item);
      return Response.json({ id: 1, revoked: true });
    }
    return Response.json({}, { status: 404 });
  }));
});
afterEach(() => {
  localStorage.clear();
  window.location.hash = "";
});

const show = () => render(<AuthProvider><AccountPage page="team" /></AuthProvider>);
const row = async (note: string) => within((await screen.findByText(note)).closest("li")!);

it("lists invites with uses, expiry, and status", async () => {
  show();
  expect(await screen.findByRole("heading", { level: 1, name: "Team & access" })).toBeInTheDocument();
  expect(screen.getByText("Operators")).toBeInTheDocument();
  const active = await row("Invite for lab 1");
  expect(active.getByText("1 / 3 uses")).toBeInTheDocument();
  expect(active.getByText(/^Expires .*2027/)).toBeInTheDocument();
  expect(active.getByText("Active")).toBeInTheDocument();
  expect((await row("Invite for lab 2")).getByText("Revoked")).toBeInTheDocument();
  expect((await row("Invite for lab 3")).getByText("Expired")).toBeInTheDocument();
  expect((await row("Invite for lab 4")).getByText("Exhausted")).toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: /^Revoke/ })).toHaveLength(1);
});

it("creates an invite and builds the link when the server sends none", async () => {
  localStorage.setItem(CLIENT_STATE_KEY, JSON.stringify({
    activeServerId: "lab", servers: [{ id: "lab", name: "Lab", url: "https://lab.example.org" }],
  }));
  sessionStorage.setItem(`${AUTH_TOKEN_KEY}:https://lab.example.org`, "operator-token");
  const writeText = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", Object.assign(Object.create(navigator), { clipboard: { writeText } }));
  show();
  fireEvent.change(await screen.findByLabelText("Note"), { target: { value: "Visiting lab" } });
  fireEvent.change(screen.getByLabelText("Expires in (days)"), { target: { value: "14" } });
  fireEvent.change(screen.getByLabelText("Max uses"), { target: { value: "2" } });
  fireEvent.click(screen.getByRole("button", { name: "Create invite" }));
  expect(await screen.findByText("fresh-code")).toBeInTheDocument();
  expect(JSON.parse(calls.find(call => call.method === "POST")!.body!)).toEqual({ note: "Visiting lab", expires_days: 14, max_uses: 2 });
  const uri = "baskr://connect?server=https%3A%2F%2Flab.example.org&invite=fresh-code";
  expect(screen.getByText(uri)).toBeInTheDocument();
  expect((await row("Visiting lab")).getByText("0 / 2 uses")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Copy link" }));
  expect(await screen.findByText("Connection link copied.")).toBeInTheDocument();
  expect(writeText).toHaveBeenCalledWith(uri);
  vi.unstubAllGlobals();
});

it("limits an invite to what the server accepts", async () => {
  show();
  expect(await screen.findByLabelText("Note")).toHaveAttribute("maxlength", "200");
  const days = screen.getByLabelText("Expires in (days)");
  const uses = screen.getByLabelText("Max uses");
  expect([days.getAttribute("min"), days.getAttribute("max")]).toEqual(["1", "365"]);
  expect([uses.getAttribute("min"), uses.getAttribute("max")]).toEqual(["1", "100"]);
  for (const [field, limit] of [[days, 365], [uses, 100]] as const) {
    fireEvent.change(field, { target: { value: String(limit) } });
    expect(field).toBeValid();
    fireEvent.change(field, { target: { value: String(limit + 1) } });
    expect(field).toBeInvalid();
  }
});

it("prefers the server's own connection link and flags a local one", async () => {
  connectUri = "baskr://connect?server=http%3A%2F%2Flocalhost%3A8000&invite=fresh-code";
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Create invite" }));
  expect(await screen.findByText(connectUri)).toBeInTheDocument();
  expect(screen.getByText(/only works on the computer that runs the server/)).toBeInTheDocument();
});

it("revokes an invite", async () => {
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Revoke Invite for lab 1" }));
  await waitFor(() => expect(screen.getAllByText("Revoked")).toHaveLength(2));
  expect(calls).toContainEqual(expect.objectContaining({ path: "/api/operator/invites/1/revoke", method: "POST" }));
});

it("hides invites from other workspaces", async () => {
  operator = false;
  show();
  await screen.findByRole("heading", { level: 1, name: "Team & access" });
  expect(screen.queryByText("Invites & client connection links")).not.toBeInTheDocument();
  expect(calls.some(call => call.path.startsWith("/api/operator"))).toBe(false);
});

it("explains why an open server has no invites", async () => {
  open = true;
  show();
  expect(await screen.findByText(/runs without sign-in/)).toBeInTheDocument();
  expect(calls.some(call => call.path.startsWith("/api/operator"))).toBe(false);
});
