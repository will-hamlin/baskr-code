import { randomBytes } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import type { DesktopState, ServerProfile } from "./types";
import { validateServerUrl } from "./validation";

export interface SafeStorageLike {
  isEncryptionAvailable(): boolean;
  encryptString(plainText: string): Buffer;
  decryptString(encrypted: Buffer): string;
}

const MAX_SERVERS = 100;
const MAX_TOKEN_LENGTH = 8192;
const CONTROL_CHARS = /[\x00-\x1f\x7f]/;

function isText(value: unknown, maxLength: number): value is string {
  return typeof value === "string" && value.length > 0 && value.length <= maxLength && !CONTROL_CHARS.test(value);
}

function requireServerId(value: unknown): string {
  if (!isText(value, 256)) throw new Error("Server ID is invalid.");
  return value;
}

function parseServer(value: unknown): ServerProfile {
  if (typeof value !== "object" || value === null) throw new Error("Server entry is invalid.");
  const { id, name, url, lastConnectedAt } = value as Record<string, unknown>;
  if (!isText(name, 256)) throw new Error("Server name is invalid.");
  const server: ServerProfile = { id: requireServerId(id), name, url: validateServerUrl(url as string) };
  if (isText(lastConnectedAt, 64)) server.lastConnectedAt = lastConnectedAt;
  return server;
}

/** Ties a token to the server it was issued for, so it cannot be read for another. */
function sealToken(serverId: string, origin: string, token: string): string {
  return JSON.stringify({ v: 1, serverId, origin, token });
}

/** Returns the token only if the record names exactly this server and origin. */
function openToken(payload: string, serverId: string, origin: string): string | null {
  let record: Record<string, unknown> | null;
  try {
    record = JSON.parse(payload);
  } catch {
    // Older versions stored the bare token, which names no server.
    return null;
  }
  if (typeof record !== "object" || record === null) return null;
  const matches = record.v === 1 && record.serverId === serverId && record.origin === origin;
  return matches && isText(record.token, MAX_TOKEN_LENGTH) ? record.token : null;
}

/** Persists server profiles in plain JSON and tokens through the OS keychain. */
export class DesktopStore {
  private readonly stateFile: string;
  private readonly tokenFile: string;
  /** Sealed tokens for this session only, used when the OS cannot encrypt them. */
  private readonly memoryTokens = new Map<string, string>();
  private warned = false;

  constructor(
    private readonly userDataDir: string,
    private readonly safeStorage: SafeStorageLike,
    private readonly warn: (message: string) => void = console.warn,
  ) {
    this.stateFile = path.join(userDataDir, "servers.json");
    this.tokenFile = path.join(userDataDir, "tokens.json");
  }

  getState(): DesktopState {
    const raw = this.readObject(this.stateFile);
    const servers: ServerProfile[] = [];
    for (const entry of Array.isArray(raw.servers) ? raw.servers.slice(0, MAX_SERVERS) : []) {
      try {
        const server = parseServer(entry);
        if (!servers.some((known) => known.id === server.id)) servers.push(server);
      } catch {
        // One damaged entry must not hide the others.
      }
    }
    return { activeServerId: servers.find((server) => server.id === raw.activeServerId)?.id ?? null, servers };
  }

  saveState(state: DesktopState): void {
    if (typeof state !== "object" || state === null || !Array.isArray(state.servers)) throw new Error("State is invalid.");
    if (state.servers.length > MAX_SERVERS) throw new Error("Too many servers.");
    const servers = state.servers.map(parseServer);
    if (new Set(servers.map((server) => server.id)).size !== servers.length) throw new Error("Server IDs must be unique.");
    const activeServerId = servers.find((server) => server.id === state.activeServerId)?.id ?? null;
    this.writeAtomic(this.stateFile, { activeServerId, servers });
  }

  /** Returns null unless the saved token belongs to this server ID and origin. */
  getToken(serverId: string, expectedOrigin: string): string | null {
    const id = requireServerId(serverId);
    let origin: string;
    try {
      origin = validateServerUrl(expectedOrigin);
    } catch {
      return null;
    }
    const inMemory = this.memoryTokens.get(id);
    if (inMemory !== undefined) return openToken(inMemory, id, origin);
    const encrypted = this.readTokens().get(id);
    if (!encrypted) return null;
    if (!this.canEncrypt()) return null;
    let payload: string;
    try {
      payload = this.safeStorage.decryptString(Buffer.from(encrypted, "base64"));
    } catch {
      this.warn("A saved token could not be decrypted. Sign in to that server again.");
      return null;
    }
    const token = openToken(payload, id, origin);
    if (token === null) this.warn("A saved token does not belong to the requested server. Sign in to that server again.");
    return token;
  }

  setToken(serverId: string, token: string, serverOrigin: string): void {
    const id = requireServerId(serverId);
    if (!isText(token, MAX_TOKEN_LENGTH)) throw new Error("Token is invalid.");
    const sealed = sealToken(id, validateServerUrl(serverOrigin), token);
    const tokens = this.readTokens();
    if (!this.canEncrypt()) {
      this.memoryTokens.set(id, sealed);
      // An older encrypted token would otherwise come back after a restart.
      if (tokens.delete(id)) this.writeTokens(tokens);
      return;
    }
    let encrypted: string;
    try {
      encrypted = this.safeStorage.encryptString(sealed).toString("base64");
    } catch {
      throw new Error("The operating system could not encrypt the token.");
    }
    tokens.set(id, encrypted);
    this.writeTokens(tokens);
    this.memoryTokens.delete(id);
  }

  clearToken(serverId: string): void {
    const id = requireServerId(serverId);
    this.memoryTokens.delete(id);
    const tokens = this.readTokens();
    if (tokens.delete(id)) this.writeTokens(tokens);
  }

  private canEncrypt(): boolean {
    let available = false;
    try {
      available = this.safeStorage.isEncryptionAvailable();
    } catch {
      // Treated as unavailable.
    }
    if (!available && !this.warned) {
      this.warned = true;
      this.warn("No system keychain is available. Tokens stay in memory and are forgotten when baskr closes.");
    }
    return available;
  }

  private readTokens(): Map<string, string> {
    const entries = Object.entries(this.readObject(this.tokenFile));
    return new Map(entries.filter((entry): entry is [string, string] => typeof entry[1] === "string"));
  }

  private writeTokens(tokens: Map<string, string>): void {
    this.writeAtomic(this.tokenFile, Object.fromEntries(tokens));
  }

  private readObject(file: string): Record<string, unknown> {
    try {
      const value: unknown = JSON.parse(fs.readFileSync(file, "utf8"));
      return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") this.warn(`Could not read ${path.basename(file)}.`);
      return {};
    }
  }

  /** The mode applies on POSIX. Windows inherits the profile directory's ACL. */
  private writeAtomic(file: string, value: unknown): void {
    fs.mkdirSync(this.userDataDir, { recursive: true });
    const temp = `${file}.${process.pid}.${randomBytes(6).toString("hex")}.tmp`;
    try {
      fs.writeFileSync(temp, `${JSON.stringify(value, null, 2)}\n`, { encoding: "utf8", mode: 0o600, flush: true });
      fs.renameSync(temp, file);
    } catch (error) {
      fs.rmSync(temp, { force: true });
      throw error;
    }
  }
}
