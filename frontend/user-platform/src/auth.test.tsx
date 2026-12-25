import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  AUTH_TOKEN_KEY,
  AuthProvider,
  getAuthToken,
  setAuthToken,
  useAuth,
  validateAuthToken,
} from "./auth";
import { CLIENT_STATE_KEY, getSavedServers, type BaskrDesktopApiRequest, type ClientState } from "./clientConfig";

const session = {
  tenant: { id: "lab-a", name: "Protein Lab", kind: "lab" as const },
};

function response(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: vi.fn().mockResolvedValue(body),
    text: vi.fn().mockResolvedValue(JSON.stringify(body)),
  } as unknown as Response;
}

describe("frontend token authentication", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn());
  });

  it("validates a bearer token without storing it", async () => {
    vi.mocked(fetch).mockResolvedValue(response(session));

    await expect(validateAuthToken("secret-token")).resolves.toEqual(session);
    expect(fetch).toHaveBeenCalledWith("/api/auth/session", expect.objectContaining({
      headers: { Authorization: "Bearer secret-token" },
    }));
    expect(getAuthToken()).toBeNull();
  });

  it("shows a useful error for a rejected token", async () => {
    vi.mocked(fetch).mockResolvedValue(response({ detail: "Unauthorized" }, 401));

    await expect(validateAuthToken("bad-token")).rejects.toThrow(
      "That access token was not accepted.",
    );
  });

  it("supports the currently deployed backend during the endpoint rollout", async () => {
    vi.mocked(fetch)
      .mockResolvedValueOnce(response({ detail: "Not Found" }, 404))
      .mockResolvedValueOnce(response({ items: [] }));

    await expect(validateAuthToken("existing-token")).resolves.toEqual({
      tenant: { id: "authenticated", name: "Researcher", kind: "lab" },
    });
    expect(fetch).toHaveBeenNthCalledWith(2, "/api/context", expect.objectContaining({
      headers: { Authorization: "Bearer existing-token" },
    }));
  });

  it("opens the local workspace anonymously under the server's own name for it", async () => {
    vi.mocked(fetch).mockResolvedValue(response({ tenant: { id: "default", name: "Default", kind: "lab" } }));
    render(<AuthProvider><Workspace /></AuthProvider>);
    expect(await screen.findByText("Workspace Default on this site")).toBeInTheDocument();
    expect(screen.getByText("Local mode")).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledWith("/api/auth/session", expect.objectContaining({ headers: undefined }));
  });

  it("shows the landing page to a new visitor when the server is unreachable", async () => {
    window.location.hash = "";
    vi.mocked(fetch).mockRejectedValue(new TypeError("offline"));
    render(<AuthProvider>Workspace</AuthProvider>);
    expect(await screen.findByRole("heading", { level: 1 })).toHaveTextContent("New papers");
    expect(screen.queryByText("Cannot reach the baskr backend")).not.toBeInTheDocument();
  });

  it("asks for a server address when the site is only a static page", async () => {
    window.location.hash = "#/connect";
    vi.mocked(fetch).mockImplementation(async () => new Response("<!doctype html>", { headers: { "Content-Type": "text/html" } }));
    render(<AuthProvider>Workspace</AuthProvider>);
    fireEvent.change(await screen.findByLabelText("Access token"), { target: { value: "secret" } });
    expect(screen.queryByText(/could not be reached/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "This site's server" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("Enter a baskr server URL.")).toBeInTheDocument();
    expect(JSON.stringify(vi.mocked(fetch).mock.calls)).not.toContain("secret");
  });

  it("can retry an unreachable backend", async () => {
    window.location.hash = "#/saved";
    vi.mocked(fetch).mockRejectedValueOnce(new TypeError("offline")).mockResolvedValue(response(session));
    render(<AuthProvider>Workspace</AuthProvider>);
    expect(await screen.findByText("Cannot reach the baskr backend")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Retry"));
    expect(await screen.findByText("Workspace")).toBeInTheDocument();
  });

  it("shows the landing page to a signed-out visitor", async () => {
    window.location.hash = "";
    vi.mocked(fetch).mockResolvedValue(response({}, 401));
    render(
      <AuthProvider>
        <p>Private workspace</p>
      </AuthProvider>,
    );

    expect(
      await screen.findByRole("heading", { level: 1, name: /read against your questions/i }),
    ).toBeInTheDocument();
    expect(screen.queryByText("Private workspace")).not.toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: "Sign in" })[0]).toHaveAttribute("href", "#/signin");
  });

  it("gates the app, then stores a validated token for the tab", async () => {
    window.location.hash = "#/signin";
    vi.mocked(fetch).mockResolvedValueOnce(response({}, 401)).mockResolvedValue(response(session));
    render(
      <AuthProvider>
        <p>Private workspace</p>
      </AuthProvider>,
    );

    const input = await screen.findByLabelText("Access token");
    fireEvent.change(input, { target: { value: "secret-token" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));

    expect(await screen.findByText("Private workspace")).toBeInTheDocument();
    expect(window.sessionStorage.getItem(AUTH_TOKEN_KEY)).toBe("secret-token");
    expect(window.location.hash).toBe("#/");
  });

  it("restores an existing tab token after checking it", async () => {
    window.sessionStorage.setItem(AUTH_TOKEN_KEY, "saved-token");
    vi.mocked(fetch).mockResolvedValueOnce(response({}, 401)).mockResolvedValue(response(session));
    render(
      <AuthProvider>
        <p>Restored workspace</p>
      </AuthProvider>,
    );

    await waitFor(() =>
      expect(screen.getByText("Restored workspace")).toBeInTheDocument(),
    );
    expect(fetch).toHaveBeenCalledWith("/api/auth/session", expect.objectContaining({
      headers: { Authorization: "Bearer saved-token" },
    }));
  });
});

it("redeems a linked invite and requires saving the token before sign-in", async () => {
  window.location.hash = "#/invite/pilot-code";
  sessionStorage.clear();
  localStorage.clear();
  vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(response({}, 401))
    .mockResolvedValueOnce(response({ token: "new-secret" })).mockResolvedValueOnce(response(session)));
  render(<AuthProvider>Invited workspace</AuthProvider>);
  expect(await screen.findByLabelText("Invite code")).toHaveValue("pilot-code");
  fireEvent.change(screen.getByLabelText("Workspace name"), { target: { value: "Research" } });
  fireEvent.click(screen.getByText("Redeem invite"));
  expect(await screen.findByText("new-secret")).toBeInTheDocument();
  expect(getAuthToken()).toBeNull();
  expect(screen.queryByText("Invited workspace")).not.toBeInTheDocument();
  fireEvent.click(screen.getByLabelText("Keep me signed in on this device"));
  fireEvent.click(screen.getByText("I have saved it"));
  expect(await screen.findByText("Invited workspace")).toBeInTheDocument();
  expect(localStorage.getItem(AUTH_TOKEN_KEY)).toBe("new-secret");
  expect(screen.queryByText("new-secret")).not.toBeInTheDocument();
  localStorage.clear();
});

const labServer = { id: "lab", name: "Lab", url: "https://lab.example.org" };
const labKey = `${AUTH_TOKEN_KEY}:${labServer.url}`;
const bearer = (init?: RequestInit) => new Headers(init?.headers).get("Authorization");

function Workspace() {
  const { session, activeServer, switchServer, signOut, localMode } = useAuth();
  return <>
    {localMode && <p>Local mode</p>}
    <p>{`Workspace ${session.tenant.name} on ${activeServer?.name ?? "this site"}`}</p>
    <button onClick={switchServer}>Switch server</button>
    {signOut && <button onClick={signOut}>Log out</button>}
  </>;
}

describe("more than one server in the browser", () => {
  /** Each server accepts only its own token. */
  const accepted: Record<string, string> = { "": "site-token", [labServer.url]: "lab-token" };
  let seen: { url: string; token: string | null }[];

  beforeEach(() => {
    sessionStorage.clear();
    localStorage.clear();
    window.location.hash = "#/";
    seen = [];
    vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
      const [, origin, path] = input.match(/^(https?:\/\/[^/]+)?(\/.*)$/)!;
      seen.push({ url: origin ?? "", token: bearer(init) });
      if (path !== "/api/auth/session") return response({}, 404);
      return bearer(init) === `Bearer ${accepted[origin ?? ""]}` ? response(session) : response({}, 401);
    }));
  });
  afterEach(() => localStorage.clear());

  it("switches servers without sending one server's token to another", async () => {
    sessionStorage.setItem(AUTH_TOKEN_KEY, "site-token");
    render(<AuthProvider><Workspace /></AuthProvider>);
    fireEvent.click(await screen.findByText("Switch server"));
    expect(window.location.hash).toBe("#/connect");
    expect(await screen.findByRole("link", { name: "Back to Protein Lab" })).toHaveAttribute("href", "#/");

    fireEvent.change(screen.getByLabelText("Server URL or connection link"), { target: { value: labServer.url } });
    fireEvent.change(screen.getByLabelText("Access token"), { target: { value: "lab-token" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("Workspace Protein Lab on lab.example.org")).toBeInTheDocument();
    expect(window.location.hash).toBe("#/");
    expect(getAuthToken()).toBe("lab-token");
    expect(sessionStorage.getItem(AUTH_TOKEN_KEY)).toBe("site-token");

    fireEvent.click(screen.getByText("Switch server"));
    fireEvent.click(await screen.findByRole("button", { name: "This site's server" }));
    fireEvent.click(await screen.findByRole("button", { name: "Use saved sign-in" }));
    expect(await screen.findByText("Workspace Protein Lab on this site")).toBeInTheDocument();
    expect(seen.filter(call => call.url && call.token === "Bearer site-token")).toEqual([]);
    expect(seen.filter(call => !call.url && call.token === "Bearer lab-token")).toEqual([]);
  });

  const signInToLab = async (serverInfo: () => Promise<Response>) => {
    const answer = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation((input, init) =>
      String(input).endsWith("/api/server/info") ? serverInfo() : answer(input, init));
    window.location.hash = "#/connect?server=https%3A%2F%2Flab.example.org";
    render(<AuthProvider><Workspace /></AuthProvider>);
    fireEvent.change(await screen.findByLabelText("Access token"), { target: { value: "lab-token" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    // Signing in does not wait for the name.
    expect(await screen.findByText("Workspace Protein Lab on lab.example.org")).toBeInTheDocument();
  };

  it("names a server that was not tested once it has signed in", async () => {
    let answer!: (value: Response) => void;
    await signInToLab(() => new Promise(resolve => { answer = resolve; }));
    answer(response({ server_name: "Structural Lab" }));
    expect(await screen.findByText("Workspace Protein Lab on Structural Lab")).toBeInTheDocument();
    expect(getSavedServers()).toMatchObject([{ name: "Structural Lab", url: labServer.url }]);
    expect(getAuthToken()).toBe("lab-token");
    const lookup = vi.mocked(fetch).mock.calls.find(([input]) => String(input).endsWith("/api/server/info"))!;
    expect(JSON.stringify(lookup)).not.toContain("lab-token");
  });

  it("keeps what another tab saved while the name was on its way", async () => {
    let answer!: (value: Response) => void;
    await signInToLab(() => new Promise(resolve => { answer = resolve; }));
    const stored: ClientState = JSON.parse(localStorage.getItem(CLIENT_STATE_KEY)!);
    const other = { id: "other", name: "Other", url: "https://other.example.org" };
    localStorage.setItem(CLIENT_STATE_KEY, JSON.stringify({ activeServerId: "other", servers: [...stored.servers, other] }));
    answer(response({ server_name: "Structural Lab" }));
    expect(await screen.findByText("Workspace Protein Lab on Structural Lab")).toBeInTheDocument();
    expect(JSON.parse(localStorage.getItem(CLIENT_STATE_KEY)!)).toEqual({
      activeServerId: "other", servers: [{ ...stored.servers[0], name: "Structural Lab" }, other],
    });
  });

  it.each(["x".repeat(257), "bad\u0007name"])("ignores a server name the desktop app could not save", async name => {
    const info = vi.fn(async () => response({ server_name: name }));
    await signInToLab(info);
    await waitFor(() => expect(info).toHaveBeenCalled());
    await new Promise(resolve => setTimeout(resolve, 20));
    expect(getSavedServers()).toMatchObject([{ name: "lab.example.org" }]);
  });

  it("changes nothing when the new server rejects the token", async () => {
    sessionStorage.setItem(AUTH_TOKEN_KEY, "site-token");
    window.location.hash = "#/connect?server=https%3A%2F%2Flab.example.org";
    render(<AuthProvider><Workspace /></AuthProvider>);
    fireEvent.change(await screen.findByLabelText("Access token"), { target: { value: "wrong" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("not accepted");
    expect(getSavedServers()).toEqual([]);
    expect(getAuthToken()).toBe("site-token");
  });

  it("reopens the active server and forgets it with its token", async () => {
    localStorage.setItem(CLIENT_STATE_KEY, JSON.stringify({ activeServerId: "lab", servers: [labServer] }));
    localStorage.setItem(labKey, "lab-token");
    vi.spyOn(window, "confirm").mockReturnValue(true);
    render(<AuthProvider><Workspace /></AuthProvider>);
    expect(await screen.findByText("Workspace Protein Lab on Lab")).toBeInTheDocument();
    setAuthToken("rotated");
    expect(localStorage.getItem(labKey)).toBe("rotated");
    fireEvent.click(screen.getByText("Switch server"));
    fireEvent.click(await screen.findByRole("button", { name: "Remove Lab" }));
    expect(getSavedServers()).toEqual([]);
    expect([sessionStorage.getItem(labKey), localStorage.getItem(labKey)]).toEqual([null, null]);
    expect(screen.queryByText(/^Back to/)).not.toBeInTheDocument();
  });

  it("lets a visitor choose another server when this one is down", async () => {
    window.location.hash = "#/signin";
    vi.mocked(fetch).mockRejectedValue(new TypeError("offline"));
    render(<AuthProvider><Workspace /></AuthProvider>);
    expect(await screen.findByText(/This site's server could not be reached/)).toBeInTheDocument();
    expect(screen.getByLabelText("Server URL or connection link")).toBeInTheDocument();
  });

  it("does not report this site's server when the address names another one", async () => {
    window.location.hash = `#/connect?server=${encodeURIComponent("http://127.0.0.1:8000")}`;
    vi.mocked(fetch).mockRejectedValue(new TypeError("offline"));
    render(<AuthProvider><Workspace /></AuthProvider>);
    expect(await screen.findByDisplayValue("http://127.0.0.1:8000")).toBeInTheDocument();
    expect(screen.queryByText(/could not be reached/)).not.toBeInTheDocument();
  });
});

describe("desktop app", () => {
  let tokens: Record<string, string>;
  let openLink: (uri: string) => void;
  let reply: (req: BaskrDesktopApiRequest) => { status: number; body: unknown };

  function desktop(state: ClientState, pending: string | null = null) {
    const bridge = {
      isDesktop: true as const, platform: "win32", appVersion: "1.0.0",
      apiRequest: vi.fn(async (req: BaskrDesktopApiRequest) => {
        const { status, body } = reply(req);
        return { status, statusText: "", headers: {}, bodyBase64: btoa(JSON.stringify(body)) };
      }),
      cancelRequest: vi.fn(async () => {}),
      getState: vi.fn(async () => state),
      saveState: vi.fn(async () => {}),
      getToken: vi.fn(async (id: string, _origin: string) => tokens[id] ?? null),
      setToken: vi.fn(async (id: string, token: string, _origin: string) => { tokens[id] = token; }),
      clearToken: vi.fn(async (id: string) => { delete tokens[id]; }),
      getPendingConnectUri: vi.fn(async () => pending),
      onConnectUri: vi.fn((cb: (uri: string) => void) => { openLink = cb; return () => {}; }),
      openExternal: vi.fn(async () => {}),
    };
    window.baskrDesktop = bridge;
    return bridge;
  }

  beforeEach(() => {
    sessionStorage.clear();
    localStorage.clear();
    window.location.hash = "";
    tokens = {};
    vi.stubGlobal("fetch", vi.fn());
    reply = req => req.headers?.authorization === "Bearer lab-token"
      ? { status: 200, body: session } : { status: 401, body: {} };
  });
  afterEach(() => {
    delete window.baskrDesktop;
    window.location.hash = "";
  });

  it("starts on the connect screen, never the landing page", async () => {
    const bridge = desktop({ activeServerId: null, servers: [] });
    render(<AuthProvider><Workspace /></AuthProvider>);
    expect(await screen.findByLabelText("Server URL or connection link")).toHaveValue("");
    expect(screen.queryByText(/New papers/)).not.toBeInTheDocument();
    expect(bridge.apiRequest).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("keeps the token in the encrypted store and out of web storage", async () => {
    const bridge = desktop({ activeServerId: null, servers: [] });
    render(<AuthProvider><Workspace /></AuthProvider>);
    fireEvent.change(await screen.findByLabelText("Server URL or connection link"), { target: { value: labServer.url } });
    fireEvent.change(screen.getByLabelText("Access token"), { target: { value: "lab-token" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("Workspace Protein Lab on lab.example.org")).toBeInTheDocument();
    expect(getAuthToken()).toBe("lab-token");
    const [saved] = getSavedServers();
    await waitFor(() => expect(tokens).toEqual({ [saved.id]: "lab-token" }));
    expect(bridge.setToken).toHaveBeenLastCalledWith(saved.id, "lab-token", labServer.url);
    // Rotation passes no "remember" choice, but must not strand the new token.
    setAuthToken("rotated");
    await waitFor(() => expect(tokens).toEqual({ [saved.id]: "rotated" }));
    expect([sessionStorage.length, localStorage.length]).toEqual([0, 0]);
    fireEvent.click(screen.getByText("Log out"));
    await waitFor(() => expect(tokens).toEqual({}));
    expect(bridge.clearToken).toHaveBeenCalledWith(saved.id);
    expect(await screen.findByLabelText("Access token")).toBeInTheDocument();
  });

  it("does not store a token the person chose not to keep", async () => {
    const bridge = desktop({ activeServerId: "lab", servers: [labServer] });
    render(<AuthProvider><Workspace /></AuthProvider>);
    fireEvent.change(await screen.findByLabelText("Access token"), { target: { value: "lab-token" } });
    fireEvent.click(screen.getByLabelText("Keep me signed in on this device"));
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("Workspace Protein Lab on Lab")).toBeInTheDocument();
    expect(bridge.setToken).not.toHaveBeenCalled();
  });

  it("restores the stored token for the active server", async () => {
    tokens = { lab: "lab-token" };
    const bridge = desktop({ activeServerId: "lab", servers: [labServer] });
    render(<AuthProvider><Workspace /></AuthProvider>);
    expect(await screen.findByText("Workspace Protein Lab on Lab")).toBeInTheDocument();
    expect(bridge.getToken).toHaveBeenCalledWith("lab", labServer.url);
    expect(bridge.apiRequest.mock.calls.every(([req]) => req.serverUrl === labServer.url)).toBe(true);
  });

  it("offers another server when the active one is down", async () => {
    const bridge = desktop({ activeServerId: "lab", servers: [labServer] });
    bridge.apiRequest.mockRejectedValue(new Error("connection refused"));
    render(<AuthProvider><Workspace /></AuthProvider>);
    expect(await screen.findByText("Cannot reach the baskr backend")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Connect to another server" }));
    expect(await screen.findByLabelText("Server URL or connection link")).toHaveValue(labServer.url);
  });

  it("opens the link that started the app, and later links", async () => {
    desktop({ activeServerId: null, servers: [] }, "baskr://connect?server=https%3A%2F%2Flab.example.org&invite=first");
    render(<AuthProvider><Workspace /></AuthProvider>);
    expect(await screen.findByLabelText("Invite code")).toHaveValue("first");
    openLink("baskr://connect?server=https%3A%2F%2Fother.example.org&invite=second");
    await waitFor(() => expect(screen.getByLabelText("Invite code")).toHaveValue("second"));
    expect(screen.getByLabelText("Server URL or connection link")).toHaveValue("https://other.example.org");
  });

  it("keeps a newly issued token on screen when another link arrives", async () => {
    desktop({ activeServerId: null, servers: [] }, "baskr://connect?server=https%3A%2F%2Flab.example.org&invite=first");
    reply = () => ({ status: 200, body: { token: "only-copy" } });
    render(<AuthProvider><Workspace /></AuthProvider>);
    fireEvent.change(await screen.findByLabelText("Workspace name"), { target: { value: "Research" } });
    fireEvent.click(screen.getByRole("button", { name: "Redeem invite" }));
    await screen.findByText("only-copy");
    const moved = new Promise(done => window.addEventListener("hashchange", done, { once: true }));
    openLink("baskr://connect?server=https%3A%2F%2Fother.example.org&invite=second");
    await moved;
    expect(screen.getByText("only-copy")).toBeInTheDocument();
  });
});
