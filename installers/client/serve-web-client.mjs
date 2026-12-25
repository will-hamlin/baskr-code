#!/usr/bin/env node
// Serves the built web client on this computer only. Needs Node and nothing else.
//
//   node serve-web-client.mjs [--port 4173] [--dist <dir>] [--server <url>] [--open]
//   node serve-web-client.mjs --validate-server <url>    Print its origin and exit.

import { spawn } from "node:child_process";
import { promises as fs } from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const HOST = "127.0.0.1";
const here = path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_DIST = path.resolve(here, "../../frontend/user-platform/dist");

const SECURITY_HEADERS = {
  "Content-Security-Policy": "frame-ancestors 'none'",
  "X-Frame-Options": "DENY",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "no-referrer",
  "Cache-Control": "no-cache",
};

const MIME_TYPES = {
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
};

/** Returns the bare origin, and never repeats a rejected value. */
export function validateServerUrl(raw) {
  const value = String(raw).trim();
  if (!/^https?:\/\//i.test(value) || /[\x00-\x20\x7f\\?#@]/.test(value)) {
    throw new Error("The server must be an HTTP or HTTPS address without credentials, a query, or a fragment.");
  }
  let url;
  try {
    url = new URL(value);
  } catch {
    throw new Error("The server is not a valid URL.");
  }
  if (url.pathname !== "/") throw new Error("The server must not contain a path.");
  return url.origin;
}

/** Maps a request path to a file inside dist, or null if it would escape. */
export function resolveStaticPath(dist, pathname) {
  const root = path.resolve(dist);
  let decoded;
  try {
    decoded = decodeURIComponent(pathname);
  } catch {
    return null;
  }
  // Colons name drives and alternate data streams on Windows.
  if (/[\x00-\x1f\x7f\\:]/.test(decoded) || decoded.split("/").includes("..")) return null;
  const resolved = path.resolve(root, decoded.replace(/^\/+/, "") || "index.html");
  return resolved.startsWith(root + path.sep) ? resolved : null;
}

/** Compares two paths that realpath has already resolved. */
function isInsideRealRoot(realRoot, realFile) {
  const fold = (value) => (process.platform === "win32" ? value.toLowerCase() : value);
  const root = fold(realRoot);
  return fold(realFile).startsWith(root.endsWith(path.sep) ? root : root + path.sep);
}

/** Reads a file, or returns null if it is missing and "outside" if a link leads out of dist. */
async function readContained(dist, file) {
  try {
    const [realRoot, realFile] = await Promise.all([fs.realpath(dist), fs.realpath(file)]);
    if (!isInsideRealRoot(realRoot, realFile)) return "outside";
    // Read the path that was checked rather than following the link again.
    return await fs.readFile(realFile);
  } catch {
    return null;
  }
}

export function createServer({ dist = DEFAULT_DIST, server = null } = {}) {
  // Browsers do not send the fragment, so redirecting "/" to "/#/connect"
  // would request "/" again and never finish.
  const connect = server && `/index.html#/connect?server=${encodeURIComponent(validateServerUrl(server))}`;

  return http.createServer(async (req, res) => {
    const send = (status, headers, body = "") => {
      res.writeHead(status, { ...SECURITY_HEADERS, "Content-Length": Buffer.byteLength(body), ...headers });
      res.end(req.method === "HEAD" ? undefined : body);
    };
    const fail = (status, message) => send(status, { "Content-Type": "text/plain; charset=utf-8" }, message);

    if (req.method !== "GET" && req.method !== "HEAD") return fail(405, "Method not allowed\n");
    const pathname = req.url.split(/[?#]/, 1)[0];
    if (!pathname.startsWith("/")) return fail(400, "Bad request\n");
    if (pathname === "/" && connect) return send(302, { Location: connect });

    let file = resolveStaticPath(dist, pathname);
    if (!file) return fail(403, "Forbidden\n");
    let body = await readContained(dist, file);
    if (!body && !path.extname(file)) {
      file = path.join(path.resolve(dist), "index.html");
      body = await readContained(dist, file);
    }
    if (body === "outside") return fail(403, "Forbidden\n");
    if (!body) return fail(404, "Not found\n");
    send(200, { "Content-Type": MIME_TYPES[path.extname(file).toLowerCase()] ?? "application/octet-stream" }, body);
  });
}

function parseArgs(argv) {
  const options = { port: 4173, dist: DEFAULT_DIST, server: null, open: false, validateServer: null };
  const args = argv.flatMap((arg) => (/^--[\w-]+=/.test(arg) ? [arg.slice(0, arg.indexOf("=")), arg.slice(arg.indexOf("=") + 1)] : [arg]));
  while (args.length) {
    const name = args.shift();
    if (name === "--open") {
      options.open = true;
      continue;
    }
    // An unknown argument may be a mistyped --server value, so do not repeat it.
    if (!["--port", "--dist", "--server", "--validate-server"].includes(name)) {
      throw new Error("Unknown option. Use --port, --dist, --server, --validate-server, or --open.");
    }
    const value = args.shift();
    if (!value) throw new Error(`${name} needs a value.`);
    if (name === "--port") {
      options.port = /^\d{1,5}$/.test(value) ? Number(value) : NaN;
      if (!(options.port <= 65535)) throw new Error("--port must be a number from 0 to 65535.");
    } else if (name === "--dist") options.dist = path.resolve(value);
    else if (name === "--validate-server") options.validateServer = validateServerUrl(value);
    else options.server = validateServerUrl(value);
  }
  return options;
}

function openBrowser(url) {
  const [command, args] = process.platform === "win32"
    ? ["rundll32.exe", ["url.dll,FileProtocolHandler", url]]
    : [process.platform === "darwin" ? "open" : "xdg-open", [url]];
  const child = spawn(command, args, { stdio: "ignore", detached: true });
  child.on("error", () => console.log("Could not open a browser. Open the address above yourself."));
  child.unref();
}

async function main() {
  const options = parseArgs(process.argv.slice(2));
  if (options.validateServer) {
    console.log(options.validateServer);
    return;
  }
  await fs.access(path.join(options.dist, "index.html")).catch(() => {
    throw new Error(`No web client found in ${options.dist}. Build frontend/user-platform first.`);
  });
  const server = createServer(options);
  server.on("error", (error) => {
    console.error(error.code === "EADDRINUSE" ? `Port ${options.port} is in use. Choose another with --port.` : error.message);
    process.exit(1);
  });
  server.listen(options.port, HOST, () => {
    const url = `http://${HOST}:${server.address().port}/`;
    console.log(`baskr web client: ${url}`);
    console.log("Press Ctrl+C to stop.");
    if (options.open) openBrowser(url);
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(await fs.realpath(process.argv[1])).href) {
  main().catch((error) => {
    console.error(error.message);
    process.exit(1);
  });
}
