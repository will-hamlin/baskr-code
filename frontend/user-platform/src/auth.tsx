import {
  createContext,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";
import {
  apiFetch,
  connectHash,
  fetchServerName,
  getActiveServer,
  getSavedServers,
  hydrateClientConfig,
  isDesktopClient,
  newServerId,
  removeServerProfile,
  renameServerProfile,
  saveServerProfile,
  serverHost,
  setActiveServer,
  type ServerProfile,
} from "./clientConfig";
import { scopedRequest } from "./api";
import type { ServerActions, ServerTarget } from "./components/auth/TokenEntryScreen";
import SignedOut, { CONNECT_HASH, isEntryRoute, showSignIn, wantsConnect, wantsSignIn } from "./landing/SignedOut";

export const AUTH_TOKEN_KEY = "baskr:auth-token";
export const AUTH_REQUIRED_EVENT = "baskr:auth-required";
export const AUTH_REVOKED_KEY = "baskr:revoked-rotations";

const REVOKED_CHANNEL_NAME = "baskr:auth-rotation";
const MAX_REVOKED_DIGESTS = 20;

const SHA256_K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

const rotr = (value: number, bits: number) => (value >>> bits) | (value << (32 - bits));

/** Synchronous FIPS 180-4 SHA-256 hex digest so revoked tokens are never stored
 * in plaintext across tabs. */
function sha256Hex(input: string): string {
  const bytes = new TextEncoder().encode(input);
  const bitLength = bytes.length * 8;
  const paddedLength = Math.ceil((bytes.length + 9) / 64) * 64;
  const padded = new Uint8Array(paddedLength);
  padded.set(bytes);
  padded[bytes.length] = 0x80;
  const view = new DataView(padded.buffer);
  view.setUint32(paddedLength - 8, Math.floor(bitLength / 0x100000000), false);
  view.setUint32(paddedLength - 4, bitLength >>> 0, false);

  let h0 = 0x6a09e667;
  let h1 = 0xbb67ae85;
  let h2 = 0x3c6ef372;
  let h3 = 0xa54ff53a;
  let h4 = 0x510e527f;
  let h5 = 0x9b05688c;
  let h6 = 0x1f83d9ab;
  let h7 = 0x5be0cd19;
  const w = new Uint32Array(64);

  for (let offset = 0; offset < paddedLength; offset += 64) {
    for (let i = 0; i < 16; i++) w[i] = view.getUint32(offset + i * 4, false);
    for (let i = 16; i < 64; i++) {
      const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
      const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    let a = h0;
    let b = h1;
    let c = h2;
    let d = h3;
    let e = h4;
    let f = h5;
    let g = h6;
    let h = h7;
    for (let i = 0; i < 64; i++) {
      const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
      const ch = (e & f) ^ (~e & g);
      const temp1 = (h + S1 + ch + SHA256_K[i] + w[i]) >>> 0;
      const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const temp2 = (S0 + maj) >>> 0;
      h = g;
      g = f;
      f = e;
      e = (d + temp1) >>> 0;
      d = c;
      c = b;
      b = a;
      a = (temp1 + temp2) >>> 0;
    }
    h0 = (h0 + a) >>> 0;
    h1 = (h1 + b) >>> 0;
    h2 = (h2 + c) >>> 0;
    h3 = (h3 + d) >>> 0;
    h4 = (h4 + e) >>> 0;
    h5 = (h5 + f) >>> 0;
    h6 = (h6 + g) >>> 0;
    h7 = (h7 + h) >>> 0;
  }
  return [h0, h1, h2, h3, h4, h5, h6, h7].map(word => word.toString(16).padStart(8, "0")).join("");
}

export function revokedTokenDigest(serverUrl: string, token: string): string {
  return sha256Hex(`${serverUrl}\0${token}`);
}

export interface AuthSession {
  tenant: {
    id: string;
    name: string;
    is_operator?: boolean;
    kind: "lab" | "topic";
  };
}

interface AuthContextValue {
  session: AuthSession;
  signOut?: () => void;
  /** True when the server runs without sign-in. */
  localMode: boolean;
  /** Null when the client uses the server that served the page. */
  activeServer: ServerProfile | null;
  /** Opens the connect screen. The current sign-in is kept until it changes. */
  switchServer: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

// ---------------------------------------------------------------------------
// Tokens. Each belongs to one server and is only ever read for that server. In
// the browser they live in web storage. In the desktop app the encrypted store
// is asynchronous, so a mirror in memory answers getAuthToken().
// ---------------------------------------------------------------------------

/** Null records that a token was cleared, so a slow read cannot restore it. */
const desktopTokens = new Map<string, string | null>();
const desktopRemembered = new Set<string>();
let desktopWrites: Promise<unknown> = Promise.resolve();

/** Queued so that a clear and a set for one server land in order. Resolves
 * true only when the underlying encrypted-store write actually succeeded. */
function writeDesktop(write: () => Promise<void>): Promise<boolean> {
  const result = desktopWrites.then(
    () => write().then(() => true, () => {
      console.warn("baskr could not update the encrypted token store.");
      return false;
    }),
  );
  desktopWrites = result;
  return result;
}

async function loadDesktopToken({ id, url }: { id: string; url: string }): Promise<string | null> {
  if (!desktopTokens.has(id)) {
    await desktopWrites;
    const token = await window.baskrDesktop!.getToken(id, url).catch(() => null);
    // A sign-in or sign-out during the read is newer than what was read.
    if (token && !desktopTokens.has(id)) {
      desktopTokens.set(id, token);
      desktopRemembered.add(id);
    }
  }
  return desktopTokens.get(id) ?? null;
}

const activeUrl = () => getActiveServer()?.url ?? "";
const tokenKey = (url: string) => (url ? `${AUTH_TOKEN_KEY}:${url}` : AUTH_TOKEN_KEY);

function browserToken(url: string): string | null {
  return window.sessionStorage.getItem(tokenKey(url)) ?? window.localStorage.getItem(tokenKey(url));
}

export function getAuthToken(): string | null {
  if (isDesktopClient()) return desktopTokens.get(getActiveServer()?.id ?? "") ?? null;
  return browserToken(activeUrl());
}

// ---------------------------------------------------------------------------
// Sessions. Work that spans several requests captures a scope when it starts.
// The generation moves on with every sign-in, sign-out, server switch, and
// token change, so an old scope can never act on a newer session.
// ---------------------------------------------------------------------------

export interface SessionScope {
  generation: number;
  serverId: string | null;
  serverUrl: string;
  token: string | null;
  remember: boolean;
}

/** Where a token is stored. */
type TokenSlot = { id?: string | null; url: string };

let sessionGeneration = 0;
let sessionServer = "";
const sessionListeners = new Set<() => void>();

function notifySessionChange(): void {
  for (const listener of [...sessionListeners]) listener();
}

export function subscribeSessionChange(listener: () => void): () => void {
  sessionListeners.add(listener);
  return () => {
    sessionListeners.delete(listener);
  };
}

function bumpGeneration(): void {
  sessionGeneration++;
  notifySessionChange();
}

export interface PendingRotatedToken {
  id: string;
  serverUrl: string;
  host: string;
  token: string;
  saved: boolean;
  switched: boolean;
  saving?: boolean;
}

let nextRotationId = 1;
let pendingRotatedTokens: PendingRotatedToken[] = [];
const acknowledgedRotationIds = new Set<string>();
const rotatedTokenListeners = new Set<() => void>();

function emitRotatedTokens(): void {
  for (const listener of [...rotatedTokenListeners]) listener();
}

function upsertPendingRotatedToken(next: PendingRotatedToken): void {
  if (acknowledgedRotationIds.has(next.id)) return;
  const index = pendingRotatedTokens.findIndex(item => item.id === next.id);
  if (index >= 0) pendingRotatedTokens = pendingRotatedTokens.map((item, i) => (i === index ? next : item));
  else pendingRotatedTokens = [...pendingRotatedTokens, next];
  emitRotatedTokens();
}

let crossTabCleanup: (() => void) | null = null;
let activeBroadcastChannel: BroadcastChannel | null = null;

interface RevokedDigestEntry {
  serverUrl: string;
  digest: string;
}

function readRevokedEntries(): RevokedDigestEntry[] {
  try {
    const raw = window.localStorage.getItem(AUTH_REVOKED_KEY);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (entry): entry is RevokedDigestEntry =>
        typeof entry === "object" &&
        entry !== null &&
        typeof (entry as RevokedDigestEntry).serverUrl === "string" &&
        typeof (entry as RevokedDigestEntry).digest === "string",
    );
  } catch {
    return [];
  }
}

function readRevokedDigests(): Set<string> {
  return new Set(readRevokedEntries().map(entry => `${entry.serverUrl}\0${entry.digest}`));
}

function recordRevokedDigest(serverUrl: string, digest: string): void {
  if (isDesktopClient()) return;
  try {
    const existing = readRevokedEntries().filter(
      entry => !(entry.serverUrl === serverUrl && entry.digest === digest),
    );
    const next = [...existing, { serverUrl, digest }].slice(-MAX_REVOKED_DIGESTS);
    window.localStorage.setItem(AUTH_REVOKED_KEY, JSON.stringify(next));
  } catch {
    // Storage may be full or blocked; local retirement and BroadcastChannel still run.
  }
  if (typeof BroadcastChannel !== "undefined") {
    try {
      const channel = activeBroadcastChannel ?? new BroadcastChannel(REVOKED_CHANNEL_NAME);
      channel.postMessage({ type: "revoked", serverUrl, digest });
      if (channel !== activeBroadcastChannel) channel.close();
    } catch {
      // BroadcastChannel is optional.
    }
  }
}

function retireRevokedByDigest(serverUrl: string, digest: string): void {
  let removed = false;
  const next = pendingRotatedTokens.filter((item) => {
    if (item.serverUrl === serverUrl && revokedTokenDigest(item.serverUrl, item.token) === digest) {
      acknowledgedRotationIds.add(item.id);
      removed = true;
      return false;
    }
    return true;
  });
  if (removed) {
    pendingRotatedTokens = next;
    emitRotatedTokens();
  }
}

function retireMatchingDigestSet(digests: Set<string>): boolean {
  if (digests.size === 0 || pendingRotatedTokens.length === 0) return false;
  let removed = false;
  const next = pendingRotatedTokens.filter((item) => {
    if (digests.has(`${item.serverUrl}\0${revokedTokenDigest(item.serverUrl, item.token)}`)) {
      acknowledgedRotationIds.add(item.id);
      removed = true;
      return false;
    }
    return true;
  });
  if (removed) pendingRotatedTokens = next;
  return removed;
}

function pruneRevokedFromStorage(): void {
  if (isDesktopClient() || pendingRotatedTokens.length === 0) return;
  if (retireMatchingDigestSet(readRevokedDigests())) emitRotatedTokens();
}

export function getPendingRotatedTokens(): PendingRotatedToken[] {
  if (!isDesktopClient() && pendingRotatedTokens.length > 0) {
    // Avoid emitting synchronously during a React render; notify siblings on a microtask.
    if (retireMatchingDigestSet(readRevokedDigests())) queueMicrotask(emitRotatedTokens);
  }
  return [...pendingRotatedTokens];
}

export function dismissRotatedToken(id?: string): void {
  if (id === undefined) {
    for (const item of pendingRotatedTokens) acknowledgedRotationIds.add(item.id);
    pendingRotatedTokens = [];
    emitRotatedTokens();
    return;
  }
  acknowledgedRotationIds.add(id);
  const next = pendingRotatedTokens.filter(item => item.id !== id);
  if (next.length !== pendingRotatedTokens.length) {
    pendingRotatedTokens = next;
    emitRotatedTokens();
  }
}

function retireRevokedRotatedTokens(
  serverUrl: string,
  revokedToken: string | null,
  { broadcast = false }: { broadcast?: boolean } = {},
): void {
  if (!revokedToken) return;
  let removed = false;
  const next = pendingRotatedTokens.filter((item) => {
    if (item.serverUrl === serverUrl && item.token === revokedToken) {
      acknowledgedRotationIds.add(item.id);
      removed = true;
      return false;
    }
    return true;
  });
  if (removed) {
    pendingRotatedTokens = next;
    emitRotatedTokens();
  }
  if (broadcast) recordRevokedDigest(serverUrl, revokedTokenDigest(serverUrl, revokedToken));
}

function startCrossTabListener(): void {
  if (crossTabCleanup || isDesktopClient()) return;
  const onStorage = (event: StorageEvent) => {
    if (event.key === AUTH_REVOKED_KEY || event.key === null) pruneRevokedFromStorage();
  };
  window.addEventListener("storage", onStorage);
  let channel: BroadcastChannel | null = null;
  if (typeof BroadcastChannel !== "undefined") {
    try {
      channel = new BroadcastChannel(REVOKED_CHANNEL_NAME);
      channel.onmessage = (event: MessageEvent) => {
        const data = event.data;
        if (
          typeof data === "object" &&
          data !== null &&
          data.type === "revoked" &&
          typeof data.serverUrl === "string" &&
          typeof data.digest === "string"
        ) {
          retireRevokedByDigest(data.serverUrl, data.digest);
        }
      };
      activeBroadcastChannel = channel;
    } catch {
      channel = null;
    }
  }
  crossTabCleanup = () => {
    window.removeEventListener("storage", onStorage);
    if (channel) {
      channel.onmessage = null;
      channel.close();
      if (activeBroadcastChannel === channel) activeBroadcastChannel = null;
    }
    crossTabCleanup = null;
  };
}

export function subscribeRotatedToken(listener: () => void): () => void {
  if (rotatedTokenListeners.size === 0) startCrossTabListener();
  rotatedTokenListeners.add(listener);
  return () => {
    rotatedTokenListeners.delete(listener);
    if (rotatedTokenListeners.size === 0 && crossTabCleanup) crossTabCleanup();
  };
}

function currentGeneration(): number {
  const server = getActiveServer();
  const key = server ? `${server.id} ${server.url}` : "";
  if (key !== sessionServer) {
    sessionServer = key;
    bumpGeneration();
  }
  return sessionGeneration;
}

export function getSessionScope(): SessionScope {
  const server = getActiveServer();
  const serverUrl = server?.url ?? "";
  const token = getAuthToken();
  return {
    generation: currentGeneration(),
    serverId: server?.id ?? null,
    serverUrl,
    token,
    remember: isDesktopClient()
      ? desktopRemembered.has(server?.id ?? "")
      : token !== null && window.localStorage.getItem(tokenKey(serverUrl)) === token,
  };
}

export function isSessionScopeCurrent(scope: SessionScope): boolean {
  return scope.generation === currentGeneration();
}

/** Call whenever a stored token changes. */
function tokenChanged(url: string): void {
  if (url === activeUrl()) bumpGeneration();
}

function storeDesktopToken({ id, url }: TokenSlot, token: string, remember: boolean): Promise<boolean> {
  if (!id) return Promise.resolve(false);
  tokenChanged(url);
  desktopTokens.set(id, token);
  if (remember) desktopRemembered.add(id);
  if (desktopRemembered.has(id)) return writeDesktop(() => window.baskrDesktop!.setToken(id, token, url));
  return Promise.resolve(true);
}

/** Stores the active server's token. Replacing a token that was remembered on
 * this device keeps it remembered. */
export function setAuthToken(token: string, remember = false): void {
  if (isDesktopClient()) {
    storeDesktopToken(getActiveServer() ?? { url: "" }, token, remember);
    return;
  }
  const key = tokenKey(activeUrl());
  const keep = remember || (activeUrl() !== "" && window.localStorage.getItem(key) !== null);
  clearAuthToken();
  window.sessionStorage.setItem(key, token);
  if (keep) window.localStorage.setItem(key, token);
}

/** Changes the token stored for the scope's server, whichever server is active
 * now, but only where the scope's own token is still the one stored. */
async function swapStoredToken(scope: SessionScope, next: string | null): Promise<boolean> {
  const { serverId: id, serverUrl: url, token } = scope;
  if (!token) return false;
  if (isDesktopClient()) {
    if (!id) return false;
    await loadDesktopToken({ id, url });
    if (desktopTokens.get(id) !== token) return false;
    if (next === null) {
      clearTokenFor({ id, url });
      await desktopWrites;
      return true;
    }
    const writeOk = await storeDesktopToken({ id, url }, next, false);
    return writeOk && desktopTokens.get(id) === next;
  }
  let swapped = false;
  let failed = false;
  for (const storage of [window.sessionStorage, window.localStorage]) {
    let existing: string | null;
    try {
      existing = storage.getItem(tokenKey(url));
    } catch {
      failed = true;
      continue;
    }
    if (existing !== token) continue;
    if (next === null) {
      storage.removeItem(tokenKey(url));
      swapped = true;
    } else {
      try {
        storage.setItem(tokenKey(url), next);
        swapped = true;
      } catch {
        failed = true;
      }
    }
  }
  if (swapped) tokenChanged(url);
  return swapped && !failed;
}

/** Replaces the token of the session a rotation started in. False means that
 * session's sign-in was removed or replaced, or storage failed, and the token
 * must be shown for manual recovery. */
export async function replaceSessionToken(scope: SessionScope, nextToken: string): Promise<boolean> {
  if (!isSessionScopeCurrent(scope)) return swapStoredToken(scope, nextToken);
  const { serverId: id, serverUrl: url } = scope;
  if (isDesktopClient()) {
    if (!id) return false;
    const writeOk = await storeDesktopToken({ id, url }, nextToken, scope.remember);
    return writeOk && desktopTokens.get(id) === nextToken;
  }
  const key = tokenKey(url);
  let rememberMatches = false;
  try {
    rememberMatches = scope.remember && window.localStorage.getItem(key) === scope.token;
  } catch {
    return false;
  }
  tokenChanged(url);
  let sessionSaved = false;
  try {
    window.sessionStorage.setItem(key, nextToken);
    sessionSaved = true;
  } catch {
    return false;
  }
  // Another tab may have signed in and been remembered since.
  if (rememberMatches) {
    try {
      window.localStorage.setItem(key, nextToken);
    } catch {
      return false;
    }
  }
  return sessionSaved;
}

/** Removes a token its server has revoked, without touching a newer one. */
export async function forgetSessionToken(scope: SessionScope): Promise<void> {
  retireRevokedRotatedTokens(scope.serverUrl, scope.token, { broadcast: true });
  await swapStoredToken(scope, null);
}

/** Rotates the token for the captured session. If the person switched servers,
 * signed out, or storage failed before the new token could be saved, surfaces
 * it in a persistent recovery banner so workspace access can never be lost silently. */
export async function rotateSessionToken(scope: SessionScope): Promise<{
  id: string;
  token: string;
  saved: boolean;
  switched: boolean;
}> {
  if (!isSessionScopeCurrent(scope))
    throw new DOMException("Server or session changed before the request completed.", "AbortError");
  const result = await scopedRequest<{ token: string }>(
    scope,
    "/api/auth/rotate",
    { method: "POST" },
    { abortOnSessionChange: false },
  );
  retireRevokedRotatedTokens(scope.serverUrl, scope.token, { broadcast: true });
  const id = `rot-${nextRotationId++}`;
  let initiallySwitched = true;
  try {
    initiallySwitched = !isSessionScopeCurrent(scope);
  } catch {
    initiallySwitched = true;
  }
  // Record immediately (without flashing an error banner while persistence is in flight)
  // so a sign-out, switch, or concurrent rotation can never drop the only valid token.
  upsertPendingRotatedToken({
    id,
    serverUrl: scope.serverUrl,
    host: serverHost(scope.serverUrl),
    token: result.token,
    saved: false,
    switched: initiallySwitched,
    saving: true,
  });
  let saved = false;
  try {
    saved = await replaceSessionToken(scope, result.token);
  } catch {
    saved = false;
  }
  let stillActive = false;
  try {
    stillActive = (getActiveServer()?.id ?? null) === scope.serverId &&
      activeUrl() === scope.serverUrl && getAuthToken() === result.token;
  } catch {
    saved = false;
    stillActive = false;
  }
  const switched = !stillActive;
  if (!acknowledgedRotationIds.has(id)) {
    upsertPendingRotatedToken({
      id,
      serverUrl: scope.serverUrl,
      host: serverHost(scope.serverUrl),
      token: result.token,
      saved,
      switched,
      saving: false,
    });
  }
  return { id, token: result.token, saved, switched };
}

/** Signs out, unless the session has changed since the caller captured it.
 * When given a scope, removes only that scope's exact token via
 * compare-and-swap so a stale tab cannot erase a newer rotated credential. */
export function signOutForSession(scopeOrGeneration: SessionScope | number): void {
  if (typeof scopeOrGeneration !== "number") {
    // Retire the exact rejected credential even if the session has already moved on.
    retireRevokedRotatedTokens(scopeOrGeneration.serverUrl, scopeOrGeneration.token, { broadcast: true });
  }
  const expected = typeof scopeOrGeneration === "number" ? scopeOrGeneration : scopeOrGeneration.generation;
  if (expected !== currentGeneration()) return;
  if (typeof scopeOrGeneration === "number") {
    clearAuthToken();
    window.dispatchEvent(new Event(AUTH_REQUIRED_EVENT));
    return;
  }
  // Remove only the rejected token synchronously for browser storage (and
  // asynchronously for desktop encrypted storage); leave any newer token alone.
  void forgetSessionToken(scopeOrGeneration);
  window.dispatchEvent(new CustomEvent(AUTH_REQUIRED_EVENT, { detail: { preserveStored: true } }));
}

function clearTokenFor(server: TokenSlot): void {
  tokenChanged(server.url);
  let invalidated = false;
  pendingRotatedTokens = pendingRotatedTokens.map((record) => {
    if (record.serverUrl !== server.url || acknowledgedRotationIds.has(record.id)) return record;
    invalidated = true;
    return { ...record, saved: false, switched: true };
  });
  if (invalidated) emitRotatedTokens();
  if (isDesktopClient()) {
    const { id } = server;
    if (!id) return;
    desktopTokens.set(id, null);
    desktopRemembered.delete(id);
    writeDesktop(() => window.baskrDesktop!.clearToken(id));
    return;
  }
  window.sessionStorage.removeItem(tokenKey(server.url));
  window.localStorage.removeItem(tokenKey(server.url));
}

export function clearAuthToken(): void {
  clearTokenFor(getActiveServer() ?? { url: "" });
}

const savedServer = (url: string) => getSavedServers().find(server => server.url === url);

async function storedToken(url: string): Promise<string | null> {
  if (!isDesktopClient()) return browserToken(url);
  const server = savedServer(url);
  return server ? loadDesktopToken(server) : null;
}

/** Saves the server that just accepted a sign-in and makes it the active one. */
function activateServer({ url, name }: ServerTarget): void {
  if (!url) {
    setActiveServer(null);
    sessionServer = "";
    bumpGeneration();
    return;
  }
  const existing = savedServer(url);
  const saved = saveServerProfile({
    id: existing?.id ?? newServerId(),
    name: name || existing?.name || serverHost(url),
    url,
    lastConnectedAt: new Date().toISOString(),
  });
  setActiveServer(saved.id);
  sessionServer = `${saved.id} ${saved.url}`;
  bumpGeneration();
}

class Unauthorized extends Error {}

export async function validateAuthToken(token?: string, serverUrl = activeUrl()): Promise<AuthSession> {
  const headers = token ? { Authorization: `Bearer ${token}` } : undefined;
  let response = await apiFetch("/api/auth/session", { headers }, serverUrl);

  // Rolling-deploy compatibility: an older server can predate the
  // lightweight session endpoint. A protected context read still proves the
  // token is valid; tenant identity appears automatically after the backend
  // change is deployed.
  if (response.status === 404) {
    response = await apiFetch("/api/context", { headers }, serverUrl);
    if (response.ok) {
      if (!token && !Array.isArray((await response.json()).items)) {
        throw new Error("Unexpected context response");
      }
      return {
        tenant: { id: "authenticated", name: "Researcher", kind: "lab" },
      };
    }
  }

  if (!response.ok) {
    if (response.status === 401) {
      if (token) retireRevokedRotatedTokens(serverUrl, token, { broadcast: true });
      throw new Unauthorized("That access token was not accepted.");
    }
    throw new Error("Baskr could not verify the token. Please try again.");
  }
  const session: AuthSession = await response.json();
  if (!session?.tenant?.id) throw new Error("Unexpected session response");
  return session;
}

function LoadingScreen() {
  return (
    <main className="auth-page">
      <p role="status">Opening your workspace…</p>
    </main>
  );
}

function RotatedTokenRecovery({ forceShow }: { forceShow: boolean }) {
  const [rotatedList, setRotatedList] = useState<PendingRotatedToken[]>(getPendingRotatedTokens);
  const [copyErrors, setCopyErrors] = useState<Record<string, string>>({});
  useEffect(() => subscribeRotatedToken(() => {
    const next = getPendingRotatedTokens();
    setRotatedList(next);
    setCopyErrors((current) => {
      const alive = new Set(next.map(item => item.id));
      const filtered: Record<string, string> = {};
      for (const [id, message] of Object.entries(current)) {
        if (alive.has(id)) filtered[id] = message;
      }
      return filtered;
    });
  }), []);
  const visible = rotatedList.filter(item => forceShow || item.switched || (!item.saved && !item.saving));
  if (visible.length === 0) return null;
  return (
    <>
      {visible.map(rotated => (
        <aside key={rotated.id} className="rotated-token-banner" role="alertdialog" aria-label="Save your new access token">
          <div>
            <strong>Save your new access token for {rotated.host}</strong>
            <p>
              {rotated.saved
                ? "Your previous token stopped working when rotation completed. The new token was saved for that server on this device, but copy it now because it cannot be recovered."
                : "Your previous token stopped working when rotation completed. The new token was not saved on this device. Copy it now because it cannot be recovered."}
            </p>
            <code>{rotated.token}</code>
            {copyErrors[rotated.id] && <p role="alert">{copyErrors[rotated.id]}</p>}
          </div>
          <div className="server-buttons">
            <button
              type="button"
              className="secondary-button"
              onClick={() => navigator.clipboard.writeText(rotated.token).catch(() =>
                setCopyErrors(current => ({ ...current, [rotated.id]: "Select and copy the token manually." }))
              )}
            >
              Copy token
            </button>
            <button type="button" className="primary-button" onClick={() => dismissRotatedToken(rotated.id)}>
              I have saved it
            </button>
          </div>
        </aside>
      ))}
    </>
  );
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<AuthSession | null>(null);
  const [checking, setChecking] = useState(true);

  const [attempt, setAttempt] = useState(0);
  const [unavailable, setUnavailable] = useState(false);
  const [siteServer, setSiteServer] = useState(true);
  const [local, setLocal] = useState(false);
  // The connect screen can cover a signed-in workspace, so that opening a
  // connection link never signs anyone out by itself.
  const [connecting, setConnecting] = useState(() => wantsConnect(window.location.hash));

  useEffect(() => {
    let cancelled = false;
    let attemptedToken: string | null = null;
    let attemptedServer: ServerProfile | null = null;
    async function openWorkspace() {
      if (attempt === 0) {
        await hydrateClientConfig();
        if (cancelled) return;
        desktopTokens.clear();
        desktopRemembered.clear();
      }
      if (isDesktopClient()) {
        const server = getActiveServer();
        if (!server) return;
        await loadDesktopToken(server);
        if (cancelled) return;
      }
      try {
        const anonymous = await validateAuthToken();
        if (cancelled) return;
        clearAuthToken();
        setLocal(true);
        setSession(anonymous);
      } catch (error) {
        if (cancelled) return;
        if (!(error instanceof Unauthorized)) throw error;
        const token = getAuthToken();
        if (token) {
          attemptedToken = token;
          attemptedServer = getActiveServer();
          const restored = await validateAuthToken(token);
          if (!cancelled) {
            if (!isDesktopClient()) window.sessionStorage.setItem(tokenKey(activeUrl()), token);
            setSession(restored);
          }
        }
      }
    }
    openWorkspace().catch((error) => {
      if (cancelled) return;
      if (error instanceof Unauthorized) {
        if (attemptedToken) {
          void forgetSessionToken({
            generation: currentGeneration(),
            serverId: attemptedServer?.id ?? null,
            serverUrl: attemptedServer?.url ?? "",
            token: attemptedToken,
            remember: true,
          });
        } else {
          clearAuthToken();
        }
      } else if (error instanceof SyntaxError && !activeUrl()) {
        // A static site, such as the project's own page, answers with the page
        // itself instead of JSON: it has no server to offer or report as down.
        setSiteServer(false);
      } else setUnavailable(true);
    }).finally(() => {
      if (!cancelled) setChecking(false);
    });

    return () => {
      cancelled = true;
    };
  }, [attempt]);

  useEffect(() => {
    const requireAuth = (event: Event) => {
      showSignIn();
      const preserve = event instanceof CustomEvent && Boolean(event.detail?.preserveStored);
      if (!preserve) clearAuthToken();
      else bumpGeneration();
      setLocal(false);
      setSession(null);
      setChecking(false);
    };
    window.addEventListener(AUTH_REQUIRED_EVENT, requireAuth);
    return () => window.removeEventListener(AUTH_REQUIRED_EVENT, requireAuth);
  }, []);

  useEffect(() => {
    const changed = () => setConnecting(wantsConnect(window.location.hash));
    window.addEventListener("hashchange", changed);
    return () => window.removeEventListener("hashchange", changed);
  }, []);

  useEffect(() => {
    if (!isDesktopClient()) return;
    const bridge = window.baskrDesktop!;
    const open = (uri: string) => {
      try {
        window.location.hash = connectHash(uri);
      } catch {
        console.warn("baskr ignored a connection link that is not valid.");
      }
    };
    const unsubscribe = bridge.onConnectUri(open);
    bridge.getPendingConnectUri().then(uri => { if (uri) open(uri); }).catch(() => {});
    return unsubscribe;
  }, []);

  const [, setNamed] = useState(0);
  const enter = (next: AuthSession, isLocal: boolean) => {
    // Sign-in addresses are not app routes: land on the feed.
    if (isEntryRoute(window.location.hash)) window.history.replaceState(null, "", "#/");
    setConnecting(false);
    setUnavailable(false);
    setLocal(isLocal);
    setSession(next);
  };

  // Each of these checks the credential against the chosen server first, and
  // only then makes that server active, so a failed attempt changes nothing.
  const signIn = async (token: string, remember = false, server: ServerTarget = { url: activeUrl() }) => {
    const next = await validateAuthToken(token, server.url);
    activateServer(server);
    clearAuthToken();
    setAuthToken(token, remember);
    enter(next, false);
    const saved = savedServer(server.url);
    if (saved && !server.name) void nameServer(saved);
  };

  /** Replaces the address of a server that was not tested with its own name.
   * Signing in does not wait for this. */
  const nameServer = async (saved: ServerProfile) => {
    const name = await fetchServerName(saved.url);
    if (name && name !== saved.name && renameServerProfile(saved, name)) setNamed(count => count + 1);
  };

  const actions: ServerActions = {
    hasSavedSignIn: async (url) => Boolean(await storedToken(url)),
    openSaved: async (server) => {
      const token = await storedToken(server.url);
      if (!token) throw new Error("Enter an access token for this server.");
      const saved = savedServer(server.url);
      const remembered = isDesktopClient()
        ? desktopRemembered.has(saved?.id ?? "")
        : window.localStorage.getItem(tokenKey(server.url)) === token;
      try {
        const next = await validateAuthToken(token, server.url);
        if (isDesktopClient()) {
          if (!saved?.id || desktopTokens.get(saved.id) !== token)
            throw new Error("Your saved sign-in changed. Try again.");
          activateServer(server);
          setAuthToken(token, remembered);
        } else {
          const key = tokenKey(server.url);
          const currentSession = window.sessionStorage.getItem(key);
          const currentLocal = window.localStorage.getItem(key);
          if ((currentSession ?? currentLocal) !== token || (currentLocal !== null && currentLocal !== token))
            throw new Error("Your saved sign-in changed in another tab. Try again.");
          activateServer(server);
          window.sessionStorage.setItem(key, token);
          if (remembered && currentLocal === token) window.localStorage.setItem(key, token);
        }
        enter(next, false);
      } catch (error) {
        if (!(error instanceof Unauthorized)) throw error;
        await forgetSessionToken({
          generation: 0,
          serverId: saved?.id ?? null,
          serverUrl: server.url,
          token,
          remember: remembered,
        });
        throw new Error("That saved sign-in is no longer accepted. Enter an access token.");
      }
    },
    openLocal: async (server) => {
      const next = await validateAuthToken(undefined, server.url);
      activateServer(server);
      clearAuthToken();
      enter(next, true);
    },
    forget: (id) => {
      const server = getSavedServers().find(item => item.id === id);
      if (!server) return;
      const wasActive = getActiveServer()?.id === id;
      clearTokenFor(server);
      removeServerProfile(id);
      if (wasActive) setSession(null);
    },
  };

  const signOut = () => {
    showSignIn();
    clearAuthToken();
    setSession(null);
  };

  const switchServer = () => {
    window.location.hash = CONNECT_HASH;
    setConnecting(true);
  };

  if (checking) return <LoadingScreen />;
  const activeServer = getActiveServer();
  // A first-time visitor can read the landing page while the server is down,
  // and the sign-in screens let them choose another server. Anyone with a saved
  // token, an app address, or the desktop app is told what went wrong.
  const hash = window.location.hash;
  const showOutage = unavailable && !connecting &&
    (isDesktopClient() || Boolean(getAuthToken()) || (wantsSignIn(hash) && !isEntryRoute(hash)));
  if (showOutage) return (
    <main className="auth-page"><section className="auth-card">
      <h1>Cannot reach the baskr backend</h1>
      <p>{activeServer
        ? `Check that ${activeServer.name} (${serverHost(activeServer.url)}) is running and your connection is available.`
        : "Check that the backend is running and your connection is available."}</p>
      <div className="server-buttons">
        <button className="secondary-button" onClick={() => {
          setChecking(true);
          setUnavailable(false);
          setAttempt(value => value + 1);
        }}>Retry</button>
        <button className="secondary-button" onClick={switchServer}>Connect to another server</button>
      </div>
    </section></main>
  );
  // A link that names a server makes the state of this page's own server
  // irrelevant, and the local web client never has one.
  const linkNamesServer = !activeServer && /^#\/connect\?(?:.*&)?server=[^&]/.test(hash);
  if (!session || connecting) return (
    <>
      <RotatedTokenRecovery forceShow />
      <SignedOut
        onSubmit={signIn}
        actions={actions}
        returnTo={session?.tenant.name}
        siteServer={siteServer}
        notice={unavailable && !linkNamesServer ? `${activeServer?.name ?? "This site's server"} could not be reached. Try again, or connect to another server.` : undefined}
      />
    </>
  );

  return (
    <AuthContext.Provider value={{ session, signOut: local ? undefined : signOut, localMode: local, activeServer, switchServer }}>
      <RotatedTokenRecovery forceShow={false} />
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside AuthProvider");
  return value;
}
