import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  apiFetch,
  buildConnectUri,
  CLIENT_STATE_KEY,
  connectHash,
  getActiveServer,
  getSavedServers,
  hydrateClientConfig,
  isLoopbackHost,
  normalizeServerUrl,
  openExternalLink,
  parseConnectionInput,
  probeServer,
  removeServerProfile,
  saveServerProfile,
  setActiveServer,
  type BaskrDesktopApiRequest,
  type BaskrDesktopApiResponse,
  type BaskrDesktopBridge,
} from "./clientConfig";

const lab = { id: "lab", name: "Lab", url: "https://lab.example.org" };

function desktop(overrides: Partial<Pick<BaskrDesktopBridge, "getState">> = {}) {
  const bridge = {
    isDesktop: true as const,
    platform: "win32",
    appVersion: "1.0.0",
    apiRequest: vi.fn<(req: BaskrDesktopApiRequest) => Promise<BaskrDesktopApiResponse>>(async () => ({
      status: 200, statusText: "OK", headers: { "content-type": "application/json" }, bodyBase64: btoa("{}"),
    })),
    getState: vi.fn(async () => ({ activeServerId: null, servers: [] })),
    saveState: vi.fn(async () => {}),
    getToken: vi.fn(async () => null),
    setToken: vi.fn(async () => {}),
    clearToken: vi.fn(async () => {}),
    getPendingConnectUri: vi.fn(async () => null),
    onConnectUri: vi.fn(() => () => {}),
    openExternal: vi.fn(async () => {}),
    cancelRequest: vi.fn(async () => {}),
    ...overrides,
  };
  window.baskrDesktop = bridge;
  return bridge;
}

beforeEach(async () => {
  localStorage.clear();
  await hydrateClientConfig();
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({})));
});
afterEach(() => {
  vi.unstubAllGlobals();
  delete window.baskrDesktop;
  localStorage.clear();
});

describe("server addresses", () => {
  it.each([
    ["", "", false],
    ["  ", "", false],
    ["https://Baskr.Example.org/", "https://baskr.example.org", false],
    [" https://baskr.example.org:8443 ", "https://baskr.example.org:8443", false],
    ["http://localhost:8000", "http://localhost:8000", false],
    ["http://127.0.0.1:8000/", "http://127.0.0.1:8000", false],
    ["http://[::1]:8000", "http://[::1]:8000", false],
    ["http://192.168.1.5:8000", "http://192.168.1.5:8000", true],
    ["http://localhost.example.org", "http://localhost.example.org", true],
  ])("normalizes %j", (raw, url, insecureHttp) => {
    expect(normalizeServerUrl(raw)).toEqual({ url, insecureHttp });
  });

  it.each([
    ["baskr.example.org", /starts with https/],
    ["localhost:8000", /starts with https/],
    ["javascript:alert(1)", /starts with https/],
    ["ftp://example.org", /starts with https/],
    ["https://user:pass@example.org", /username and password/],
    ["https://example.org/?a=1", /after the host name/],
    ["https://example.org/#/saved", /after the host name/],
    ["https://example.org/baskr", /without a path/],
  ])("rejects %j", (raw, error) => {
    expect(() => normalizeServerUrl(raw)).toThrow(error);
  });

  it("recognizes loopback hosts only", () => {
    expect(["localhost", "127.0.0.1", "[::1]", "::1"].every(isLoopbackHost)).toBe(true);
    expect(isLoopbackHost("127.0.0.1.example.org")).toBe(false);
  });
});

describe("connection links", () => {
  const expected = { serverUrl: "https://lab.example.org", inviteCode: "a b+c" };

  it("round-trips a baskr link and its in-app address", () => {
    const uri = buildConnectUri("https://lab.example.org", "a b+c");
    expect(uri).toBe("baskr://connect?server=https%3A%2F%2Flab.example.org&invite=a%20b%2Bc");
    expect(parseConnectionInput(uri)).toEqual(expected);
    expect(parseConnectionInput(uri.replace("connect?", "connect/?"))).toEqual(expected);
    expect(parseConnectionInput(connectHash(uri))).toEqual(expected);
    expect(parseConnectionInput("https://site.example/" + connectHash(uri))).toEqual(expected);
  });

  it("accepts a plain address and a link without an invite", () => {
    expect(parseConnectionInput("https://lab.example.org/")).toEqual({ ...expected, inviteCode: null });
    expect(parseConnectionInput("baskr://connect?server=https://lab.example.org")).toEqual({ ...expected, inviteCode: null });
    expect(parseConnectionInput("https://lab.example.org/#/connect?invite=x")).toEqual({ ...expected, inviteCode: "x" });
  });

  it("rejects links that name no usable server", () => {
    expect(() => parseConnectionInput("baskr://connect?invite=x")).toThrow("does not name a server");
    expect(() => parseConnectionInput("baskr://other?server=https://lab.example.org")).toThrow("not valid");
    expect(() => parseConnectionInput("baskr://connect?server=file:///etc")).toThrow(/starts with https/);
  });
});

describe("saved servers", () => {
  it("persists and restores servers in the browser", async () => {
    saveServerProfile({ ...lab, url: "https://lab.example.org/" });
    setActiveServer("lab");
    expect(JSON.parse(localStorage.getItem(CLIENT_STATE_KEY)!)).toEqual({ activeServerId: "lab", servers: [lab] });
    await hydrateClientConfig();
    expect(getActiveServer()).toEqual(lab);
    removeServerProfile("lab");
    expect(getActiveServer()).toBeNull();
    expect(getSavedServers()).toEqual([]);
  });

  it("keeps one entry per address and never moves an id to another address", () => {
    saveServerProfile(lab);
    expect(saveServerProfile({ id: "other", name: "Renamed", url: lab.url })).toMatchObject({ id: "lab", name: "Renamed" });
    const second = saveServerProfile({ id: "lab", name: "Elsewhere", url: "https://else.example.org" });
    expect(second.id).not.toBe("lab");
    expect(getSavedServers().map(server => server.url)).toEqual([lab.url, "https://else.example.org"]);
  });

  it("drops unusable stored entries", async () => {
    localStorage.setItem(CLIENT_STATE_KEY, JSON.stringify({ activeServerId: "bad", servers: [
      { id: "bad", name: "Bad", url: "javascript:alert(1)" }, null, { id: "", url: "" }, lab,
    ] }));
    await hydrateClientConfig();
    expect(getSavedServers()).toEqual([lab]);
    expect(getActiveServer()).toBeNull();
    localStorage.setItem(CLIENT_STATE_KEY, "{not json");
    await hydrateClientConfig();
    expect(getSavedServers()).toEqual([]);
  });

  it("uses the desktop store instead of web storage", async () => {
    const bridge = desktop({ getState: vi.fn(async () => ({ activeServerId: "lab", servers: [lab] })) });
    await hydrateClientConfig();
    expect(getActiveServer()).toEqual(lab);
    setActiveServer(null);
    await vi.waitFor(() => expect(bridge.saveState).toHaveBeenLastCalledWith({ activeServerId: null, servers: [lab] }));
    expect(localStorage.getItem(CLIENT_STATE_KEY)).toBeNull();
  });
});

describe("browser transport", () => {
  const safe = { redirect: "error", credentials: "omit" };

  it("uses the page's own server until another is active", async () => {
    await apiFetch("/api/context", { method: "POST" });
    expect(fetch).toHaveBeenLastCalledWith("/api/context", { method: "POST", ...safe });
    saveServerProfile(lab);
    setActiveServer("lab");
    await apiFetch("/api/context");
    expect(fetch).toHaveBeenLastCalledWith("https://lab.example.org/api/context", safe);
    await apiFetch("/api/context", undefined, "");
    expect(fetch).toHaveBeenLastCalledWith("/api/context", safe);
  });

  it("refuses redirects and omits cookies unless a caller chooses otherwise", async () => {
    await apiFetch("/api/context", { redirect: undefined, credentials: undefined });
    expect(fetch).toHaveBeenLastCalledWith("/api/context", safe);
    await apiFetch("/api/context", { redirect: "manual", credentials: "same-origin" });
    expect(fetch).toHaveBeenLastCalledWith("/api/context", { redirect: "manual", credentials: "same-origin" });
  });

  it("only accepts API paths", async () => {
    await expect(apiFetch("https://elsewhere.example/api/x")).rejects.toThrow("/api/");
    await expect(apiFetch("@elsewhere.example/api/x")).rejects.toThrow("/api/");
    expect(fetch).not.toHaveBeenCalled();
  });
});

describe("desktop transport", () => {
  const server = "https://lab.example.org";
  const sent = (bridge: ReturnType<typeof desktop>) => bridge.apiRequest.mock.calls[0][0];
  const bytes = (value: string) => Uint8Array.from(atob(value), char => char.charCodeAt(0));

  // jsdom replaces these with its own classes, which Response cannot encode.
  // Browsers and Electron have one set, so use the native ones here.
  beforeEach(async () => {
    const form = await new Response(new URLSearchParams("a=1")).formData();
    vi.stubGlobal("FormData", form.constructor);
    const node = globalThis as unknown as { process: { getBuiltinModule: (name: string) => { Blob: typeof Blob; File: typeof File } } };
    const native = node.process.getBuiltinModule("node:buffer");
    vi.stubGlobal("Blob", native.Blob);
    vi.stubGlobal("File", native.File);
  });

  it("needs a server", async () => {
    const bridge = desktop();
    await expect(apiFetch("/api/context")).rejects.toThrow("No server configured");
    expect(bridge.apiRequest).not.toHaveBeenCalled();
  });

  it("sends JSON with plain lowercase headers and never uses fetch", async () => {
    const bridge = desktop();
    await apiFetch("/api/context/text", {
      method: "post", body: '{"text":"é"}',
      headers: new Headers({ "Content-Type": "application/json", Authorization: "Bearer t" }),
    }, server);
    expect(sent(bridge)).toEqual({
      serverUrl: server, path: "/api/context/text", method: "POST", body: '{"text":"é"}', bodyBase64: null,
      headers: { "content-type": "application/json", authorization: "Bearer t" },
      requestId: expect.stringMatching(/^request-[0-9a-f]{16}$/),
    });
    expect(fetch).not.toHaveBeenCalled();
  });

  it("sends a file upload byte for byte with its boundary", async () => {
    const bridge = desktop();
    const content = Uint8Array.from({ length: 70_000 }, (_, at) => at % 256);
    const form = new FormData();
    form.append("file", new Blob([content], { type: "application/pdf" }), "paper.pdf");
    await apiFetch("/api/context/pdf", { method: "POST", body: form }, server);
    const { headers, bodyBase64, body } = sent(bridge);
    expect(body).toBeNull();
    expect(headers!["content-type"]).toMatch(/^multipart\/form-data; ?boundary=/);
    const boundary = headers!["content-type"].split("boundary=")[1];
    const [head, ...rest] = atob(bodyBase64!).split("\r\n\r\n");
    expect(head.startsWith(`--${boundary}\r\n`)).toBe(true);
    expect(head).toContain('name="file"; filename="paper.pdf"');
    const payload = rest.join("\r\n\r\n").split(`\r\n--${boundary}--`)[0];
    expect(Uint8Array.from(payload, char => char.charCodeAt(0))).toEqual(content);
  });

  it("encodes binary and form bodies", async () => {
    const bridge = desktop();
    const buffer = new Uint8Array([9, 0, 255, 128, 9]);
    await apiFetch("/api/x", { method: "POST", body: buffer.subarray(1, 4) }, server);
    expect(bytes(sent(bridge).bodyBase64!)).toEqual(new Uint8Array([0, 255, 128]));
    bridge.apiRequest.mockClear();
    await apiFetch("/api/x", { method: "POST", body: buffer.buffer }, server);
    expect(bytes(sent(bridge).bodyBase64!)).toEqual(buffer);
    bridge.apiRequest.mockClear();
    await apiFetch("/api/x", { method: "POST", body: new Blob([buffer], { type: "image/png" }) }, server);
    expect(bytes(sent(bridge).bodyBase64!)).toEqual(buffer);
    expect(sent(bridge).headers!["content-type"]).toBe("image/png");
    bridge.apiRequest.mockClear();
    await apiFetch("/api/x", { method: "POST", body: new URLSearchParams({ q: "a b" }) }, server);
    expect(sent(bridge)).toMatchObject({ body: "q=a+b", bodyBase64: null });
    expect(sent(bridge).headers!["content-type"]).toContain("application/x-www-form-urlencoded");
  });

  it("rebuilds binary, error, and empty responses", async () => {
    const bridge = desktop();
    bridge.apiRequest.mockResolvedValueOnce({ status: 200, statusText: "OK", headers: { "content-type": "application/zip" }, bodyBase64: btoa("PK\xff\x00") });
    const zip = await apiFetch("/api/workspace/export", undefined, server);
    expect(zip.headers.get("content-type")).toBe("application/zip");
    expect(new Uint8Array(await zip.arrayBuffer())).toEqual(new Uint8Array([80, 75, 255, 0]));
    bridge.apiRequest.mockResolvedValueOnce({ status: 401, statusText: "Unauthorized", headers: {}, bodyBase64: btoa('{"detail":"no"}') });
    const denied = await apiFetch("/api/context", undefined, server);
    expect([denied.ok, denied.status, await denied.json()]).toEqual([false, 401, { detail: "no" }]);
    for (const status of [204, 205, 304]) {
      bridge.apiRequest.mockResolvedValueOnce({ status, statusText: "", headers: {}, bodyBase64: "" });
      const empty = await apiFetch("/api/context", undefined, server);
      expect([empty.status, empty.body]).toEqual([status, null]);
    }
  });

  it("cancels only the aborted request", async () => {
    const bridge = desktop();
    bridge.apiRequest.mockReturnValue(new Promise(() => {}));
    const controller = new AbortController();
    void apiFetch("/api/usage", undefined, server);
    const pending = apiFetch("/api/context", { signal: controller.signal }, server);
    await vi.waitFor(() => expect(bridge.apiRequest).toHaveBeenCalledTimes(2));
    const [other, aborted] = bridge.apiRequest.mock.calls.map(([req]) => req.requestId);
    expect(other).not.toBe(aborted);
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(bridge.cancelRequest.mock.calls).toEqual([[aborted]]);
  });

  it("sends nothing when aborted before or while the body is encoded", async () => {
    const bridge = desktop();
    const early = AbortSignal.abort();
    await expect(apiFetch("/api/context", { signal: early }, server)).rejects.toMatchObject({ name: "AbortError" });
    const controller = new AbortController();
    const pending = apiFetch("/api/context/pdf", { method: "POST", body: new Blob(["x"]), signal: controller.signal }, server);
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(bridge.apiRequest).not.toHaveBeenCalled();
    expect(bridge.cancelRequest).not.toHaveBeenCalled();
  });

  it("does not cancel a request that has finished", async () => {
    const bridge = desktop();
    const controller = new AbortController();
    await apiFetch("/api/context", { signal: controller.signal }, server);
    controller.abort();
    expect(bridge.cancelRequest).not.toHaveBeenCalled();
  });

  it("strips Electron's IPC wrapper prefix from bridge errors", async () => {
    desktop().apiRequest.mockRejectedValueOnce(
      new Error("Error invoking remote method 'baskr:api-request': Error: Blocked a redirect to another origin."),
    );
    await expect(apiFetch("/api/context", undefined, server)).rejects.toThrow("Blocked a redirect to another origin.");
  });

  it("opens external links outside the app", () => {
    const bridge = desktop();
    openExternalLink("https://example.org/privacy");
    expect(bridge.openExternal).toHaveBeenCalledWith("https://example.org/privacy");
  });
});

describe("probing a server", () => {
  const reply = (routes: Record<string, () => Response>) =>
    vi.mocked(fetch).mockImplementation(async (input) => {
      const path = String(input).replace(/^https?:\/\/[^/]+/, "");
      return routes[path]?.() ?? new Response("{}", { status: 404 });
    });

  it("reports the server's details and health", async () => {
    reply({
      "/api/server/info": () => Response.json({ service: "baskr", protocol_version: 1, server_name: "Lab", version: "1.2.0", auth_mode: "token_and_invite", invites_enabled: true }),
      "/api/health": () => Response.json({ status: "degraded", postgres: "ok", redis: "down" }, { status: 503 }),
    });
    expect(await probeServer("http://10.0.0.5:8000/")).toMatchObject({
      ok: true, serverUrl: "http://10.0.0.5:8000", insecureHttp: true,
      info: { server_name: "Lab", version: "1.2.0", auth_mode: "token_and_invite", invites_enabled: true },
      health: { status: "degraded", redis: "down" },
    });
  });

  it("falls back to the older instance endpoint", async () => {
    reply({ "/api/workspace/instance": () => Response.json({ local_mode: true, embedding_provider: "ollama" }) });
    const result = await probeServer("");
    expect(result).toMatchObject({ ok: true, serverUrl: "", info: { auth_mode: "local_open", invites_enabled: false, embedding_provider: "ollama" } });
    expect(result.health).toBeUndefined();
  });

  it.each([
    ["a web page", () => new Response("<html></html>")],
    ["other JSON", () => Response.json({ hello: "world" })],
    ["a list", () => Response.json(["baskr"])],
    ["an error", () => Response.json({ service: "baskr" }, { status: 500 })],
  ])("rejects %s", async (_, body) => {
    reply({ "/api/server/info": body });
    expect(await probeServer("https://other.example")).toMatchObject({ ok: false, error: "That address did not respond like a baskr server." });
  });

  it("explains invalid, missing, and unreachable addresses", async () => {
    expect((await probeServer("nonsense")).error).toMatch(/starts with https/);
    vi.mocked(fetch).mockRejectedValue(new TypeError("offline"));
    expect((await probeServer("https://down.example")).error).toMatch(/Could not reach/);
    desktop();
    expect(await probeServer(" ")).toMatchObject({ ok: false, error: "Enter a baskr server URL." });
  });
});
