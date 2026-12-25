// Every URL that crosses the renderer or operating system boundary passes
// through here. Error messages never echo the input: it may hold credentials.

const CONTROL_CHARS = /[\x00-\x1f\x7f]/;
const HTTP_PREFIX = /^https?:\/\//i;
const MAX_URL_LENGTH = 8192;
const MAX_INVITE_LENGTH = 256;

function parseHttpUrl(raw: string, label: string): URL {
  if (typeof raw !== "string" || !raw || raw.length > MAX_URL_LENGTH) throw new Error(`${label} is missing or too long.`);
  if (CONTROL_CHARS.test(raw)) throw new Error(`${label} contains control characters.`);
  // The URL parser repairs input such as "http:host" and "http:\\host".
  if (!HTTP_PREFIX.test(raw)) throw new Error(`${label} must start with http:// or https://.`);
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new Error(`${label} is not a valid URL.`);
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") throw new Error(`${label} must use HTTP or HTTPS.`);
  const authority = raw.replace(HTTP_PREFIX, "").split(/[/\\?#]/, 1)[0];
  if (url.username || url.password || authority.includes("@")) throw new Error(`${label} must not contain credentials.`);
  return url;
}

/** Returns the bare origin of a baskr server, such as "https://baskr.example.org". */
export function validateServerUrl(raw: string): string {
  const url = parseHttpUrl(typeof raw === "string" ? raw.trim() : raw, "Server URL");
  if (/[\\?#]/.test(raw)) throw new Error("Server URL must not contain a query, fragment, or backslash.");
  if (url.pathname !== "/") throw new Error("Server URL must not contain a path.");
  return url.origin;
}

/** Accepts only a path under /api/, with an optional query string. */
export function validateApiPath(raw: string): string {
  if (typeof raw !== "string" || !raw.startsWith("/api/")) throw new Error("API path must start with /api/.");
  if (raw.length > MAX_URL_LENGTH) throw new Error("API path is too long.");
  if (CONTROL_CHARS.test(raw)) throw new Error("API path contains control characters.");
  if (raw.includes("\\") || raw.includes("#")) throw new Error("API path contains a forbidden character.");

  const pathname = raw.split("?", 1)[0];
  if (pathname.includes("//")) throw new Error("API path contains an empty segment.");
  // Decode until stable, so a double-encoded separator is rejected as well.
  let decoded = pathname;
  for (;;) {
    if (/%(?:2f|5c)/i.test(decoded)) throw new Error("API path contains an encoded separator.");
    if (CONTROL_CHARS.test(decoded)) throw new Error("API path contains control characters.");
    if (decoded.split("/").some((segment) => segment === "." || segment === "..")) {
      throw new Error("API path contains a relative segment.");
    }
    let next: string;
    try {
      next = decodeURIComponent(decoded);
    } catch {
      // A literal percent sign that only appears after decoding is harmless.
      if (decoded === pathname) throw new Error("API path contains invalid percent-encoding.");
      break;
    }
    if (next === decoded) break;
    decoded = next;
  }

  const base = "http://baskr.invalid";
  const url = new URL(raw, base);
  if (url.origin !== base || !url.pathname.startsWith("/api/")) throw new Error("API path leaves /api/.");
  return url.pathname + url.search;
}

/** Accepts a web link that is safe to hand to the system browser. */
export function validateExternalUrl(raw: string): string {
  return parseHttpUrl(raw, "Link").href;
}

/** Parses baskr://connect?server=...&invite=..., or returns null. */
export function parseConnectUri(raw: string): { serverUrl: string; inviteCode: string | null } | null {
  if (typeof raw !== "string" || raw.length > MAX_URL_LENGTH || CONTROL_CHARS.test(raw)) return null;
  // Windows may add a slash before the query when it launches the handler.
  const match = /^baskr:\/\/connect\/?\?([^#]*)$/i.exec(raw);
  if (!match) return null;
  const params = new URLSearchParams(match[1]);
  const servers = params.getAll("server");
  const invites = params.getAll("invite");
  if (servers.length !== 1 || invites.length > 1) return null;
  const inviteCode = invites[0] || null;
  if (inviteCode && (inviteCode.length > MAX_INVITE_LENGTH || CONTROL_CHARS.test(inviteCode))) return null;
  try {
    return { serverUrl: validateServerUrl(servers[0]), inviteCode };
  } catch {
    return null;
  }
}
