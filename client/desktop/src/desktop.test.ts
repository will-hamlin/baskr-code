import { spawnSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import type { AddressInfo } from "node:net";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import {
  abortAllRequests, cancelTrackedRequest, executeApiRequest, executeTrackedRequest, MAX_RESPONSE_BYTES, MAX_UPLOAD_BYTES,
  type FetchLike,
} from "./proxy";
import { CONTENT_SECURITY_POLICY, createStaticHandler, isAppUrl, isInsideRealRoot, resolveStaticPath } from "./static";
import { DesktopStore, type SafeStorageLike } from "./store";
import { parseConnectUri, validateApiPath, validateExternalUrl, validateServerUrl } from "./validation";

const webClientScript = path.resolve(__dirname, "../../../installers/client/serve-web-client.mjs");
const webClientModule = pathToFileURL(webClientScript).href;

const tempDirs: string[] = [];
function tempDir(): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "baskr-desktop-"));
  tempDirs.push(dir);
  return dir;
}
afterEach(() => {
  for (const dir of tempDirs.splice(0)) fs.rmSync(dir, { recursive: true, force: true });
});

describe("validateServerUrl", () => {
  it.each([
    ["https://baskr.example.org", "https://baskr.example.org"],
    ["https://baskr.example.org/", "https://baskr.example.org"],
    ["  HTTP://LocalHost:8000/  ", "http://localhost:8000"],
    ["https://baskr.example.org:443", "https://baskr.example.org"],
    ["http://[::1]:8000", "http://[::1]:8000"],
  ])("normalizes %s", (raw, expected) => expect(validateServerUrl(raw)).toBe(expected));

  it.each([
    "", "baskr.example.org", "ftp://example.org", "file:///etc/passwd", "javascript:alert(1)", "http:example.org",
    "https://user:pass@example.org", "https://user@example.org", "https://@example.org", "https://example.org/app",
    "https://example.org?x=1", "https://example.org/?", "https://example.org/#x", "https://example.org\\@evil.test",
    "https://exa\nmple.org", "https://",
  ])("rejects %j", (raw) => expect(() => validateServerUrl(raw)).toThrow());

  it("rejects values that are not strings and never echoes credentials", () => {
    expect(() => validateServerUrl(undefined as unknown as string)).toThrow();
    expect(() => validateServerUrl("https://user:hunter2@example.org")).toThrow(/^(?!.*hunter2)/);
  });
});

describe("validateApiPath", () => {
  it.each([
    "/api/health", "/api/papers/flagged?limit=20&offset=0", "/api/context/a%20b", "/api/search?q=..%2Fx&u=http://a//b",
    "/api/papers/100%25", "/api/papers/v1..2",
  ])("accepts %s", (raw) => expect(validateApiPath(raw)).toBe(raw));

  it.each([
    "", "api/health", "/apix/health", "/api", "/dev", "//evil.test/api/", "https://evil.test/api/", "/api//evil.test",
    "/api/../dev", "/api/..", "/api/./health", "/api/%2e%2e/dev", "/api/.%2E/dev", "/api/%252e%252e/dev",
    "/api/a%2fb", "/api/a%2Fb", "/api/a%5cb", "/api/a%255Cb", "/api\\..\\dev", "/api/a\\b", "/api/a\r\nHost: evil",
    "/api/a\x00", "/api/a%00", "/api/a%0d%0a", "/api/a\x7f", "/api/a%zz", "/api/a#b",
  ])("rejects %j", (raw) => expect(() => validateApiPath(raw)).toThrow());
});

describe("validateExternalUrl", () => {
  it("accepts web links", () => {
    expect(validateExternalUrl("https://doi.org/10.1000/x?y=1#z")).toBe("https://doi.org/10.1000/x?y=1#z");
  });
  it.each([
    "file:///etc/passwd", "javascript:alert(1)", "baskr://connect", "smb://host/share", "ms-settings:", "/relative",
    "https://user:pass@example.org", "https://example.org/\r\nx", "",
  ])("rejects %j", (raw) => expect(() => validateExternalUrl(raw)).toThrow());
});

describe("parseConnectUri", () => {
  const server = encodeURIComponent("https://baskr.example.org/");
  it("reads the server and invite", () => {
    expect(parseConnectUri(`baskr://connect?server=${server}&invite=abc%2B1`)).toEqual({
      serverUrl: "https://baskr.example.org", inviteCode: "abc+1",
    });
    expect(parseConnectUri(`baskr://connect/?server=${server}`)).toEqual({
      serverUrl: "https://baskr.example.org", inviteCode: null,
    });
  });
  it("bounds the invite to 256 characters", () => {
    expect(parseConnectUri(`baskr://connect?server=${server}&invite=${"a".repeat(256)}`)?.inviteCode).toHaveLength(256);
    expect(parseConnectUri(`baskr://connect?server=${server}&invite=${"a".repeat(257)}`)).toBeNull();
  });
  it.each([
    "", "baskr://connect", "baskr://connect?invite=a", `baskr://other?server=${server}`, `https://connect?server=${server}`,
    `baskr://connect/path?server=${server}`, `baskr://u@connect?server=${server}`, `baskr://connect?server=${server}#x`,
    `baskr://connect?server=${server}&server=${server}`, `baskr://connect?server=${server}&invite=a&invite=b`,
    `baskr://connect?server=${server}&invite=a%0Ab`, "baskr://connect?server=file%3A%2F%2F%2Fetc",
    "baskr://connect?server=https%3A%2F%2Fu%3Ap%40example.org", `baskr://connect?server=${server}\n`,
  ])("rejects %j", (raw) => expect(parseConnectUri(raw)).toBeNull());
});

describe("executeApiRequest", () => {
  const serverUrl = "https://baskr.example.org";
  const text = (base64: string) => Buffer.from(base64, "base64").toString("utf8");
  const redirect = (location: string, status = 307) => new Response(null, { status, headers: { location } });
  const mockFetch = (...responses: Response[]) => {
    const mock = vi.fn<FetchLike>();
    for (const response of responses) mock.mockResolvedValueOnce(response);
    return mock;
  };

  it("sends the request and returns the encoded response", async () => {
    const fetchMock = mockFetch(new Response('{"ok":true}', {
      status: 201, statusText: "Created",
      headers: { "content-type": "application/json", "set-cookie": "a=b", "content-encoding": "gzip", "content-length": "11" },
    }));
    const result = await executeApiRequest({ serverUrl: `${serverUrl}/`, path: "/api/context/text", method: "post", body: "{}" }, fetchMock);
    expect(fetchMock).toHaveBeenCalledWith(`${serverUrl}/api/context/text`,
      expect.objectContaining({ method: "POST", redirect: "manual", signal: expect.any(AbortSignal) }));
    expect({ ...result, bodyBase64: text(result.bodyBase64) }).toEqual({
      status: 201, statusText: "Created", headers: { "content-type": "application/json" }, bodyBase64: '{"ok":true}',
    });
  });

  it("strips hop-by-hop and override headers", async () => {
    const fetchMock = mockFetch(new Response(null, { status: 204 }));
    const blocked = ["Host", "Content-Length", "Connection", "Origin", "Referer", "Transfer-Encoding", "Cookie",
      "X-Forwarded-For", "Sec-Fetch-Site", "Proxy-Authorization", "X-HTTP-Method-Override"];
    await executeApiRequest({
      serverUrl, path: "/api/health",
      headers: { ...Object.fromEntries(blocked.map((name) => [name, "x"])), Authorization: "Bearer t", Accept: "*/*" },
    }, fetchMock);
    expect(Object.fromEntries(fetchMock.mock.calls[0][1].headers as Headers)).toEqual({ authorization: "Bearer t", accept: "*/*" });
  });

  it("keeps an invalid header value out of the error", async () => {
    const request = executeApiRequest({ serverUrl, path: "/api/health", headers: { Authorization: "Bearer s3cret\nx" } }, mockFetch());
    await expect(request).rejects.toThrow("A request header is invalid.");
  });

  it.each([
    { path: "/dev" }, { path: "/api/../dev" }, { path: "/api/x", method: "TRACE" }, { path: "/api/x", method: "CONNECT" },
    { path: "/api/x", method: "POST", bodyBase64: "not base64!" }, { path: "/api/x", body: "x" },
    { path: "/api/x", serverUrl: "file:///etc" },
  ])("rejects %j before sending", async (request) => {
    const fetchMock = mockFetch();
    await expect(executeApiRequest({ serverUrl, ...request }, fetchMock)).rejects.toThrow();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("caps uploads at 25 MiB", async () => {
    const atLimit = Buffer.alloc(MAX_UPLOAD_BYTES).toString("base64");
    const overLimit = Buffer.alloc(MAX_UPLOAD_BYTES + 1).toString("base64");
    const request = { serverUrl, path: "/api/context/pdf", method: "POST" };
    await expect(executeApiRequest({ ...request, bodyBase64: atLimit }, mockFetch(new Response("ok")))).resolves.toBeTruthy();
    const fetchMock = mockFetch();
    await expect(executeApiRequest({ ...request, bodyBase64: overLimit }, fetchMock)).rejects.toThrow("25 MiB");
    await expect(executeApiRequest({ ...request, body: "é".repeat(MAX_UPLOAD_BYTES / 2 + 1) }, fetchMock)).rejects.toThrow("25 MiB");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    ["another origin", "https://evil.test/api/health", "another origin"],
    ["a protocol-relative host", "//evil.test/api/health", "another origin"],
    ["a downgrade to HTTP", "http://baskr.example.org/api/health", "another origin"],
    ["another port", "https://baskr.example.org:8443/api/health", "another origin"],
    ["added credentials", "https://u:p@baskr.example.org/api/health", "another origin"],
    ["a path outside /api/", "/login", "outside /api/"],
    ["a traversal out of /api/", "/api/%2e%2e/dev", "outside /api/"],
    ["an encoded separator", "/api/a%2f..%2fb", "encoded separator"],
  ])("refuses a redirect to %s", async (_label, location, message) => {
    for (const status of [301, 302, 303, 307, 308]) {
      const fetchMock = mockFetch(redirect(location, status));
      await expect(executeApiRequest({ serverUrl, path: "/api/x", headers: { Authorization: "Bearer t" } }, fetchMock)).rejects.toThrow(message);
      expect(fetchMock).toHaveBeenCalledTimes(1);
    }
  });

  it("follows three redirects and refuses a fourth", async () => {
    const hops = (count: number) => Array.from({ length: count }, (_, i) => redirect(`/api/hop${i}`));
    await expect(executeApiRequest({ serverUrl, path: "/api/x" }, mockFetch(...hops(3), new Response("ok")))).resolves.toMatchObject({ status: 200 });
    const fetchMock = mockFetch(...hops(4), new Response("ok"));
    await expect(executeApiRequest({ serverUrl, path: "/api/x" }, fetchMock)).rejects.toThrow("too many times");
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it.each([
    ["POST", 303, "GET"], ["PUT", 303, "GET"], ["HEAD", 303, "HEAD"], ["POST", 302, "GET"], ["PUT", 302, "PUT"],
    ["POST", 307, "POST"], ["DELETE", 308, "DELETE"],
  ])("turns %s after a %i into %s", async (method, status, expected) => {
    const fetchMock = mockFetch(redirect("/api/next", status), new Response(null));
    const body = method === "HEAD" ? null : "{}";
    await executeApiRequest({ serverUrl, path: "/api/x", method, body, headers: { "Content-Type": "application/json" } }, fetchMock);
    const [url, init] = fetchMock.mock.calls[1];
    expect(url).toBe(`${serverUrl}/api/next`);
    expect(init.method).toBe(expected);
    if (method !== expected) {
      expect(init.body).toBeNull();
      expect((init.headers as Headers).has("content-type")).toBe(false);
    } else if (body) {
      expect(Buffer.from(init.body as Uint8Array).toString()).toBe(body);
    }
  });

  it("stops reading a response that passes 65 MiB", async () => {
    const chunk = new Uint8Array(1024 * 1024);
    let sent = 0;
    let cancelled = false;
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        sent += chunk.length;
        controller.enqueue(chunk);
      },
      cancel() {
        cancelled = true;
      },
    });
    await expect(executeApiRequest({ serverUrl, path: "/api/x" }, mockFetch(new Response(stream)))).rejects.toThrow("65 MiB");
    expect(cancelled).toBe(true);
    expect(sent).toBeLessThanOrEqual(MAX_RESPONSE_BYTES + 3 * chunk.length);
  });

  it("refuses a declared length over 65 MiB", async () => {
    const response = new Response("x", { headers: { "content-length": String(MAX_RESPONSE_BYTES + 1) } });
    await expect(executeApiRequest({ serverUrl, path: "/api/x" }, mockFetch(response))).rejects.toThrow("65 MiB");
  });

  it("reports network failures without request details", async () => {
    const failure = (error: Error) => executeApiRequest({ serverUrl, path: "/api/x" }, vi.fn<FetchLike>().mockRejectedValue(error));
    await expect(failure(new TypeError("fetch failed", { cause: { code: "ECONNREFUSED" } }))).rejects.toThrow("Could not reach the server (ECONNREFUSED).");
    await expect(failure(new DOMException("x", "TimeoutError"))).rejects.toThrow("did not respond in time");
  });

  it("does not send a request that was cancelled beforehand", async () => {
    const fetchMock = mockFetch(new Response("ok"));
    const request = executeApiRequest({ serverUrl, path: "/api/x" }, fetchMock, 1000, AbortSignal.abort());
    await expect(request).rejects.toThrow("The request was cancelled.");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("does not follow a redirect after a cancellation", async () => {
    const controller = new AbortController();
    const fetchMock = vi.fn<FetchLike>().mockImplementation(async () => {
      controller.abort();
      return redirect("/api/next");
    });
    const request = executeApiRequest({ serverUrl, path: "/api/x" }, fetchMock, 1000, controller.signal);
    await expect(request).rejects.toThrow("The request was cancelled.");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  describe("tracked requests", () => {
    /** Never answers, and rejects like fetch does once its signal aborts. */
    const hangingFetch = () => vi.fn<FetchLike>().mockImplementation((_url, init) => new Promise((_resolve, reject) => {
      const signal = init.signal as AbortSignal;
      signal.addEventListener("abort", () => reject(signal.reason));
    }));
    const request = { serverUrl, path: "/api/x" };

    it("cancels only the named request and forgets it", async () => {
      const inFlight = new Map<string, AbortController>();
      const first = executeTrackedRequest(inFlight, { ...request, requestId: "one" }, hangingFetch());
      const second = executeTrackedRequest(inFlight, { ...request, requestId: "two" }, hangingFetch());
      cancelTrackedRequest(inFlight, "one");
      cancelTrackedRequest(inFlight, "unknown");
      await expect(first).rejects.toThrow("The request was cancelled.");
      expect([...inFlight.keys()]).toEqual(["two"]);
      cancelTrackedRequest(inFlight, "two");
      await expect(second).rejects.toThrow("The request was cancelled.");
      expect(inFlight.size).toBe(0);
    });

    it("forgets requests that finish or fail", async () => {
      const inFlight = new Map<string, AbortController>();
      await executeTrackedRequest(inFlight, { ...request, requestId: "a" }, mockFetch(new Response("ok")));
      await expect(executeTrackedRequest(inFlight, { ...request, path: "/dev", requestId: "a" }, mockFetch())).rejects.toThrow();
      expect(inFlight.size).toBe(0);
    });

    it("rejects duplicate and invalid IDs without disturbing the original", async () => {
      const inFlight = new Map<string, AbortController>();
      const original = executeTrackedRequest(inFlight, { ...request, requestId: "a" }, hangingFetch());
      const fetchMock = mockFetch();
      for (const requestId of ["a", "", "x".repeat(129), 7, null]) {
        await expect(executeTrackedRequest(inFlight, { ...request, requestId } as never, fetchMock)).rejects.toThrow("Request ID");
      }
      expect(fetchMock).not.toHaveBeenCalled();
      expect(() => cancelTrackedRequest(inFlight, "")).toThrow("Request ID");
      expect([...inFlight.keys()]).toEqual(["a"]);
      cancelTrackedRequest(inFlight, "a");
      await expect(original).rejects.toThrow("cancelled");
    });

    it("keeps a reused ID tracked while the cancelled request unwinds", async () => {
      const inFlight = new Map<string, AbortController>();
      const cancelled = executeTrackedRequest(inFlight, { ...request, requestId: "a" }, hangingFetch());
      cancelTrackedRequest(inFlight, "a");
      const reused = executeTrackedRequest(inFlight, { ...request, requestId: "a" }, hangingFetch());
      await expect(cancelled).rejects.toThrow("cancelled");
      expect(inFlight.has("a")).toBe(true);
      cancelTrackedRequest(inFlight, "a");
      await expect(reused).rejects.toThrow("cancelled");
    });

    it("aborts everything at once, including requests without an ID", async () => {
      const inFlight = new Map<string, AbortController>();
      const requests = [{ ...request, requestId: "a" }, request, request].map((req) => executeTrackedRequest(inFlight, req, hangingFetch()));
      abortAllRequests(inFlight);
      expect(inFlight.size).toBe(0);
      for (const result of await Promise.allSettled(requests)) {
        expect(result).toMatchObject({ status: "rejected", reason: { message: "The request was cancelled." } });
      }
    });
  });

  describe("with a real server", () => {
    let server: http.Server;
    let origin: string;
    let outsideRequests = 0;
    beforeAll(async () => {
      server = http.createServer((req, res) => {
        if (req.url === "/api/echo") {
          res.writeHead(200, { "content-type": "application/octet-stream" });
          req.pipe(res);
        } else if (req.url === "/api/moved") res.writeHead(307, { location: "/api/echo" }).end();
        else if (req.url === "/api/hang") req.resume();
        else if (req.url === "/api/stall") res.writeHead(200).write("partial");
        else if (req.url === "/api/leak") res.writeHead(302, { location: "/outside" }).end();
        else {
          outsideRequests += 1;
          res.end();
        }
      });
      await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
      origin = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
    });
    afterAll(() => new Promise((resolve) => server.close(resolve)));

    it("round-trips every byte value, through a redirect too", async () => {
      const bodyBase64 = Buffer.from(Array.from({ length: 1024 }, (_, i) => i % 256)).toString("base64");
      for (const route of ["/api/echo", "/api/moved"]) {
        const result = await executeApiRequest({ serverUrl: origin, path: route, method: "POST", bodyBase64 });
        expect(result).toMatchObject({ status: 200, bodyBase64 });
      }
    });

    it.each(["/api/hang", "/api/stall"])("tells a cancellation of %s from a timeout", async (route) => {
      const controller = new AbortController();
      const cancelled = executeApiRequest({ serverUrl: origin, path: route }, fetch, 10_000, controller.signal);
      setTimeout(() => controller.abort(), 50);
      await expect(cancelled).rejects.toThrow("The request was cancelled.");
      const timedOut = executeApiRequest({ serverUrl: origin, path: route }, fetch, 50, new AbortController().signal);
      await expect(timedOut).rejects.toThrow("The server did not respond in time.");
    });

    it("never requests a blocked redirect target", async () => {
      await expect(executeApiRequest({ serverUrl: origin, path: "/api/leak" })).rejects.toThrow("outside /api/");
      expect(outsideRequests).toBe(0);
    });
  });
});

describe("DesktopStore", () => {
  const token = "workspace-token-value";
  const origin = "https://a.test";
  let dir: string;
  let warn: ReturnType<typeof vi.fn<(message: string) => void>>;
  const keychain = (available = true): SafeStorageLike => ({
    isEncryptionAvailable: () => available,
    encryptString: (value) => Buffer.from(value, "utf8").map((byte) => byte ^ 0x5a) as Buffer,
    decryptString: (value) => Buffer.from(value.map((byte) => byte ^ 0x5a)).toString("utf8"),
  });
  const open = (available = true) => new DesktopStore(dir, keychain(available), warn);
  const diskContents = () => fs.readdirSync(dir).map((file) => fs.readFileSync(path.join(dir, file), "utf8")).join("\n");
  beforeEach(() => {
    dir = path.join(tempDir(), "profile");
    warn = vi.fn();
  });

  it("starts empty and persists normalized state", () => {
    expect(open().getState()).toEqual({ activeServerId: null, servers: [] });
    open().saveState({
      activeServerId: "a",
      servers: [
        { id: "a", name: "Lab", url: "https://baskr.example.org/", lastConnectedAt: "2026-01-01T00:00:00Z", extra: 1 } as never,
        { id: "b", name: "Local", url: "http://localhost:8000" },
      ],
    });
    expect(open().getState()).toEqual({
      activeServerId: "a",
      servers: [
        { id: "a", name: "Lab", url: "https://baskr.example.org", lastConnectedAt: "2026-01-01T00:00:00Z" },
        { id: "b", name: "Local", url: "http://localhost:8000" },
      ],
    });
    expect(fs.readdirSync(dir)).toEqual(["servers.json"]);
  });

  it("rejects invalid state and leaves the saved state alone", () => {
    const good = { activeServerId: "a", servers: [{ id: "a", name: "Lab", url: "https://a.test" }] };
    open().saveState(good);
    for (const servers of [
      [{ id: "a", name: "Lab", url: "file:///etc" }], [{ id: "", name: "Lab", url: "https://a.test" }],
      [{ id: "a", name: "", url: "https://a.test" }], [good.servers[0], good.servers[0]], [null], "x",
    ]) expect(() => open().saveState({ activeServerId: null, servers } as never)).toThrow();
    expect(open().getState()).toEqual(good);
  });

  it("survives damaged files", () => {
    fs.mkdirSync(dir);
    fs.writeFileSync(path.join(dir, "servers.json"), JSON.stringify({
      activeServerId: "gone", servers: [{ id: "x" }, { id: "a", name: "Lab", url: "https://a.test" }],
    }));
    fs.writeFileSync(path.join(dir, "tokens.json"), "{");
    expect(open().getState()).toEqual({ activeServerId: null, servers: [{ id: "a", name: "Lab", url: "https://a.test" }] });
    expect(open().getToken("a", origin)).toBeNull();
  });

  it("encrypts tokens, reloads them, and clears them", () => {
    open().setToken("a", token, origin);
    open().setToken("__proto__", "other", origin);
    expect(diskContents()).not.toContain(token);
    expect(diskContents()).not.toContain(Buffer.from(token).toString("base64"));
    expect(open().getToken("a", origin)).toBe(token);
    expect(open().getToken("__proto__", origin)).toBe("other");
    if (process.platform !== "win32") expect(fs.statSync(path.join(dir, "tokens.json")).mode & 0o777).toBe(0o600);
    open().clearToken("a");
    expect(open().getToken("a", origin)).toBeNull();
    expect(open().getToken("constructor", origin)).toBeNull();
    expect(warn).not.toHaveBeenCalled();
  });

  it("keeps tokens in memory only when no keychain is available", () => {
    open().setToken("a", "older-token", origin);
    const store = open(false);
    store.setToken("a", token, origin);
    store.setToken("b", token, origin);
    expect(store.getToken("a", origin)).toBe(token);
    expect(diskContents()).not.toContain(token);
    expect(diskContents()).not.toContain(Buffer.from(token).toString("base64"));
    expect(open(false).getToken("a", origin)).toBeNull();
    expect(open().getToken("a", origin)).toBeNull();
    store.clearToken("a");
    expect(store.getToken("a", origin)).toBeNull();
    const messages = warn.mock.calls.map(([message]) => message);
    expect(messages.filter((message) => message.includes("keychain"))).toHaveLength(1);
    expect(messages.join()).not.toContain(token);
  });

  it("does not leak a token when the keychain fails", () => {
    const failing: SafeStorageLike = {
      isEncryptionAvailable: () => true,
      encryptString: (value) => { throw new Error(`cannot encrypt ${value}`); },
      decryptString: () => { throw new Error("cannot decrypt"); },
    };
    open().setToken("a", token, origin);
    const store = new DesktopStore(dir, failing, warn);
    expect(() => store.setToken("b", token, origin)).toThrow("The operating system could not encrypt the token.");
    expect(store.getToken("a", origin)).toBeNull();
    expect(() => store.setToken("b", `${token}\n`, origin)).toThrow(/^Token is invalid\.$/);
  });

  /** Writes a raw payload the way an older or tampered client would have. */
  const plant = (serverId: string, payload: string) => {
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, "tokens.json"), JSON.stringify({ [serverId]: keychain().encryptString(payload).toString("base64") }));
  };

  it.each([["encrypted", true], ["memory-only", false]])("binds %s tokens to one server and origin", (_label, available) => {
    const store = open(available);
    store.setToken("a", token, "HTTPS://A.test:443/");
    expect(store.getToken("a", "https://a.test")).toBe(token);
    expect(store.getToken("a", " https://A.TEST/ ")).toBe(token);
    for (const other of [
      "https://evil.test", "http://a.test", "https://a.test:8443", "https://a.test.evil.test", "https://a.test/path",
      "https://u:p@a.test", "file:///etc", "", undefined as unknown as string,
    ]) expect(store.getToken("a", other), String(other)).toBeNull();
    expect(store.getToken("b", origin)).toBeNull();
    // A refused lookup does not discard the token for its real server.
    expect(store.getToken("a", origin)).toBe(token);
    for (const invalid of ["file:///etc", "https://a.test/path", undefined as unknown as string]) {
      expect(() => store.setToken("a", token, invalid)).toThrow(/^Server URL/);
    }
    expect(warn.mock.calls.flat().join()).not.toContain(token);
  });

  it("refuses an encrypted token that was moved to another server ID", () => {
    open().setToken("a", token, origin);
    const file = path.join(dir, "tokens.json");
    const saved = JSON.parse(fs.readFileSync(file, "utf8"));
    fs.writeFileSync(file, JSON.stringify({ b: saved.a }));
    expect(open().getToken("b", origin)).toBeNull();
  });

  it("refuses legacy and malformed token records", () => {
    const record = { v: 1, serverId: "a", origin, token };
    plant("a", JSON.stringify(record));
    expect(open().getToken("a", origin)).toBe(token);
    for (const payload of [
      token, JSON.stringify(token), "null", "[]", "{", "123",
      ...[{ v: 2 }, { v: "1" }, { v: undefined }, { serverId: "b" }, { serverId: undefined }, { origin: "https://evil.test" },
        { origin: `${origin}/` }, { origin: undefined }, { token: 1 }, { token: undefined }, { token: "" },
      ].map((change) => JSON.stringify({ ...record, ...change })),
    ]) {
      plant("a", payload);
      expect(open().getToken("a", origin), payload).toBeNull();
    }
    expect(warn.mock.calls.flat().join()).not.toContain(token);
  });
});

describe("static files", () => {
  it("contains paths to the client folder", () => {
    const root = path.resolve("client-root");
    expect(resolveStaticPath(root, "/")).toBe(path.join(root, "index.html"));
    expect(resolveStaticPath(root, "/assets/app.js")).toBe(path.join(root, "assets", "app.js"));
    for (const pathname of [
      "/../secret", "/%2e%2e/secret", "/assets/../../secret", "/..%2fsecret", "/..%5csecret", "/C:/Windows/win.ini",
      "/index.html::$DATA", "/a%00.js", "/%zz",
    ]) expect(resolveStaticPath(root, pathname), pathname).toBeNull();
    // A sibling folder that shares the prefix is still outside.
    expect(resolveStaticPath(root, `/../${path.basename(root)}-other/x`)).toBeNull();
  });

  it("trusts only its own origin", () => {
    expect(isAppUrl("baskr-app://app/index.html#/search")).toBe(true);
    for (const url of [undefined, "", "baskr-app://app.evil/x", "baskr-app://other/", "https://app/", "about:blank"]) {
      expect(isAppUrl(url)).toBe(false);
    }
  });

  it("serves files with a policy and falls back for app routes", async () => {
    const root = tempDir();
    fs.mkdirSync(path.join(root, "assets"));
    fs.writeFileSync(path.join(root, "index.html"), "<p>client</p>");
    fs.writeFileSync(path.join(root, "assets", "app.js"), "1");
    const handle = createStaticHandler(root);
    const get = (url: string, method = "GET") => handle(new Request(url, { method }));

    const script = await get("baskr-app://app/assets/app.js");
    expect(script.headers.get("content-type")).toBe("text/javascript; charset=utf-8");
    expect(script.headers.get("content-security-policy")).toBe(CONTENT_SECURITY_POLICY);
    for (const route of ["/", "/index.html", "/search", "/assets"]) {
      expect(await (await get(`baskr-app://app${route}`)).text()).toBe("<p>client</p>");
    }
    expect((await get("baskr-app://app/assets/missing.js")).status).toBe(404);
    expect((await get("baskr-app://app/..%2fsecret")).status).toBe(403);
    expect((await get("baskr-app://other/index.html")).status).toBe(404);
    expect((await get("baskr-app://app/", "POST")).status).toBe(405);
  });

  it("compares real paths by folder, ignoring case only on Windows", () => {
    const root = path.resolve("client-root");
    const file = path.join(root, "index.html");
    expect(isInsideRealRoot(root, file)).toBe(true);
    expect(isInsideRealRoot(root, root)).toBe(false);
    expect(isInsideRealRoot(root, path.join(`${root}-other`, "x"))).toBe(false);
    expect(isInsideRealRoot(path.parse(root).root, file)).toBe(true);
    expect(isInsideRealRoot(root.toUpperCase(), file, "win32")).toBe(true);
    expect(isInsideRealRoot(root.toUpperCase(), file, "linux")).toBe(false);
  });
});

// Both servers must refuse the same escapes, so they share these tests.
describe.each(["desktop", "web"])("links in the %s client folder", (kind) => {
  let root: string;
  let outside: string;
  let get: (pathname: string) => Promise<{ status: number; text: string }>;
  let close = () => {};
  beforeEach(async () => {
    const base = tempDir();
    root = path.join(base, "dist");
    outside = path.join(base, "dist-outside");
    fs.mkdirSync(path.join(root, "assets"), { recursive: true });
    fs.mkdirSync(outside);
    fs.writeFileSync(path.join(root, "index.html"), "client");
    fs.writeFileSync(path.join(root, "assets", "app.js"), "script");
    for (const name of ["index.html", "secret.txt", "secret"]) fs.writeFileSync(path.join(outside, name), "SECRET");
    get = async (pathname) => {
      const response = await createStaticHandler(root)(new Request(`baskr-app://app${pathname}`));
      return { status: response.status, text: await response.text() };
    };
    if (kind === "web") {
      const server: http.Server = (await import(webClientModule)).createServer({ dist: root });
      await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
      close = () => {
        server.closeAllConnections();
        server.close();
      };
      get = async (pathname) => {
        const response = await fetch(`http://127.0.0.1:${(server.address() as AddressInfo).port}${pathname}`);
        return { status: response.status, text: await response.text() };
      };
    }
  });
  afterEach(() => {
    close();
    close = () => {};
  });

  it("refuses a directory link that leaves the folder", async () => {
    fs.symlinkSync(outside, path.join(root, "link"), "junction");
    for (const pathname of ["/link/secret.txt", "/link/secret", "/link/index.html", "/link"]) {
      const response = await get(pathname);
      expect(response.status, pathname).toBe(403);
      expect(response.text).not.toContain("SECRET");
    }
    expect(await get("/assets/app.js")).toEqual({ status: 200, text: "script" });
  });

  it("follows links that stay inside, and a client folder that is itself a link", async () => {
    fs.symlinkSync(path.join(root, "assets"), path.join(root, "alias"), "junction");
    expect(await get("/alias/app.js")).toEqual({ status: 200, text: "script" });
    const moved = path.join(path.dirname(root), "moved");
    fs.renameSync(root, moved);
    fs.rmSync(path.join(moved, "alias"), { recursive: true });
    fs.symlinkSync(moved, root, "junction");
    expect(await get("/assets/app.js")).toEqual({ status: 200, text: "script" });
    expect(await get("/search")).toEqual({ status: 200, text: "client" });
  });

  it("refuses linked files, including index.html and its fallback", async (context) => {
    fs.rmSync(path.join(root, "index.html"));
    try {
      fs.symlinkSync(path.join(outside, "index.html"), path.join(root, "index.html"), "file");
      fs.symlinkSync(path.join(outside, "secret.txt"), path.join(root, "notes.txt"), "file");
    } catch (error) {
      // Windows needs developer mode or admin rights for file links.
      if ((error as NodeJS.ErrnoException).code === "EPERM") return context.skip();
      throw error;
    }
    for (const pathname of ["/", "/index.html", "/search", "/notes.txt"]) {
      const response = await get(pathname);
      expect(response.status, pathname).toBe(403);
      expect(response.text).not.toContain("SECRET");
    }
  });

  it("refuses an index.html that is a directory link", async () => {
    fs.rmSync(path.join(root, "index.html"));
    fs.symlinkSync(outside, path.join(root, "index.html"), "junction");
    for (const pathname of ["/", "/search"]) expect((await get(pathname)).status, pathname).toBe(403);
  });
});

describe("web client --validate-server", () => {
  const run = (...args: string[]) => {
    const { status, stdout, stderr } = spawnSync(process.execPath, [webClientScript, ...args], { encoding: "utf8" });
    return { status, stdout, stderr };
  };

  it("prints only the bare origin", () => {
    for (const args of [["--validate-server", " HTTPS://Baskr.Example.org:443/ "], ["--validate-server=https://baskr.example.org"]]) {
      expect(run(...args)).toEqual({ status: 0, stdout: "https://baskr.example.org\n", stderr: "" });
    }
  });

  it("never repeats a rejected value", () => {
    for (const args of [
      ["--validate-server", "https://user:hunter2@example.org"], ["--validate-server", "https://example.org/hunter2"],
      ["--validate-server", "https://example.org?t=hunter2"], ["--validate-server", "https://hunter2:99999"],
      ["--validate-server=hunter2"], ["--server", "ftp://hunter2"], ["https://user:hunter2@example.org"],
      ["--srever=https://user:hunter2@example.org"], ["--validate-server", ""], ["--validate-server"],
    ]) {
      const { status, stdout, stderr } = run(...args);
      expect({ status, stdout }, args.join(" ")).toEqual({ status: 1, stdout: "" });
      expect(stderr).toMatch(/\S/);
      expect(stderr).not.toContain("hunter2");
    }
  });
});
