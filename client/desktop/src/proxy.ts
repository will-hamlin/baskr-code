import { randomUUID } from "node:crypto";
import type { BaskrDesktopApiRequest, BaskrDesktopApiResponse } from "./types";
import { validateApiPath, validateServerUrl } from "./validation";

export const MAX_UPLOAD_BYTES = 25 * 1024 * 1024;
/** Leaves headroom over the server's 64 MiB workspace export limit. */
export const MAX_RESPONSE_BYTES = 65 * 1024 * 1024;
export const MAX_REDIRECTS = 3;
export const DEFAULT_TIMEOUT_MS = 300_000;
const MAX_REQUEST_ID_LENGTH = 128;

const METHODS = new Set(["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]);
const REDIRECTS = new Set([301, 302, 303, 307, 308]);
const BLOCKED_REQUEST_HEADERS = new Set([
  "host", "content-length", "connection", "keep-alive", "origin", "referer", "transfer-encoding", "te", "trailer",
  "upgrade", "expect", "cookie", "cookie2", "forwarded", "x-real-ip", "x-http-method", "x-http-method-override",
  "x-method-override",
]);
const BLOCKED_REQUEST_PREFIXES = ["proxy-", "sec-", "x-forwarded-"];
// fetch has already decompressed the body, so its original encoding and length no longer apply.
const BLOCKED_RESPONSE_HEADERS = new Set(["set-cookie", "set-cookie2", "content-encoding", "content-length", "transfer-encoding"]);

export type FetchLike = (url: string, init: RequestInit) => Promise<Response>;

function buildHeaders(input: Record<string, string> | undefined): Headers {
  const headers = new Headers();
  for (const [name, value] of Object.entries(input ?? {})) {
    const lower = name.toLowerCase();
    if (BLOCKED_REQUEST_HEADERS.has(lower) || BLOCKED_REQUEST_PREFIXES.some((prefix) => lower.startsWith(prefix))) continue;
    try {
      headers.set(name, value);
    } catch {
      // The original error quotes the value, which may be a bearer token.
      throw new Error("A request header is invalid.");
    }
  }
  return headers;
}

function buildBody(req: BaskrDesktopApiRequest): Buffer<ArrayBuffer> | null {
  const tooLarge = () => new Error("Upload exceeds the 25 MiB limit.");
  if (req.bodyBase64) {
    const text = req.bodyBase64;
    if (typeof text !== "string") throw new Error("Request body is invalid.");
    const padding = text.endsWith("==") ? 2 : text.endsWith("=") ? 1 : 0;
    const expected = (text.length / 4) * 3 - padding;
    if (expected > MAX_UPLOAD_BYTES) throw tooLarge();
    // Buffer skips characters it does not know, so a short result means bad input.
    const decoded = Buffer.from(text, "base64");
    if (decoded.length !== expected) throw new Error("Request body is not valid base64.");
    return decoded;
  }
  if (!req.body) return null;
  if (typeof req.body !== "string") throw new Error("Request body is invalid.");
  if (Buffer.byteLength(req.body) > MAX_UPLOAD_BYTES) throw tooLarge();
  return Buffer.from(req.body, "utf8");
}

function describeFailure(error: unknown): Error {
  const { name, cause } = error as { name?: string; cause?: { code?: unknown } };
  if (name === "TimeoutError" || name === "AbortError") return new Error("The server did not respond in time.");
  const code = typeof cause?.code === "string" ? ` (${cause.code})` : "";
  return new Error(`Could not reach the server${code}.`);
}

async function readBody(response: Response, describe: (error: unknown) => Error): Promise<Buffer> {
  const tooLarge = () => new Error("Response exceeds the 65 MiB limit.");
  if (!response.body) return Buffer.alloc(0);
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  if (Number(response.headers.get("content-length")) > MAX_RESPONSE_BYTES) {
    await reader.cancel().catch(() => undefined);
    throw tooLarge();
  }
  for (;;) {
    let result: Awaited<ReturnType<typeof reader.read>>;
    try {
      result = await reader.read();
    } catch (error) {
      throw describe(error);
    }
    if (result.done) return Buffer.concat(chunks, total);
    total += result.value.byteLength;
    if (total > MAX_RESPONSE_BYTES) {
      await reader.cancel().catch(() => undefined);
      throw tooLarge();
    }
    chunks.push(result.value);
  }
}

/** Resolves a redirect, refusing any target that would leak the bearer token. */
function resolveRedirect(location: string | null, current: string, origin: string): string {
  if (!location) throw new Error("The server sent a redirect without a location.");
  let next: URL;
  try {
    next = new URL(location, current);
  } catch {
    throw new Error("The server sent an invalid redirect.");
  }
  if (next.origin !== origin || next.username || next.password) throw new Error("Blocked a redirect to another origin.");
  if (!next.pathname.startsWith("/api/")) throw new Error("Blocked a redirect outside /api/.");
  return origin + validateApiPath(next.pathname + next.search);
}

/** Sends one API request to the chosen server on behalf of the renderer. */
export async function executeApiRequest(
  req: BaskrDesktopApiRequest,
  fetchImpl: FetchLike = fetch,
  timeoutMs = DEFAULT_TIMEOUT_MS,
  externalSignal?: AbortSignal,
): Promise<BaskrDesktopApiResponse> {
  if (typeof req !== "object" || req === null) throw new Error("Request is invalid.");
  const origin = validateServerUrl(req.serverUrl);
  let url = origin + validateApiPath(req.path);
  let method = String(req.method ?? "GET").toUpperCase();
  if (!METHODS.has(method)) throw new Error("Request method is not allowed.");
  const headers = buildHeaders(req.headers);
  let body = buildBody(req);
  if (body && (method === "GET" || method === "HEAD")) throw new Error(`${method} requests cannot have a body.`);

  const timeoutSignal = AbortSignal.timeout(timeoutMs);
  const signal = externalSignal ? AbortSignal.any([timeoutSignal, externalSignal]) : timeoutSignal;
  const cancelled = () => new Error("The request was cancelled.");
  // Both signals reject fetch with an abort, so ask them which one fired.
  const describe = (error: unknown) =>
    externalSignal?.aborted && !timeoutSignal.aborted ? cancelled() : describeFailure(error);
  for (let hops = 0; ; hops += 1) {
    if (externalSignal?.aborted) throw cancelled();
    let response: Response;
    try {
      response = await fetchImpl(url, { method, headers, body, redirect: "manual", signal });
    } catch (error) {
      throw describe(error);
    }

    if (!REDIRECTS.has(response.status)) {
      const responseHeaders: Record<string, string> = {};
      response.headers.forEach((value, name) => {
        if (!BLOCKED_RESPONSE_HEADERS.has(name)) responseHeaders[name] = value;
      });
      return {
        status: response.status,
        statusText: response.statusText,
        headers: responseHeaders,
        bodyBase64: (await readBody(response, describe)).toString("base64"),
      };
    }

    await response.body?.cancel().catch(() => undefined);
    if (hops >= MAX_REDIRECTS) throw new Error("The server redirected too many times.");
    url = resolveRedirect(response.headers.get("location"), url, origin);
    const becomesGet = response.status === 303 ? method !== "HEAD" : response.status < 303 && method === "POST";
    if (becomesGet) {
      method = "GET";
      body = null;
      for (const name of ["content-type", "content-encoding", "content-language", "content-location"]) headers.delete(name);
    }
  }
}

function requireRequestId(value: unknown): string {
  if (typeof value !== "string" || !value || value.length > MAX_REQUEST_ID_LENGTH) throw new Error("Request ID is invalid.");
  return value;
}

/** Runs a request that cancelTrackedRequest and abortAllRequests can stop. */
export async function executeTrackedRequest(
  inFlight: Map<string, AbortController>,
  req: BaskrDesktopApiRequest,
  fetchImpl: FetchLike = fetch,
): Promise<BaskrDesktopApiResponse> {
  // Requests without an ID still have to stop when the window closes.
  const id = req?.requestId === undefined ? randomUUID() : requireRequestId(req.requestId);
  if (inFlight.has(id)) throw new Error("Request ID is already in use.");
  const controller = new AbortController();
  inFlight.set(id, controller);
  try {
    return await executeApiRequest(req, fetchImpl, DEFAULT_TIMEOUT_MS, controller.signal);
  } finally {
    // After a cancellation, the ID may already belong to a newer request.
    if (inFlight.get(id) === controller) inFlight.delete(id);
  }
}

/** Does nothing if the request has already finished. */
export function cancelTrackedRequest(inFlight: Map<string, AbortController>, requestId: string): void {
  const id = requireRequestId(requestId);
  const controller = inFlight.get(id);
  inFlight.delete(id);
  controller?.abort();
}

export function abortAllRequests(inFlight: Map<string, AbortController>): void {
  const controllers = [...inFlight.values()];
  inFlight.clear();
  for (const controller of controllers) controller.abort();
}
