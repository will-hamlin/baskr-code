import { promises as fs } from "node:fs";
import path from "node:path";

export const APP_SCHEME = "baskr-app";
export const APP_HOST = "app";
export const APP_ORIGIN = `${APP_SCHEME}://${APP_HOST}`;

export const CONTENT_SECURITY_POLICY = [
  "default-src 'self' baskr-app:",
  "img-src 'self' baskr-app: data: blob:",
  "font-src 'self' baskr-app: data:",
  "style-src 'self' baskr-app: 'unsafe-inline'",
  "script-src 'self' baskr-app:",
  "connect-src 'self' baskr-app:",
  "object-src 'none'",
  "base-uri 'self'",
  "frame-ancestors 'none'",
].join("; ");

const MIME_TYPES: Record<string, string> = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".map": "application/json; charset=utf-8",
  ".txt": "text/plain; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".gif": "image/gif",
  ".webp": "image/webp",
  ".ico": "image/x-icon",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
  ".ttf": "font/ttf",
  ".mp4": "video/mp4",
  ".webm": "video/webm",
  ".wasm": "application/wasm",
};

export function contentType(file: string): string {
  return MIME_TYPES[path.extname(file).toLowerCase()] ?? "application/octet-stream";
}

/** True only for documents served by this app's own scheme and host. */
export function isAppUrl(raw: string | undefined): boolean {
  return typeof raw === "string" && raw.startsWith(`${APP_ORIGIN}/`);
}

/** Maps a URL pathname to a file inside distRoot, or null if it would escape. */
export function resolveStaticPath(distRoot: string, pathname: string): string | null {
  const root = path.resolve(distRoot);
  const indexHtml = path.join(root, "index.html");
  let decoded: string;
  try {
    decoded = decodeURIComponent(pathname);
  } catch {
    return null;
  }
  // Colons name drives and alternate data streams on Windows.
  if (/[\x00-\x1f\x7f\\:]/.test(decoded) || decoded.split("/").includes("..")) return null;
  const relative = decoded.replace(/^\/+/, "");
  const resolved = relative ? path.resolve(root, relative) : indexHtml;
  if (resolved !== indexHtml && !resolved.startsWith(root + path.sep)) return null;
  return resolved;
}

/** Compares two paths that realpath has already resolved. */
export function isInsideRealRoot(realRoot: string, realFile: string, platform: string = process.platform): boolean {
  const fold = (value: string) => (platform === "win32" ? value.toLowerCase() : value);
  const root = fold(realRoot);
  return fold(realFile).startsWith(root.endsWith(path.sep) ? root : root + path.sep);
}

/** Reads a file, or returns null if it is missing and "outside" if a link leads out of distRoot. */
async function readContained(distRoot: string, file: string): Promise<Buffer | "outside" | null> {
  try {
    const [realRoot, realFile] = await Promise.all([fs.realpath(distRoot), fs.realpath(file)]);
    if (!isInsideRealRoot(realRoot, realFile)) return "outside";
    // Read the path that was checked rather than following the link again.
    return await fs.readFile(realFile);
  } catch {
    return null;
  }
}

/** Serves the built web client, with an index.html fallback for app routes. */
export function createStaticHandler(distRoot: string): (request: Request) => Promise<Response> {
  const headers = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
  };
  const fail = (status: number, message: string) =>
    new Response(message, { status, headers: { ...headers, "Content-Type": "text/plain; charset=utf-8" } });

  return async (request) => {
    if (!isAppUrl(request.url)) return fail(404, "Not found");
    if (request.method !== "GET" && request.method !== "HEAD") return fail(405, "Method not allowed");
    const file = resolveStaticPath(distRoot, new URL(request.url).pathname);
    if (!file) return fail(403, "Forbidden");

    let served = file;
    let body = await readContained(distRoot, file);
    if (!body && !path.extname(file)) {
      served = path.join(path.resolve(distRoot), "index.html");
      body = await readContained(distRoot, served);
    }
    if (body === "outside") return fail(403, "Forbidden");
    if (!body) {
      return fail(404, path.basename(served) === "index.html"
        ? "The client files are missing. Build frontend/user-platform, then restart baskr."
        : "Not found");
    }
    return new Response(request.method === "HEAD" ? null : new Uint8Array(body), {
      status: 200,
      headers: { ...headers, "Content-Type": contentType(served) },
    });
  };
}
