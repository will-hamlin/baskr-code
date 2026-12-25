// Which baskr server this client talks to, and the one transport every
// `/api/...` call goes through. In the browser the default is the server that
// served the page; the desktop app always names a server and sends requests
// through its main process (`window.baskrDesktop`).

export interface ServerProfile {
  id: string;
  name: string;
  /** Origin without a trailing slash. "" means the server that served the page. */
  url: string;
  lastConnectedAt?: string;
}

export interface ClientState {
  activeServerId: string | null;
  servers: ServerProfile[];
}

export interface BaskrDesktopApiRequest {
  serverUrl: string;
  path: string;
  method?: string;
  headers?: Record<string, string>;
  body?: string | null;
  bodyBase64?: string | null;
  /** Names this request so that `cancelRequest` can stop it. */
  requestId?: string;
}

export interface BaskrDesktopApiResponse {
  status: number;
  statusText: string;
  headers: Record<string, string>;
  bodyBase64: string;
}

export interface BaskrDesktopBridge {
  readonly isDesktop: true;
  readonly platform: string;
  readonly appVersion: string;
  apiRequest(req: BaskrDesktopApiRequest): Promise<BaskrDesktopApiResponse>;
  cancelRequest(requestId: string): Promise<void>;
  getState(): Promise<ClientState>;
  saveState(state: ClientState): Promise<void>;
  /** Tokens are bound to an origin, so one is never read for another server. */
  getToken(serverId: string, expectedOrigin: string): Promise<string | null>;
  setToken(serverId: string, token: string, serverOrigin: string): Promise<void>;
  clearToken(serverId: string): Promise<void>;
  getPendingConnectUri(): Promise<string | null>;
  onConnectUri(cb: (uri: string) => void): () => void;
  openExternal(url: string): Promise<void>;
}

declare global {
  interface Window {
    baskrDesktop?: BaskrDesktopBridge;
  }
}

export interface ServerInfo {
  service: string;
  protocol_version: number | null;
  server_name: string;
  public_server_url: string;
  version: string;
  commit: string;
  auth_mode: "local_open" | "token_and_invite";
  invites_enabled: boolean;
  embedding_provider: string;
  classification_provider: string;
  classification_model: string;
  operator_name: string;
  operator_contact: string;
  privacy_url: string;
  terms_url: string;
  source_url: string;
}

export interface ServerHealth {
  status: string;
  postgres?: string;
  redis?: string;
  scheduler?: string;
}

export interface ProbeResult {
  ok: boolean;
  serverUrl: string;
  insecureHttp: boolean;
  info?: ServerInfo;
  health?: ServerHealth;
  error?: string;
}

export const CLIENT_STATE_KEY = "baskr:client-servers";
const PROBE_TIMEOUT_MS = 10_000;

export function isDesktopClient(): boolean {
  return Boolean(window.baskrDesktop?.isDesktop);
}

// ---------------------------------------------------------------------------
// Addresses and connection links
// ---------------------------------------------------------------------------

export function isLoopbackHost(hostname: string): boolean {
  return ["localhost", "127.0.0.1", "[::1]", "::1"].includes(hostname.toLowerCase());
}

export function normalizeServerUrl(raw: string): { url: string; insecureHttp: boolean } {
  const value = raw.trim();
  if (!value) return { url: "", insecureHttp: false };
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new Error("Enter a full server address that starts with https:// or http://.");
  }
  if (url.protocol !== "https:" && url.protocol !== "http:")
    throw new Error("Enter a full server address that starts with https:// or http://.");
  if (url.username || url.password)
    throw new Error("Remove the username and password from the server address.");
  if (url.search || url.hash)
    throw new Error("Remove everything after the host name from the server address.");
  if (url.pathname !== "/")
    throw new Error("Enter only the server address, without a path.");
  return {
    url: url.origin,
    insecureHttp: url.protocol === "http:" && !isLoopbackHost(url.hostname),
  };
}

/** Host and port, for display. "" is the server that served this page. */
export function serverHost(url: string): string {
  try {
    return new URL(url || window.location.origin).host;
  } catch {
    return url;
  }
}

/** True for text that carries a server and, optionally, an invite. */
export function isConnectionLink(raw: string): boolean {
  return /^\s*baskr:\/\//i.test(raw) || raw.includes("#/connect?");
}

export function parseConnectionInput(raw: string): { serverUrl: string; inviteCode: string | null } {
  const value = raw.trim();
  const at = value.indexOf("#/connect?");
  let query: string;
  let fallback = "";
  if (/^baskr:/i.test(value)) {
    const match = value.match(/^baskr:\/\/connect\/?\?(.*)$/i);
    if (!match) throw new Error("That connection link is not valid.");
    query = match[1];
  } else if (at >= 0) {
    query = value.slice(at + "#/connect?".length);
    // A full page address without `server` means the site it points at.
    if (at > 0) fallback = value.slice(0, at);
  } else {
    return { serverUrl: normalizeServerUrl(value).url, inviteCode: null };
  }
  const params = new URLSearchParams(query);
  const server = params.get("server")?.trim() || fallback;
  if (!server && at < 0) throw new Error("That connection link does not name a server.");
  return {
    serverUrl: normalizeServerUrl(server).url,
    inviteCode: params.get("invite")?.trim() || null,
  };
}

export function buildConnectUri(serverUrl: string, inviteCode?: string | null): string {
  return `baskr://connect?server=${encodeURIComponent(serverUrl)}` +
    (inviteCode ? `&invite=${encodeURIComponent(inviteCode)}` : "");
}

/** The in-app address of the connect screen for a `baskr://` link. */
export function connectHash(uri: string): string {
  const { serverUrl, inviteCode } = parseConnectionInput(uri);
  return buildConnectUri(serverUrl, inviteCode).replace("baskr://", "#/");
}

// ---------------------------------------------------------------------------
// Saved servers
// ---------------------------------------------------------------------------

let state: ClientState = { activeServerId: null, servers: [] };
let writes: Promise<void> = Promise.resolve();

/** Stored state can be edited or outdated, so keep only usable profiles. */
function cleanState(raw: unknown): ClientState {
  const source = (raw ?? {}) as Partial<ClientState>;
  const servers: ServerProfile[] = [];
  for (const item of Array.isArray(source.servers) ? source.servers : []) {
    if (!item || typeof item.id !== "string" || !item.id || typeof item.url !== "string") continue;
    try {
      const { url } = normalizeServerUrl(item.url);
      if (!url && isDesktopClient()) continue;
      if (servers.some(saved => saved.id === item.id || saved.url === url)) continue;
      servers.push({
        id: item.id,
        name: typeof item.name === "string" && item.name ? item.name : serverHost(url),
        url,
        ...(typeof item.lastConnectedAt === "string" && { lastConnectedAt: item.lastConnectedAt }),
      });
    } catch {
      /* Skip an address this client would not accept. */
    }
  }
  const active = servers.find(item => item.id === source.activeServerId);
  return { activeServerId: active?.id ?? null, servers };
}

export async function hydrateClientConfig(): Promise<void> {
  let raw: unknown = null;
  try {
    raw = isDesktopClient()
      ? await window.baskrDesktop!.getState()
      : JSON.parse(window.localStorage.getItem(CLIENT_STATE_KEY) ?? "null");
  } catch {
    /* Unreadable state starts empty. */
  }
  state = cleanState(raw);
}

/** Desktop writes are queued so an older state cannot land last. */
export function persistClientState(): Promise<void> {
  const snapshot: ClientState = {
    activeServerId: state.activeServerId,
    servers: state.servers.map(server => ({ ...server })),
  };
  if (isDesktopClient()) {
    const bridge = window.baskrDesktop!;
    writes = writes
      .then(() => bridge.saveState(snapshot))
      .catch(() => console.warn("baskr could not save the server list."));
    return writes;
  }
  try {
    window.localStorage.setItem(CLIENT_STATE_KEY, JSON.stringify(snapshot));
  } catch {
    /* Without storage the list lasts until the page closes. */
  }
  return Promise.resolve();
}

export function getSavedServers(): ServerProfile[] {
  return [...state.servers];
}

export function getActiveServer(): ServerProfile | null {
  return state.servers.find(server => server.id === state.activeServerId) ?? null;
}

function randomId(prefix: string): string {
  const bytes = window.crypto.getRandomValues(new Uint8Array(8));
  return prefix + Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
}

/** Ids are random because tokens are stored under them: an id derived from the
 * address could collide and hand one server's token to another. */
export function newServerId(): string {
  return randomId("server-");
}

/** Adds a server, or updates the one saved for the same address. An id stays
 * with one address, because tokens are stored under it. */
export function saveServerProfile(profile: ServerProfile): ServerProfile {
  const { url } = normalizeServerUrl(profile.url);
  const existing = state.servers.find(server => server.url === url);
  const taken = state.servers.some(server => server.id === profile.id && server.url !== url);
  const saved: ServerProfile = {
    ...existing,
    ...profile,
    url,
    id: existing?.id ?? (taken || !profile.id ? newServerId() : profile.id),
  };
  state = {
    ...state,
    servers: existing
      ? state.servers.map(server => (server === existing ? saved : server))
      : [...state.servers, saved],
  };
  void persistClientState();
  return saved;
}

/** Renames a saved server if it is still the same one. Another tab may have
 * changed the browser's list since this page read it, so only the name in the
 * stored list changes. */
export function renameServerProfile({ id, url }: ServerProfile, name: string): boolean {
  const rename = (servers: ServerProfile[]) =>
    servers.map(server => (server.id === id && server.url === url ? { ...server, name } : server));
  if (!state.servers.some(server => server.id === id && server.url === url)) return false;
  state = { ...state, servers: rename(state.servers) };
  if (isDesktopClient()) {
    void persistClientState();
    return true;
  }
  try {
    const stored = cleanState(JSON.parse(window.localStorage.getItem(CLIENT_STATE_KEY) ?? "null"));
    window.localStorage.setItem(CLIENT_STATE_KEY, JSON.stringify({ ...stored, servers: rename(stored.servers) }));
  } catch {
    /* Without storage the name lasts until the page closes. */
  }
  return true;
}

export function removeServerProfile(id: string): void {
  state = {
    activeServerId: state.activeServerId === id ? null : state.activeServerId,
    servers: state.servers.filter(server => server.id !== id),
  };
  void persistClientState();
}

export function setActiveServer(id: string | null): void {
  if (id === state.activeServerId) return;
  if (id !== null && !state.servers.some(server => server.id === id))
    throw new Error("That server is not saved.");
  state = { ...state, activeServerId: id };
  void persistClientState();
}

// ---------------------------------------------------------------------------
// Transport
// ---------------------------------------------------------------------------

function toBase64(bytes: Uint8Array): string {
  let binary = "";
  for (let at = 0; at < bytes.length; at += 0x8000)
    binary += String.fromCharCode(...bytes.subarray(at, at + 0x8000));
  return btoa(binary);
}

function fromBase64(value: string): Uint8Array<ArrayBuffer> {
  const binary = atob(value);
  const bytes = new Uint8Array(binary.length);
  for (let at = 0; at < binary.length; at++) bytes[at] = binary.charCodeAt(at);
  return bytes;
}

function encodeBodySync(body: BodyInit | null | undefined, headers: Record<string, string>) {
  if (body === null || body === undefined) return { body: null, bodyBase64: null };
  if (typeof body === "string") {
    headers["content-type"] ??= "text/plain;charset=UTF-8";
    return { body, bodyBase64: null };
  }
  if (body instanceof URLSearchParams) {
    headers["content-type"] ??= "application/x-www-form-urlencoded;charset=UTF-8";
    return { body: body.toString(), bodyBase64: null };
  }
  if (ArrayBuffer.isView(body))
    return { body: null, bodyBase64: toBase64(new Uint8Array(body.buffer, body.byteOffset, body.byteLength)) };
  if (body instanceof ArrayBuffer)
    return { body: null, bodyBase64: toBase64(new Uint8Array(body)) };
  return null;
}

async function encodeBody(body: BodyInit | null | undefined, headers: Record<string, string>) {
  const sync = encodeBodySync(body, headers);
  if (sync !== null) return sync;
  if (body instanceof FormData) {
    const encoded = new Response(body);
    // The boundary in this header must match the encoded bytes.
    headers["content-type"] = encoded.headers.get("content-type") ?? "";
    return { body: null, bodyBase64: toBase64(new Uint8Array(await encoded.arrayBuffer())) };
  }
  if (body instanceof Blob) {
    if (body.type) headers["content-type"] ??= body.type;
    return { body: null, bodyBase64: toBase64(new Uint8Array(await body.arrayBuffer())) };
  }
  throw new TypeError("This request body cannot be sent from the desktop app.");
}

const NULL_BODY_STATUSES = [101, 204, 205, 304];

/** Strips Electron's IPC wrapper prefix so users see the underlying error message. */
export function stripIpcErrorPrefix(message: string): string {
  return message.replace(/^Error invoking remote method '[^']+':\s*(?:Error:\s*)?/, "");
}

async function desktopFetch(
  target: string,
  path: string,
  init?: RequestInit,
  beforeDispatch?: () => void,
): Promise<Response> {
  if (!target) throw new Error("No server configured");
  const signal = init?.signal;
  const cancelled = () => new DOMException("The request was cancelled.", "AbortError");
  if (signal?.aborted) throw cancelled();
  beforeDispatch?.();
  const headers: Record<string, string> = {};
  new Headers(init?.headers).forEach((value, key) => {
    headers[key.toLowerCase()] = value;
  });
  const syncEncoded = encodeBodySync(init?.body, headers);
  const encoded = syncEncoded ?? await encodeBody(init?.body, headers);
  if (syncEncoded === null) {
    // Async encoding yields; revalidate both caller abort and session scope before IPC.
    if (signal?.aborted) throw cancelled();
    beforeDispatch?.();
  }
  const bridge = window.baskrDesktop!;
  const requestId = randomId("request-");
  let abort = () => {};
  const aborted = new Promise<never>((_, reject) => {
    abort = () => {
      reject(cancelled());
      void Promise.resolve(bridge.cancelRequest?.(requestId)).catch(() => {});
    };
  });
  signal?.addEventListener("abort", abort, { once: true });
  let result: BaskrDesktopApiResponse;
  try {
    result = await Promise.race([bridge.apiRequest({
      serverUrl: target,
      path,
      method: (init?.method ?? "GET").toUpperCase(),
      headers,
      ...encoded,
      requestId,
    }), aborted]);
  } catch (error) {
    if (signal?.aborted) throw cancelled();
    const raw = error instanceof Error ? error.message : String(error);
    throw new Error(stripIpcErrorPrefix(raw));
  } finally {
    signal?.removeEventListener("abort", abort);
  }
  const empty = NULL_BODY_STATUSES.includes(result.status);
  return new Response(empty ? null : fromBase64(result.bodyBase64 ?? ""), {
    status: result.status,
    statusText: result.statusText,
    headers: result.headers,
  });
}

/** `fetch` for baskr API paths, sent to the active server or to the override. */
export async function apiFetch(
  path: string,
  init?: RequestInit,
  serverUrlOverride?: string,
  beforeDispatch?: () => void,
): Promise<Response> {
  if (!path.startsWith("/api/")) throw new Error("API paths must start with /api/.");
  const target = serverUrlOverride !== undefined ? serverUrlOverride : (getActiveServer()?.url ?? "");
  if (isDesktopClient()) return desktopFetch(target, path, init, beforeDispatch);
  beforeDispatch?.();
  // A redirect could carry the request body to another origin, and the API
  // signs in with bearer tokens only, so it never needs cookies.
  return fetch(target ? `${target}${path}` : path, {
    ...init,
    redirect: init?.redirect ?? "error",
    credentials: init?.credentials ?? "omit",
  });
}

// ---------------------------------------------------------------------------
// Server check
// ---------------------------------------------------------------------------

const text = (value: unknown) => (typeof value === "string" ? value : "");

/** A name the desktop app can store, or "". It refuses a whole server list
 * over one name that is too long or has control characters. */
function serverName(value: unknown): string {
  const name = text(value).trim();
  // eslint-disable-next-line no-control-regex
  return name.length <= 256 && !/[\u0000-\u001f\u007f-\u009f]/.test(name) ? name : "";
}

function toServerInfo(data: Record<string, unknown>, legacy: boolean): ServerInfo {
  const open = legacy ? Boolean(data.local_mode) : data.auth_mode === "local_open";
  return {
    service: "baskr",
    protocol_version: typeof data.protocol_version === "number" ? data.protocol_version : null,
    server_name: serverName(data.server_name),
    public_server_url: text(data.public_server_url),
    version: text(data.version),
    commit: text(data.commit),
    auth_mode: open ? "local_open" : "token_and_invite",
    invites_enabled: legacy ? !open : Boolean(data.invites_enabled),
    embedding_provider: text(data.embedding_provider),
    classification_provider: text(data.classification_provider),
    classification_model: text(data.classification_model),
    operator_name: text(data.operator_name),
    operator_contact: text(data.operator_contact),
    privacy_url: text(data.privacy_url),
    terms_url: text(data.terms_url),
    source_url: text(data.source_url),
  };
}

async function readObject(response: Response): Promise<Record<string, unknown> | null> {
  try {
    const data: unknown = await response.json();
    return data && typeof data === "object" && !Array.isArray(data) ? data as Record<string, unknown> : null;
  } catch {
    return null;
  }
}

/** Optional: an older or restricted server may not report its health. */
async function readHealth(url: string, signal: AbortSignal): Promise<ServerHealth | undefined> {
  try {
    const data = await readObject(await apiFetch("/api/health", { signal }, url));
    if (!data || !text(data.status)) return undefined;
    return {
      status: text(data.status),
      postgres: text(data.postgres) || undefined,
      redis: text(data.redis) || undefined,
      scheduler: text(data.scheduler) || undefined,
    };
  } catch {
    return undefined;
  }
}

/** The name a server gives itself, or "" when it does not say. */
export async function fetchServerName(serverUrl: string): Promise<string> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), PROBE_TIMEOUT_MS);
  try {
    const response = await apiFetch("/api/server/info", { signal: controller.signal }, serverUrl);
    return response.ok ? serverName((await readObject(response))?.server_name) : "";
  } catch {
    return "";
  } finally {
    window.clearTimeout(timer);
  }
}

export async function probeServer(rawServerUrl: string): Promise<ProbeResult> {
  let serverUrl = rawServerUrl.trim();
  let insecureHttp = false;
  const failed = (error: string): ProbeResult => ({ ok: false, serverUrl, insecureHttp, error });
  try {
    ({ url: serverUrl, insecureHttp } = normalizeServerUrl(rawServerUrl));
  } catch (error) {
    return failed(error instanceof Error ? error.message : "That server address is not valid.");
  }
  if (!serverUrl && isDesktopClient()) return failed("Enter a baskr server URL.");

  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), PROBE_TIMEOUT_MS);
  const { signal } = controller;
  try {
    const health = readHealth(serverUrl, signal);
    let response = await apiFetch("/api/server/info", { signal }, serverUrl);
    const legacy = response.status === 404;
    if (legacy) response = await apiFetch("/api/workspace/instance", { signal }, serverUrl);
    const data = response.ok ? await readObject(response) : null;
    if (!data || !(data.service === "baskr" || "embedding_provider" in data || "local_mode" in data))
      return failed("That address did not respond like a baskr server.");
    return { ok: true, serverUrl, insecureHttp, info: toServerInfo(data, legacy), health: await health };
  } catch {
    return failed("Could not reach that server. Check the address, and that the server is running.");
  } finally {
    window.clearTimeout(timer);
  }
}

export function openExternalLink(url: string): void {
  if (isDesktopClient()) {
    window.baskrDesktop!.openExternal(url).catch(() => console.warn("baskr could not open that link."));
    return;
  }
  window.open(url, "_blank", "noopener,noreferrer");
}
