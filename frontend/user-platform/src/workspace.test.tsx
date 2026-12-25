import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AccountPage from "./academic/AccountPage";
import ContextPage from "./academic/ContextPage";
import { UsagePanel } from "./academic/UsagePanel";
import WorkspaceDelete from "./academic/WorkspaceDelete";
import WorkspaceExport from "./academic/WorkspaceExport";
import { addContextText, getContext, scopedRequest } from "./api";
import { AUTH_REVOKED_KEY, AUTH_TOKEN_KEY, AuthProvider, dismissRotatedToken, getPendingRotatedTokens, getSessionScope, replaceSessionToken, revokedTokenDigest, rotateSessionToken, signOutForSession, useAuth } from "./auth";
import { CLIENT_STATE_KEY, type BaskrDesktopApiRequest } from "./clientConfig";
import FirstSession from "./onboarding/FirstSession";

it("revokes access only after exact workspace name confirmation", async () => {
  sessionStorage.setItem(AUTH_TOKEN_KEY, "example");
  const fetcher = vi.fn().mockResolvedValue(Response.json({deleted: true}));
  vi.stubGlobal("fetch", fetcher);
  render(<WorkspaceDelete name="Research lab" />);
  fireEvent.click(screen.getByText("Delete my workspace"));
  const confirm = screen.getByText("Permanently delete workspace") as HTMLButtonElement;
  expect(confirm.disabled).toBe(true);
  fireEvent.change(screen.getByRole("textbox"), { target: {value: "Research lab"} });
  fireEvent.click(confirm);
  await waitFor(() => expect(sessionStorage.getItem(AUTH_TOKEN_KEY)).toBeNull());
  expect(fetcher.mock.calls[0][1].body).toBe('{"name":"Research lab"}');
});

it("reports the archive size limit", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("", {status: 413})));
  render(<WorkspaceExport />);
  fireEvent.click(screen.getByText("Export my workspace"));
  expect((await screen.findByRole("alert")).textContent).toContain("64 MiB");
});

it("keeps context on the client until the provider disclosure is accepted", async () => {
  let acknowledged = false;
  const calls: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (path: string, init?: RequestInit) => {
    calls.push(path);
    if (path.endsWith("/disclosure")) {
      if (init?.method === "POST") acknowledged = true;
      return Response.json({acknowledged, embedding_provider: "ollama", classification_provider: "anthropic"});
    }
    return Response.json({});
  }));
  HTMLDialogElement.prototype.showModal = function() { this.open = true; };
  HTMLDialogElement.prototype.close = function(value) {
    this.returnValue = value ?? "";
    this.dispatchEvent(new Event("close"));
  };
  const submission = addContextText("unpublished");
  const dialog = await screen.findByRole("dialog");
  expect(dialog.textContent).toContain("ollama");
  expect(calls).toEqual(["/api/workspace/disclosure"]);
  fireEvent.click(screen.getByText("Acknowledge and continue"));
  await submission;
  await addContextText("second item");
  expect(calls.filter(p => p === "/api/context/text")).toHaveLength(2);
  expect(document.querySelector("dialog")).toBeNull();
});

it("names the local workspace as the server does, so that it can be deleted", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({ tenant: { id: "default", name: "Default", kind: "lab" } })));
  render(<AuthProvider><AccountPage page="account" /></AuthProvider>);
  expect(await screen.findByText("Default")).toBeInTheDocument();
  expect(screen.getByText("Local workspace (no sign-in)")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Delete my workspace"));
  fireEvent.change(screen.getByLabelText(/Type Default to confirm/), { target: { value: "Default" } });
  expect(screen.getByText("Permanently delete workspace")).toBeEnabled();
});

// Work that is still running on server A when the person moves to server B.
describe.each(["browser", "desktop"])("switching servers during work in the %s", kind => {
  const A = "https://a.example.org";
  const B = "https://b.example.org";
  const servers = [{ id: "a", name: "Lab A", url: A }, { id: "b", name: "Lab B", url: B }];
  type Call = { origin: string; path: string; method: string; token: string | null; body: string };
  let calls: Call[];
  let accepted: Record<string, string[]>;
  let replies: Record<string, unknown>;
  let held: Record<string, Promise<unknown> | undefined>;
  let encrypted: Record<string, string>;

  /** Holds the answer to one path until the returned function is called. */
  function hold(path: string) {
    let release!: (body: unknown) => void;
    held[path] = new Promise(done => { release = done; });
    return release;
  }

  async function answer(call: Call): Promise<{ status: number; body: unknown }> {
    calls.push(call);
    if (call.path === "/api/auth/session") return accepted[call.origin].includes(call.token ?? "")
      ? { status: 200, body: { tenant: { id: call.origin, name: "Research lab", kind: "lab" } } }
      : { status: 401, body: {} };
    const path = call.path.split("?")[0];
    if (held[path]) {
      const answered = held[path];
      delete held[path];
      return { status: 200, body: await answered };
    }
    return { status: 200, body: replies[path] ?? {} };
  }

  const stored = (id: "a" | "b") => kind === "desktop"
    ? encrypted[id] ?? null
    : localStorage.getItem(`${AUTH_TOKEN_KEY}:${id === "a" ? A : B}`);
  const sentTo = (origin: string, path: string) =>
    calls.filter(call => call.origin === origin && call.path.split("?")[0] === path);

  function Workspace({ children }: { children: ReactNode }) {
    const { activeServer, switchServer, signOut } = useAuth();
    return <>
      <p>{`On ${activeServer?.name}`}</p>
      <button onClick={switchServer}>Switch server</button>
      <button onClick={signOut}>Log out</button>
      {children}
    </>;
  }
  async function open(children: ReactNode) {
    render(<AuthProvider><Workspace>{children}</Workspace></AuthProvider>);
    await screen.findByText("On Lab A");
  }
  async function moveTo(name: string) {
    fireEvent.click(screen.getByText("Switch server"));
    fireEvent.click(await screen.findByRole("button", { name }));
    fireEvent.click(await screen.findByRole("button", { name: "Use saved sign-in" }));
    await screen.findByText(`On ${name}`);
  }
  /** Lets everything that waited for a held answer run to its end. */
  const settle = () => new Promise(done => setTimeout(done, 50));

  beforeEach(() => {
    calls = [];
    held = {};
    accepted = { [A]: ["a-token"], [B]: ["b-token"] };
    replies = {
      "/api/workspace/disclosure": { acknowledged: true },
      "/api/context": { items: [] },
    };
    encrypted = { a: "a-token", b: "b-token" };
    window.location.hash = "#/";
    localStorage.clear();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    HTMLDialogElement.prototype.showModal = function() { this.open = true; };
    HTMLDialogElement.prototype.close = function(value) {
      this.returnValue = value ?? "";
      this.dispatchEvent(new Event("close"));
    };
    if (kind === "browser") {
      localStorage.setItem(CLIENT_STATE_KEY, JSON.stringify({ activeServerId: "a", servers }));
      localStorage.setItem(`${AUTH_TOKEN_KEY}:${A}`, "a-token");
      localStorage.setItem(`${AUTH_TOKEN_KEY}:${B}`, "b-token");
      vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
        const { origin, pathname, search } = new URL(input, "https://site.example.org");
        const { status, body } = await answer({
          origin, path: pathname + search, method: init?.method ?? "GET", body: String(init?.body ?? ""),
          token: new Headers(init?.headers).get("Authorization")?.replace("Bearer ", "") ?? null,
        });
        return Response.json(body, { status });
      }));
      return;
    }
    vi.stubGlobal("fetch", vi.fn());
    window.baskrDesktop = {
      isDesktop: true, platform: "win32", appVersion: "1.0.0",
      apiRequest: async (req: BaskrDesktopApiRequest) => {
        const { status, body } = await answer({
          origin: req.serverUrl, path: req.path, method: req.method ?? "GET", body: req.body ?? "",
          token: req.headers?.authorization?.replace("Bearer ", "") ?? null,
        });
        return { status, statusText: "", headers: {}, bodyBase64: btoa(JSON.stringify(body)) };
      },
      cancelRequest: async () => {},
      getState: async () => ({ activeServerId: "a", servers }),
      saveState: async () => {},
      // As in the app, a token is only returned for the origin it was saved for.
      getToken: async (id, origin) => servers.some(s => s.id === id && s.url === origin) ? encrypted[id] ?? null : null,
      setToken: async (id, token, origin) => {
        if (!servers.some(s => s.id === id && s.url === origin)) throw new Error("Wrong origin");
        encrypted[id] = token;
      },
      clearToken: async id => { delete encrypted[id]; },
      getPendingConnectUri: async () => null,
      onConnectUri: () => () => {},
      openExternal: async () => {},
    };
  });
  afterEach(() => {
    dismissRotatedToken();
    delete window.baskrDesktop;
    localStorage.clear();
    window.location.hash = "";
  });

  it("rotates and keeps the token when nothing changes", async () => {
    replies["/api/auth/rotate"] = { token: "a-rotated" };
    await open(<UsagePanel />);
    fireEvent.click(screen.getByText("Rotate access token"));
    expect(await screen.findByText("a-rotated")).toBeInTheDocument();
    await waitFor(() => expect(stored("a")).toBe("a-rotated"));
    expect(screen.queryByText(/This token is for/)).not.toBeInTheDocument();
    await getContext();
    expect(calls[calls.length - 1]).toMatchObject({ origin: A, token: "a-rotated" });
  });

  it("stores a late rotated token for the server that issued it", async () => {
    const release = hold("/api/auth/rotate");
    await open(<UsagePanel />);
    fireEvent.click(screen.getByText("Rotate access token"));
    await moveTo("Lab B");
    accepted[A] = ["a-rotated"];
    release({ token: "a-rotated" });
    await waitFor(() => expect(stored("a")).toBe("a-rotated"));
    expect(stored("b")).toBe("b-token");
    await getContext();
    expect(calls[calls.length - 1]).toMatchObject({ origin: B, path: "/api/context", token: "b-token" });
    expect(calls.filter(call => call.origin === B && call.token?.startsWith("a-"))).toEqual([]);
    await moveTo("Lab A");
    await getContext();
    expect(calls[calls.length - 1]).toMatchObject({ origin: A, token: "a-rotated" });
  });

  it("does not let a late rotation replace a newer sign-in", async () => {
    accepted[A].push("a-manual");
    const release = hold("/api/auth/rotate");
    await open(<UsagePanel />);
    fireEvent.click(screen.getByText("Rotate access token"));
    fireEvent.click(screen.getByText("Log out"));
    fireEvent.change(await screen.findByLabelText("Access token"), { target: { value: "a-manual" } });
    const remember = screen.getByLabelText<HTMLInputElement>("Keep me signed in on this device");
    if (!remember.checked) fireEvent.click(remember);
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await screen.findByText("On Lab A");
    release({ token: "a-rotated" });
    await settle();
    expect(stored("a")).toBe("a-manual");
    await getContext();
    expect(calls[calls.length - 1]).toMatchObject({ origin: A, token: "a-manual" });
  });

  it("reports whether a replaced token was stored", async () => {
    await open(null);
    const scope = getSessionScope();
    expect(scope).toMatchObject({ serverId: "a", serverUrl: A, token: "a-token", remember: true });
    fireEvent.click(screen.getByText("Log out"));
    expect(await replaceSessionToken(scope, "a-rotated")).toBe(false);
    expect(stored("a")).toBeNull();
    const later = getSessionScope().generation;
    expect(later).toBeGreaterThan(scope.generation);
  });

  it("does not sign out of the new server when a deletion finishes late", async () => {
    const release = hold("/api/workspace/delete");
    await open(<WorkspaceDelete name="Research lab" />);
    fireEvent.click(screen.getByText("Delete my workspace"));
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Research lab" } });
    fireEvent.click(screen.getByText("Permanently delete workspace"));
    await moveTo("Lab B");
    release({ deleted: true });
    await waitFor(() => expect(stored("a")).toBeNull());
    expect(screen.getByText("On Lab B")).toBeInTheDocument();
    expect(stored("b")).toBe("b-token");
    await getContext();
    expect(calls[calls.length - 1]).toMatchObject({ origin: B, token: "b-token" });
  });

  it("signs out when the deleted workspace is still open", async () => {
    await open(<WorkspaceDelete name="Research lab" />);
    const { generation } = getSessionScope();
    signOutForSession(generation - 1);
    expect(screen.getByText("On Lab A")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Delete my workspace"));
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Research lab" } });
    fireEvent.click(screen.getByText("Permanently delete workspace"));
    expect(await screen.findByLabelText("Access token")).toBeInTheDocument();
    await waitFor(() => expect(stored("a")).toBeNull());
    expect(stored("b")).toBe("b-token");
  });

  it("stops a library import instead of continuing it on the new server", async () => {
    const release = hold("/api/library/preview");
    await open(<FirstSession tenant="a" />);
    const file = Object.assign(new File([], "library.ris"), { text: async () => "TY  - unpublished" });
    fireEvent.change(await screen.findByLabelText(/Or upload a PDF/), { target: { files: [file] } });
    await waitFor(() => expect(sentTo(A, "/api/library/preview")).toHaveLength(1));
    await moveTo("Lab B");
    release({ items: [{ id: "a-item", text: "unpublished", type: "note" }] });
    await settle();
    expect(calls.filter(call => call.path.startsWith("/api/library/import"))).toEqual([]);
    expect(calls.filter(call => call.origin === B && /unpublished|a-item/.test(call.path + call.body))).toEqual([]);
    expect(calls.filter(call => call.origin === B && call.method !== "GET")).toEqual([]);
  });

  it("stops saving PDF context instead of continuing on the new server", async () => {
    replies["/api/context/pdf"] = { items: [
      { type: "finding", text: "unpublished one" }, { type: "finding", text: "unpublished two" },
    ] };
    const release = hold("/api/context/text");
    await open(<ContextPage />);
    fireEvent.change(await screen.findByLabelText("PDF file"), {
      target: { files: [new File(["%PDF"], "draft.pdf", { type: "application/pdf" })] },
    });
    fireEvent.click(await screen.findByText("Save selected context"));
    await waitFor(() => expect(sentTo(A, "/api/context/text")).toHaveLength(1));
    await moveTo("Lab B");
    release({ id: "one" });
    await settle();
    expect(sentTo(A, "/api/context/text")).toHaveLength(1);
    expect(calls.filter(call => call.origin === B && call.method !== "GET")).toEqual([]);
    expect(calls.filter(call => call.origin === B && call.body.includes("unpublished"))).toEqual([]);
  });

  it("stops at each step of the disclosure when the server changes", async () => {
    let release = hold("/api/workspace/disclosure");
    await open(null);
    let submission = expect(addContextText("unpublished")).rejects.toMatchObject({ name: "AbortError" });
    await moveTo("Lab B");
    release({ acknowledged: false });
    await submission;
    expect(document.querySelector("dialog")).toBeNull();

    release = hold("/api/workspace/disclosure");
    submission = expect(addContextText("unpublished")).rejects.toMatchObject({ name: "AbortError" });
    release({ acknowledged: false });
    await screen.findByRole("dialog");
    await moveTo("Lab A");
    fireEvent.click(screen.getByText("Acknowledge and continue"));
    await submission;
    expect(calls.filter(call => call.method === "POST")).toEqual([]);
  });

  it("shows a rotated token in a recovery banner when the user signs out mid-rotation", async () => {
    const release = hold("/api/auth/rotate");
    await open(<UsagePanel />);
    fireEvent.click(screen.getByText("Rotate access token"));
    fireEvent.click(screen.getByText("Log out"));
    expect(await screen.findByLabelText("Access token")).toBeInTheDocument();
    release({ token: "a-rotated-late" });
    const banner = await screen.findByRole("alertdialog", { name: "Save your new access token" });
    expect(banner.textContent).toContain("a-rotated-late");
    expect(banner.textContent).toContain("not saved on this device");
    expect(stored("a")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "I have saved it" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  });

  it("keeps a newer remembered token when a stale tab receives a 401", async () => {
    if (kind !== "browser") return;
    await open(null);
    const staleScope = getSessionScope();
    // Simulate another tab having rotated the remembered token in localStorage.
    localStorage.setItem(`${AUTH_TOKEN_KEY}:${A}`, "a-rotated-other-tab");
    signOutForSession(staleScope);
    expect(await screen.findByLabelText("Access token")).toBeInTheDocument();
    await settle();
    expect(localStorage.getItem(`${AUTH_TOKEN_KEY}:${A}`)).toBe("a-rotated-other-tab");
  });

  it("does not dispatch a desktop IPC call if the session switches while encoding the body", async () => {
    if (kind !== "desktop") return;
    const apiSpy = vi.fn(window.baskrDesktop!.apiRequest);
    window.baskrDesktop!.apiRequest = apiSpy;
    let releaseEncoding!: (value: ArrayBuffer) => void;
    const pendingBytes = new Promise<ArrayBuffer>(resolve => { releaseEncoding = resolve; });
    const blob = new Blob(["pdf-bytes"], { type: "application/pdf" });
    Object.defineProperty(blob, "arrayBuffer", { value: () => pendingBytes });

    await open(null);
    const scope = getSessionScope();
    const upload = expect(scopedRequest(scope, "/api/context/pdf", { method: "POST", body: blob }))
      .rejects.toMatchObject({ name: "AbortError" });
    // Wait until disclosure completes and encoding starts before switching.
    await waitFor(() => expect(calls.some(c => c.origin === A && c.path === "/api/workspace/disclosure")).toBe(true));
    await moveTo("Lab B");
    releaseEncoding(new Uint8Array([37, 80, 68, 70]).buffer);
    await upload;
    expect(apiSpy.mock.calls.filter(([req]) => req.path === "/api/context/pdf")).toHaveLength(0);
  });

  it("still blocks dispatch before IPC when abortOnSessionChange is false", async () => {
    if (kind !== "desktop") return;
    const apiSpy = vi.fn(window.baskrDesktop!.apiRequest);
    window.baskrDesktop!.apiRequest = apiSpy;
    let releaseEncoding!: (value: ArrayBuffer) => void;
    const pendingBytes = new Promise<ArrayBuffer>(resolve => { releaseEncoding = resolve; });
    const blob = new Blob(["pdf-bytes"], { type: "application/pdf" });
    Object.defineProperty(blob, "arrayBuffer", { value: () => pendingBytes });

    await open(null);
    const scope = getSessionScope();
    const upload = expect(scopedRequest(
      scope,
      "/api/context/pdf",
      { method: "POST", body: blob },
      { abortOnSessionChange: false },
    )).rejects.toMatchObject({ name: "AbortError" });
    await waitFor(() => expect(calls.some(c => c.origin === A && c.path === "/api/workspace/disclosure")).toBe(true));
    fireEvent.click(screen.getByText("Log out"));
    expect(await screen.findByLabelText("Access token")).toBeInTheDocument();
    releaseEncoding(new Uint8Array([37, 80, 68, 70]).buffer);
    await upload;
    expect(apiSpy.mock.calls.filter(([req]) => req.path === "/api/context/pdf")).toHaveLength(0);
  });

  it("shows the recovery banner when sign-out happens while desktop persistence is pending", async () => {
    if (kind !== "desktop") return;
    let releaseWrite!: () => void;
    const pendingWrite = new Promise<void>(resolve => { releaseWrite = resolve; });
    const originalSet = window.baskrDesktop!.setToken;
    window.baskrDesktop!.setToken = async (id, token, origin) => {
      await pendingWrite;
      await originalSet(id, token, origin);
    };
    replies["/api/auth/rotate"] = { token: "a-rotated-pending" };
    await open(<UsagePanel />);
    fireEvent.click(screen.getByText("Rotate access token"));
    await waitFor(() => expect(calls.some(c => c.path === "/api/auth/rotate")).toBe(true));
    await settle();
    fireEvent.click(screen.getByText("Log out"));
    expect(await screen.findByLabelText("Access token")).toBeInTheDocument();
    releaseWrite();
    await waitFor(() => expect(stored("a")).toBeNull());
    const banner = await screen.findByRole("alertdialog", { name: "Save your new access token" });
    expect(banner.textContent).toContain("a-rotated-pending");
    expect(banner.textContent).toContain("not saved on this device");
  });

  it("shows the recovery banner when desktop encrypted storage rejects the rotated token", async () => {
    if (kind !== "desktop") return;
    window.baskrDesktop!.setToken = async () => { throw new Error("keychain locked"); };
    replies["/api/auth/rotate"] = { token: "a-rotated-unsaved" };
    await open(<UsagePanel />);
    fireEvent.click(screen.getByText("Rotate access token"));
    const banner = await screen.findByRole("alertdialog", { name: "Save your new access token" });
    expect(banner.textContent).toContain("a-rotated-unsaved");
    expect(banner.textContent).toContain("not saved on this device");
  });

  it("shows the recovery banner when opening Switch server unmounts the usage panel", async () => {
    replies["/api/auth/rotate"] = { token: "a-rotated-connect" };
    await open(<UsagePanel />);
    fireEvent.click(screen.getByText("Rotate access token"));
    expect(await screen.findByText("a-rotated-connect")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Switch server"));
    const banner = await screen.findByRole("alertdialog", { name: "Save your new access token" });
    expect(banner.textContent).toContain("a-rotated-connect");
    fireEvent.click(screen.getByRole("button", { name: "I have saved it" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  });

  it("preserves a newer remembered token when openSaved fails with 401 or resolves late with 200", async () => {
    if (kind !== "browser") return;
    // Case 1: delayed 401 must not delete another tab's newer remembered token.
    let releaseSession!: (value: unknown) => void;
    vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
      const { origin, pathname, search } = new URL(input, "https://site.example.org");
      if (origin === B && pathname === "/api/auth/session") {
        await new Promise(done => { releaseSession = done; });
        return Response.json({}, { status: 401 });
      }
      const { status, body } = await answer({
        origin, path: pathname + search, method: init?.method ?? "GET", body: String(init?.body ?? ""),
        token: new Headers(init?.headers).get("Authorization")?.replace("Bearer ", "") ?? null,
      });
      return Response.json(body, { status });
    }));
    await open(null);
    fireEvent.click(screen.getByText("Switch server"));
    fireEvent.click(await screen.findByRole("button", { name: "Lab B" }));
    fireEvent.click(await screen.findByRole("button", { name: "Use saved sign-in" }));
    await waitFor(() => expect(releaseSession).toBeDefined());
    localStorage.setItem(`${AUTH_TOKEN_KEY}:${B}`, "b-newer-tab");
    releaseSession(undefined);
    await screen.findByText(/no longer accepted/i);
    expect(localStorage.getItem(`${AUTH_TOKEN_KEY}:${B}`)).toBe("b-newer-tab");

    // Case 2: delayed 200 must not overwrite another tab's newer remembered token.
    let releaseOk!: (value: unknown) => void;
    localStorage.setItem(`${AUTH_TOKEN_KEY}:${B}`, "b-old");
    vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
      const { origin, pathname, search } = new URL(input, "https://site.example.org");
      if (origin === B && pathname === "/api/auth/session") {
        await new Promise(done => { releaseOk = done; });
        return Response.json({ tenant: { id: B, name: "Lab B", kind: "lab" } }, { status: 200 });
      }
      const { status, body } = await answer({
        origin, path: pathname + search, method: init?.method ?? "GET", body: String(init?.body ?? ""),
        token: new Headers(init?.headers).get("Authorization")?.replace("Bearer ", "") ?? null,
      });
      return Response.json(body, { status });
    }));
    fireEvent.click(screen.getByRole("button", { name: "Use saved sign-in" }));
    await waitFor(() => expect(releaseOk).toBeDefined());
    localStorage.setItem(`${AUTH_TOKEN_KEY}:${B}`, "b-newest-tab");
    releaseOk(undefined);
    await screen.findByText(/saved sign-in changed/i);
    expect(localStorage.getItem(`${AUTH_TOKEN_KEY}:${B}`)).toBe("b-newest-tab");
  });

  it("keeps both recovery records when rotations on A and B overlap", async () => {
    let releaseA!: (body: unknown) => void;
    let releaseB!: (body: unknown) => void;
    const heldByOrigin: Record<string, Promise<unknown>> = {
      [A]: new Promise(done => { releaseA = done; }),
      [B]: new Promise(done => { releaseB = done; }),
    };
    const origFetch = globalThis.fetch;
    if (kind === "browser") {
      vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
        const { origin, pathname } = new URL(input, "https://site.example.org");
        if (pathname === "/api/auth/rotate" && origin in heldByOrigin) {
          return Response.json(await heldByOrigin[origin], { status: 200 });
        }
        return (origFetch as typeof fetch)(input, init);
      }));
    } else {
      const origApi = window.baskrDesktop!.apiRequest;
      window.baskrDesktop!.apiRequest = async (req: BaskrDesktopApiRequest) => {
        if (req.path === "/api/auth/rotate" && req.serverUrl in heldByOrigin) {
          const body = await heldByOrigin[req.serverUrl];
          return { status: 200, statusText: "", headers: {}, bodyBase64: btoa(JSON.stringify(body)) };
        }
        return origApi(req);
      };
    }

    await open(null);
    const scopeA = getSessionScope();
    const rotateA = rotateSessionToken(scopeA);
    fireEvent.click(screen.getByText("Log out"));
    expect(await screen.findByLabelText("Access token")).toBeInTheDocument();

    // Sign into Lab B and start a second rotation before A responds.
    fireEvent.click(screen.getByRole("button", { name: "Lab B" }));
    fireEvent.click(await screen.findByRole("button", { name: "Use saved sign-in" }));
    await screen.findByText("On Lab B");
    const scopeB = getSessionScope();
    const rotateB = rotateSessionToken(scopeB);
    fireEvent.click(screen.getByText("Log out"));
    expect(await screen.findByLabelText("Access token")).toBeInTheDocument();

    releaseA({ token: "a-overlap-token" });
    await rotateA;
    releaseB({ token: "b-overlap-token" });
    await rotateB;

    await waitFor(() => {
      const banners = screen.getAllByRole("alertdialog", { name: "Save your new access token" });
      expect(banners).toHaveLength(2);
      const joined = banners.map(b => b.textContent).join("\n");
      expect(joined).toContain("a-overlap-token");
      expect(joined).toContain("b-overlap-token");
    });

    // Dismissing one leaves the other intact.
    const buttons = screen.getAllByRole("button", { name: "I have saved it" });
    fireEvent.click(buttons[0]);
    await waitFor(() => {
      const banners = screen.getAllByRole("alertdialog", { name: "Save your new access token" });
      expect(banners).toHaveLength(1);
      expect(banners[0].textContent).toContain("b-overlap-token");
    });
  });

  it("does not resurrect a dismissed recovery banner when a pending desktop write finishes", async () => {
    if (kind !== "desktop") return;
    let releaseWrite!: () => void;
    const pendingWrite = new Promise<void>(resolve => { releaseWrite = resolve; });
    const originalSet = window.baskrDesktop!.setToken;
    window.baskrDesktop!.setToken = async (id, token, origin) => {
      await pendingWrite;
      await originalSet(id, token, origin);
    };
    replies["/api/auth/rotate"] = { token: "a-rotated-dismissed" };
    await open(<UsagePanel />);
    fireEvent.click(screen.getByText("Rotate access token"));
    await waitFor(() => expect(calls.some(c => c.path === "/api/auth/rotate")).toBe(true));
    await settle();
    fireEvent.click(screen.getByText("Log out"));
    const banner = await screen.findByRole("alertdialog", { name: "Save your new access token" });
    expect(banner.textContent).toContain("a-rotated-dismissed");
    fireEvent.click(screen.getByRole("button", { name: "I have saved it" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    releaseWrite();
    await settle();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("shows the recovery banner when browser storage throws QuotaExceededError", async () => {
    if (kind !== "browser") return;
    replies["/api/auth/rotate"] = { token: "a-rotated-quota" };
    await open(<UsagePanel />);
    const setItemSpy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("Storage full", "QuotaExceededError");
    });
    try {
      fireEvent.click(screen.getByText("Rotate access token"));
      const banner = await screen.findByRole("alertdialog", { name: "Save your new access token" });
      expect(banner.textContent).toContain("a-rotated-quota");
      expect(banner.textContent).toContain("not saved on this device");
      expect(screen.queryByText("Could not rotate the token.")).not.toBeInTheDocument();
    } finally {
      setItemSpy.mockRestore();
    }
  });

  it("preserves a newer session-only token when openSaved resolves late with 200", async () => {
    if (kind !== "browser") return;
    localStorage.clear();
    localStorage.setItem(CLIENT_STATE_KEY, JSON.stringify({ activeServerId: "a", servers }));
    sessionStorage.setItem(`${AUTH_TOKEN_KEY}:${A}`, "a-token");
    sessionStorage.setItem(`${AUTH_TOKEN_KEY}:${B}`, "b-session-old");

    let releaseOk!: (value: unknown) => void;
    vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
      const { origin, pathname, search } = new URL(input, "https://site.example.org");
      if (origin === B && pathname === "/api/auth/session") {
        await new Promise(done => { releaseOk = done; });
        return Response.json({ tenant: { id: B, name: "Lab B", kind: "lab" } }, { status: 200 });
      }
      const { status, body } = await answer({
        origin, path: pathname + search, method: init?.method ?? "GET", body: String(init?.body ?? ""),
        token: new Headers(init?.headers).get("Authorization")?.replace("Bearer ", "") ?? null,
      });
      return Response.json(body, { status });
    }));
    await open(null);
    fireEvent.click(screen.getByText("Switch server"));
    fireEvent.click(await screen.findByRole("button", { name: "Lab B" }));
    fireEvent.click(await screen.findByRole("button", { name: "Use saved sign-in" }));
    await waitFor(() => expect(releaseOk).toBeDefined());
    // Simulate a rotation replacing the session-only token while validation was pending.
    sessionStorage.setItem(`${AUTH_TOKEN_KEY}:${B}`, "b-session-rotated");
    releaseOk(undefined);
    await screen.findByText(/saved sign-in changed/i);
    expect(sessionStorage.getItem(`${AUTH_TOKEN_KEY}:${B}`)).toBe("b-session-rotated");
  });

  it("updates recovery banner to not saved if the user logs out after a successful rotation", async () => {
    replies["/api/auth/rotate"] = { token: "a-rotated-then-logout" };
    await open(<UsagePanel />);
    fireEvent.click(screen.getByText("Rotate access token"));
    expect(await screen.findByText("a-rotated-then-logout")).toBeInTheDocument();
    await waitFor(() => expect(stored("a")).toBe("a-rotated-then-logout"));
    fireEvent.click(screen.getByText("Log out"));
    const banner = await screen.findByRole("alertdialog", { name: "Save your new access token" });
    expect(banner.textContent).toContain("a-rotated-then-logout");
    expect(banner.textContent).toContain("not saved on this device");
  });

  it("shows the recovery banner when browser storage throws SecurityError on read after rotation", async () => {
    if (kind !== "browser") return;
    localStorage.removeItem(`${AUTH_TOKEN_KEY}:${A}`);
    sessionStorage.setItem(`${AUTH_TOKEN_KEY}:${A}`, "a-token");
    const release = hold("/api/auth/rotate");
    await open(<UsagePanel />);
    fireEvent.click(screen.getByText("Rotate access token"));
    await waitFor(() => expect(calls.some(c => c.path === "/api/auth/rotate")).toBe(true));
    const getItemSpy = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("Access denied", "SecurityError");
    });
    try {
      release({ token: "a-rotated-secerr" });
      const banner = await screen.findByRole("alertdialog", { name: "Save your new access token" });
      expect(banner.textContent).toContain("a-rotated-secerr");
      expect(banner.textContent).toContain("not saved on this device");
      expect(getPendingRotatedTokens()).toEqual([
        expect.objectContaining({
          token: "a-rotated-secerr",
          saved: false,
          switched: true,
          saving: false,
        }),
      ]);
      expect(screen.queryByText("Could not rotate the token.")).not.toBeInTheDocument();
    } finally {
      getItemSpy.mockRestore();
    }
  });

  it("retires a revoked rotated token on successive rotation while preserving unrelated workspaces", async () => {
    accepted[A].push("a-ws1-rot", "a-ws2-tok1", "a-ws2-tok2", "a-ws2-tok3");
    const releaseWs1 = hold("/api/auth/rotate");
    await open(<UsagePanel />);
    fireEvent.click(screen.getByText("Rotate access token"));
    await waitFor(() => expect(calls.some(c => c.path === "/api/auth/rotate")).toBe(true));
    fireEvent.click(screen.getByText("Log out"));
    expect(await screen.findByLabelText("Access token")).toBeInTheDocument();
    releaseWs1({ token: "a-ws1-rot" });
    await screen.findByText("a-ws1-rot");

    // Sign into a second workspace on the same server and rotate twice without acknowledging.
    fireEvent.change(screen.getByLabelText("Access token"), { target: { value: "a-ws2-tok1" } });
    const remember = screen.getByLabelText<HTMLInputElement>("Keep me signed in on this device");
    if (!remember.checked) fireEvent.click(remember);
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await screen.findByText("On Lab A");

    replies["/api/auth/rotate"] = { token: "a-ws2-tok2" };
    fireEvent.click(screen.getByText("Rotate access token"));
    expect(await screen.findByText("a-ws2-tok2")).toBeInTheDocument();
    await waitFor(() => expect(stored("a")).toBe("a-ws2-tok2"));

    // Return to Lab A via Switch server so UsagePanel remounts.
    fireEvent.click(screen.getByText("Switch server"));
    fireEvent.click(await screen.findByRole("button", { name: "Lab A" }));
    fireEvent.click(await screen.findByRole("button", { name: "Use saved sign-in" }));
    await screen.findByText("On Lab A");

    replies["/api/auth/rotate"] = { token: "a-ws2-tok3" };
    fireEvent.click(screen.getByText("Rotate access token"));
    expect(await screen.findByText("a-ws2-tok3")).toBeInTheDocument();
    await waitFor(() => expect(stored("a")).toBe("a-ws2-tok3"));

    fireEvent.click(screen.getByText("Log out"));
    await waitFor(() => {
      const banners = screen.getAllByRole("alertdialog", { name: "Save your new access token" });
      expect(banners).toHaveLength(2);
      const joined = banners.map(b => b.textContent).join("\n");
      expect(joined).toContain("a-ws1-rot");
      expect(joined).toContain("a-ws2-tok3");
      expect(joined).not.toContain("a-ws2-tok2");
    });
  });

  it("clears UsagePanel when the recovery banner is acknowledged", async () => {
    if (kind !== "browser") return;
    replies["/api/auth/rotate"] = { token: "a-rotated-shared-ack" };
    await open(<UsagePanel />);
    const setItemSpy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("Storage full", "QuotaExceededError");
    });
    try {
      fireEvent.click(screen.getByText("Rotate access token"));
      const banner = await screen.findByRole("alertdialog", { name: "Save your new access token" });
      expect(screen.getAllByText("a-rotated-shared-ack")).toHaveLength(2);
      fireEvent.click(within(banner).getByRole("button", { name: "I have saved it" }));
      await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
      expect(screen.queryByText("a-rotated-shared-ack")).not.toBeInTheDocument();
      expect(screen.getByText("Rotate access token")).toBeInTheDocument();
    } finally {
      setItemSpy.mockRestore();
    }
  });

  it("retires a revoked recovery token on 401 while keeping unrelated workspaces and newer tokens", async () => {
    accepted[A].push("a-ws-other-rot", "a-ws2-t0", "a-ws2-t1", "a-ws2-t2");
    const releaseOther = hold("/api/auth/rotate");
    await open(<UsagePanel />);
    fireEvent.click(screen.getByText("Rotate access token"));
    await waitFor(() => expect(calls.some(c => c.path === "/api/auth/rotate")).toBe(true));
    fireEvent.click(screen.getByText("Log out"));
    expect(await screen.findByLabelText("Access token")).toBeInTheDocument();
    releaseOther({ token: "a-ws-other-rot" });
    await screen.findByText("a-ws-other-rot");

    fireEvent.change(screen.getByLabelText("Access token"), { target: { value: "a-ws2-t0" } });
    const remember = screen.getByLabelText<HTMLInputElement>("Keep me signed in on this device");
    if (!remember.checked) fireEvent.click(remember);
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await screen.findByText("On Lab A");

    replies["/api/auth/rotate"] = { token: "a-ws2-t1" };
    fireEvent.click(screen.getByText("Rotate access token"));
    expect(await screen.findByText("a-ws2-t1")).toBeInTheDocument();
    await waitFor(() => expect(stored("a")).toBe("a-ws2-t1"));

    const staleScope = getSessionScope();
    if (kind === "browser") {
      // Simulate Tab B rotating t1 -> t2 in localStorage.
      localStorage.setItem(`${AUTH_TOKEN_KEY}:${A}`, "a-ws2-t2");
    }
    signOutForSession(staleScope);
    expect(await screen.findByLabelText("Access token")).toBeInTheDocument();
    await settle();
    expect(getPendingRotatedTokens().map(item => item.token)).toEqual(["a-ws-other-rot"]);
    const banners = screen.getAllByRole("alertdialog", { name: "Save your new access token" });
    expect(banners).toHaveLength(1);
    expect(banners[0].textContent).toContain("a-ws-other-rot");
    expect(banners[0].textContent).not.toContain("a-ws2-t1");
    if (kind === "browser") {
      expect(localStorage.getItem(`${AUTH_TOKEN_KEY}:${A}`)).toBe("a-ws2-t2");
    }
  });

  it("retires a revoked recovery token across tabs using hashed storage digests", async () => {
    if (kind !== "browser") return;
    accepted[A].push("a-ct-other", "a-ct-t0", "a-ct-t1");
    const releaseOther = hold("/api/auth/rotate");
    await open(<UsagePanel />);
    fireEvent.click(screen.getByText("Rotate access token"));
    await waitFor(() => expect(calls.some(c => c.path === "/api/auth/rotate")).toBe(true));
    fireEvent.click(screen.getByText("Log out"));
    expect(await screen.findByLabelText("Access token")).toBeInTheDocument();
    releaseOther({ token: "a-ct-other" });
    await screen.findByText("a-ct-other");

    fireEvent.change(screen.getByLabelText("Access token"), { target: { value: "a-ct-t0" } });
    const remember = screen.getByLabelText<HTMLInputElement>("Keep me signed in on this device");
    if (!remember.checked) fireEvent.click(remember);
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await screen.findByText("On Lab A");

    replies["/api/auth/rotate"] = { token: "a-ct-t1" };
    fireEvent.click(screen.getByText("Rotate access token"));
    expect(await screen.findByText("a-ct-t1")).toBeInTheDocument();
    await waitFor(() => expect(stored("a")).toBe("a-ct-t1"));

    // First rotation recorded only a hash digest, never the plaintext token.
    const rawBefore = localStorage.getItem(AUTH_REVOKED_KEY) ?? "";
    expect(rawBefore).not.toBe("");
    expect(rawBefore).not.toContain("a-ct-t0");
    expect(rawBefore).not.toContain("a-ct-t1");

    // Simulate Tab B rotating a-ct-t1 -> a-ct-t2 and writing its hashed invalidation.
    const existing = JSON.parse(rawBefore);
    localStorage.setItem(
      AUTH_REVOKED_KEY,
      JSON.stringify([...existing, { serverUrl: A, digest: revokedTokenDigest(A, "a-ct-t1") }]),
    );
    window.dispatchEvent(new StorageEvent("storage", { key: AUTH_REVOKED_KEY }));

    await waitFor(() => expect(screen.queryByText("a-ct-t1")).not.toBeInTheDocument());
    expect(screen.getByText("Rotate access token")).toBeInTheDocument();
    expect(screen.getByText("a-ct-other")).toBeInTheDocument();
    expect(getPendingRotatedTokens().map(item => item.token)).toEqual(["a-ct-other"]);
    const rawAfter = localStorage.getItem(AUTH_REVOKED_KEY) ?? "";
    expect(rawAfter).not.toContain("a-ct-t0");
    expect(rawAfter).not.toContain("a-ct-t1");
  });

  it("re-enables the rotate button and shows an error when getSessionScope throws SecurityError", async () => {
    if (kind !== "browser") return;
    await open(<UsagePanel />);
    const getItemSpy = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("Access denied", "SecurityError");
    });
    try {
      const before = calls.filter(c => c.path === "/api/auth/rotate").length;
      fireEvent.click(screen.getByText("Rotate access token"));
      expect(await screen.findByText("Could not rotate the token.")).toBeInTheDocument();
      const button = screen.getByText("Rotate access token") as HTMLButtonElement;
      expect(button.disabled).toBe(false);
      expect(calls.filter(c => c.path === "/api/auth/rotate")).toHaveLength(before);
    } finally {
      getItemSpy.mockRestore();
    }
  });

  it("retires a revoked recovery token when a delayed 401 arrives after logout", async () => {
    accepted[A].push("a-m15-other", "a-m15-t0", "a-m15-t1");
    const releaseOther = hold("/api/auth/rotate");
    await open(<UsagePanel />);
    fireEvent.click(screen.getByText("Rotate access token"));
    await waitFor(() => expect(calls.some(c => c.path === "/api/auth/rotate")).toBe(true));
    fireEvent.click(screen.getByText("Log out"));
    expect(await screen.findByLabelText("Access token")).toBeInTheDocument();
    releaseOther({ token: "a-m15-other" });
    await screen.findByText("a-m15-other");

    fireEvent.change(screen.getByLabelText("Access token"), { target: { value: "a-m15-t0" } });
    const remember = screen.getByLabelText<HTMLInputElement>("Keep me signed in on this device");
    if (!remember.checked) fireEvent.click(remember);
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await screen.findByText("On Lab A");

    replies["/api/auth/rotate"] = { token: "a-m15-t1" };
    fireEvent.click(screen.getByText("Rotate access token"));
    expect(await screen.findByText("a-m15-t1")).toBeInTheDocument();
    await waitFor(() => expect(stored("a")).toBe("a-m15-t1"));

    // Remount UsagePanel via Switch server -> Lab A.
    fireEvent.click(screen.getByText("Switch server"));
    fireEvent.click(await screen.findByRole("button", { name: "Lab A" }));
    fireEvent.click(await screen.findByRole("button", { name: "Use saved sign-in" }));
    await screen.findByText("On Lab A");

    // Hold the next rotation request so it returns HTTP 401 after logout.
    let release401!: () => void;
    let rotateStarted!: () => void;
    const started = new Promise<void>(resolve => { rotateStarted = resolve; });
    const wait401 = new Promise<void>(resolve => { release401 = resolve; });
    if (kind === "browser") {
      const origFetch = globalThis.fetch;
      vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
        const { origin, pathname } = new URL(input, "https://site.example.org");
        if (origin === A && pathname === "/api/auth/rotate") {
          rotateStarted();
          await wait401;
          return Response.json({}, { status: 401 });
        }
        return (origFetch as typeof fetch)(input, init);
      }));
    } else {
      const origApi = window.baskrDesktop!.apiRequest;
      window.baskrDesktop!.apiRequest = async (req: BaskrDesktopApiRequest) => {
        if (req.serverUrl === A && req.path === "/api/auth/rotate") {
          rotateStarted();
          await wait401;
          return { status: 401, statusText: "Unauthorized", headers: {}, bodyBase64: btoa("{}") };
        }
        return origApi(req);
      };
    }

    fireEvent.click(screen.getByText("Rotate access token"));
    await started;
    fireEvent.click(screen.getByText("Log out"));
    expect(await screen.findByLabelText("Access token")).toBeInTheDocument();
    expect(await screen.findByText("a-m15-t1")).toBeInTheDocument();

    release401();
    await waitFor(() => expect(getPendingRotatedTokens().map(item => item.token)).toEqual(["a-m15-other"]));
    const banners = screen.getAllByRole("alertdialog", { name: "Save your new access token" });
    expect(banners).toHaveLength(1);
    expect(banners[0].textContent).toContain("a-m15-other");
    expect(banners[0].textContent).not.toContain("a-m15-t1");
  });

  it("retires a revoked recovery token when manual sign-in rejects it with 401", async () => {
    accepted[A].push("a-m16-other", "a-m16-t0");
    const releaseOther = hold("/api/auth/rotate");
    await open(<UsagePanel />);
    fireEvent.click(screen.getByText("Rotate access token"));
    await waitFor(() => expect(calls.some(c => c.path === "/api/auth/rotate")).toBe(true));
    fireEvent.click(screen.getByText("Log out"));
    expect(await screen.findByLabelText("Access token")).toBeInTheDocument();
    releaseOther({ token: "a-m16-other" });
    await screen.findByText("a-m16-other");

    fireEvent.change(screen.getByLabelText("Access token"), { target: { value: "a-m16-t0" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await screen.findByText("On Lab A");

    // Deliberately omit a-m16-revoked from accepted[A] so manual sign-in gets 401.
    replies["/api/auth/rotate"] = { token: "a-m16-revoked" };
    fireEvent.click(screen.getByText("Rotate access token"));
    expect(await screen.findByText("a-m16-revoked")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Log out"));
    expect(await screen.findByLabelText("Access token")).toBeInTheDocument();
    expect(screen.getAllByRole("alertdialog", { name: "Save your new access token" })).toHaveLength(2);

    fireEvent.change(screen.getByLabelText("Access token"), { target: { value: "a-m16-revoked" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("That access token was not accepted.")).toBeInTheDocument();
    await waitFor(() => expect(getPendingRotatedTokens().map(item => item.token)).toEqual(["a-m16-other"]));
    const banners = screen.getAllByRole("alertdialog", { name: "Save your new access token" });
    expect(banners).toHaveLength(1);
    expect(banners[0].textContent).toContain("a-m16-other");
    expect(banners[0].textContent).not.toContain("a-m16-revoked");
  });
});
