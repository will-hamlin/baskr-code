import { apiFetch } from "./clientConfig";
import { confirmDisclosure, type Disclosure } from "./disclosure";
import type {
  ContextItem,
  ContextType,
  DigestEntry,
  DigestSummary,
  FlaggedPaper,
  Label,
  Paper,
  Profile,
  ProfileItemKind,
  SearchHit,
  Settings,
} from "./types";
import { getSessionScope, isSessionScopeCurrent, signOutForSession, subscribeSessionChange, type SessionScope } from "./auth";

export type { SessionScope };

/** Captures the server and sign-in that a piece of work belongs to. */
export const captureRequestScope = getSessionScope;

/** Throws once the person has switched servers, signed out, or signed in again. */
export function assertRequestScope(scope: SessionScope): void {
  if (!isSessionScopeCurrent(scope))
    throw new DOMException("Server or session changed before the request completed.", "AbortError");
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  return scopedRequest<T>(captureRequestScope(), path, init);
}

/** Sends a request for the captured session only. Work that takes several
 * requests passes one scope to all of them, so that a change of server part way
 * through stops the work instead of continuing it on the new server. */
export async function scopedRequest<T>(
  scope: SessionScope,
  path: string,
  init?: RequestInit,
  options?: { abortOnSessionChange?: boolean },
): Promise<T> {
  assertRequestScope(scope);
  const headers = new Headers(init?.headers);
  if (scope.token) headers.set("Authorization", `Bearer ${scope.token}`);
  const route = path.split("?")[0];
  if ((init?.method === "POST" && ["/api/context/text", "/api/context/pdf", "/api/library/preview", "/api/library/import", "/api/profile/memory"].includes(route)) ||
      (init?.method === "PUT" && route.startsWith("/api/context/"))) {
    const info = await scopedRequest<Disclosure>(scope, "/api/workspace/disclosure");
    if (!info.acknowledged) {
      assertRequestScope(scope);
      if (!await confirmDisclosure(info)) throw new Error("Submission cancelled.");
      await scopedRequest(scope, "/api/workspace/disclosure", { method: "POST" });
    }
    assertRequestScope(scope);
  }
  const abortOnChange = options?.abortOnSessionChange ?? true;
  const controller = new AbortController();
  const callerSignal = init?.signal;
  const onCallerAbort = () => controller.abort(callerSignal?.reason);
  if (callerSignal?.aborted) controller.abort(callerSignal.reason);
  else callerSignal?.addEventListener("abort", onCallerAbort, { once: true });
  const unsubscribe = abortOnChange
    ? subscribeSessionChange(() => {
      if (!isSessionScopeCurrent(scope))
        controller.abort(new DOMException("Server or session changed before the request completed.", "AbortError"));
    })
    : () => {};
  let res: Response;
  try {
    res = await apiFetch(
      path,
      { ...init, headers, signal: controller.signal },
      scope.serverUrl,
      // Always revalidate before IPC dispatch; abortOnSessionChange controls only
      // cancellation of a request that has already been sent.
      () => assertRequestScope(scope),
    );
  } finally {
    unsubscribe();
    callerSignal?.removeEventListener("abort", onCallerAbort);
  }
  if (res.status === 401) signOutForSession(scope);
  if (!res.ok) {
    const body = await res.text();
    let message = body;
    try {
      const detail = JSON.parse(body).detail;
      if (typeof detail === "string") message = detail;
      else if (Array.isArray(detail))
        message = detail.map((item) => item.msg).join("; ");
    } catch {
      /* Preserve non-JSON error responses. */
    }
    throw new Error(message || `Request failed (${res.status})`);
  }
  return res.json() as Promise<T>;
}

// ---------------------------------------------------------------------------
// Raw backend wrappers
// ---------------------------------------------------------------------------

export function getFlaggedPapers(offset = 0, limit = 20, scope = captureRequestScope()) {
  return scopedRequest<{
    items: FlaggedPaper[];
    offset: number;
    limit: number;
    total: number;
  }>(scope, `/api/papers/flagged?offset=${offset}&limit=${limit}`);
}

export function savePaper(id: string) {
  return request<{ status: string; id: string }>(
    `/api/papers/${encodeURIComponent(id)}/save`,
    {
      method: "POST",
    },
  );
}

export function getArchive() {
  return request<{ items: FlaggedPaper[] }>("/api/papers/archive");
}

export function getContext() {
  return request<{ items: ContextItem[]; auto_questions?: ContextItem[] }>(
    "/api/context",
  );
}

export function addContextText(text: string, type: ContextType = "note", scope = captureRequestScope()) {
  return scopedRequest<ContextItem>(scope, "/api/context/text", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, type }),
  });
}

export function deleteContext(id: string) {
  return request<{ status: string; id: string }>(
    `/api/context/${encodeURIComponent(id)}`,
    {
      method: "DELETE",
    },
  );
}

export function extractContextFromPdf(file: File, scope = captureRequestScope()) {
  const form = new FormData();
  form.append("file", file);
  return scopedRequest<{ items: { type: ContextType; text: string }[] }>(
    scope,
    "/api/context/pdf",
    { method: "POST", body: form },
  );
}

export function getSettings() {
  return request<Settings>("/api/settings");
}

export function putSettings(settings: Settings) {
  return request<Settings>("/api/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(settings),
  });
}

export function triggerIngest() {
  return request<{
    scanned: number;
    flagged: number;
    discarded: number;
    errors: number;
  }>("/api/ingest/run", { method: "POST" });
}

// ---------------------------------------------------------------------------
// Digest adapters — the design pages render DigestEntry/DigestSummary, but the
// backend's unit of storage is the flagged paper. Until a real /api/digest
// exists, a "digest" is the set of flagged papers grouped by flagged_at date.
// ---------------------------------------------------------------------------

const PAGE_SIZE = 100; // backend caps limit at 100

export async function fetchAllFlagged(): Promise<FlaggedPaper[]> {
  const scope = captureRequestScope();
  const first = await getFlaggedPapers(0, PAGE_SIZE, scope);
  const items = [...first.items];
  let offset = PAGE_SIZE;
  while (offset < first.total) {
    const page = await getFlaggedPapers(offset, PAGE_SIZE, scope);
    items.push(...page.items);
    offset += PAGE_SIZE;
  }
  return items;
}

// BACKGROUND papers are discarded by the pipeline and shouldn't appear here;
// map defensively to the design's NOT_RELEVANT accent if one slips through.
function toLabel(label: FlaggedPaper["label"]): Label {
  return label === "BACKGROUND" ? "NOT_RELEVANT" : label;
}

function toPaper(p: FlaggedPaper): Paper {
  return {
    language: p.language ?? null,
    source: p.source,
    source_id: p.id,
    title: p.title,
    abstract: p.abstract ?? "",
    authors: p.authors,
    doi: p.doi,
    url: p.url ?? (p.doi ? `https://doi.org/${p.doi}` : p.pdf_url),
    journal: null,
    published: p.published_at,
    categories: [],
    uid: p.id,
  };
}

function toDigestEntry(p: FlaggedPaper, dateSource: string): DigestEntry {
  return {
    date: dateSource.slice(0, 10),
    paper: toPaper(p),
    classification: {
      label: toLabel(p.label),
      reason: p.reason,
      keyword: p.keyword,
      matched_item_id: null,
      confidence: p.top_similarity ?? 0,
      breakthrough_potential: p.breakthrough_potential ?? null,
    },
  };
}

// Full flagged queue, newest-flagged-first — the "Papers" table embedded
// below the dashboard's card grid.
export async function getAllFlaggedEntries(): Promise<DigestEntry[]> {
  const flagged = await fetchAllFlagged();
  return flagged
    .map((p) => toDigestEntry(p, p.flagged_at))
    .sort((a, b) => (a.date < b.date ? 1 : -1));
}

// Every saved (archived) paper, newest-saved-first. Falls back to flagged_at
// for archive rows saved before saved_at was tracked.
export async function getAllSavedEntries(): Promise<DigestEntry[]> {
  const { items } = await getArchive();
  return items
    .map((p) => toDigestEntry(p, p.saved_at ?? p.flagged_at))
    .sort((a, b) => (a.date < b.date ? 1 : -1));
}

export async function getDigestHistory(): Promise<DigestSummary[]> {
  const flagged = await fetchAllFlagged();
  const byDate = new Map<string, DigestEntry[]>();
  for (const p of flagged) {
    const entry = toDigestEntry(p, p.flagged_at);
    const bucket = byDate.get(entry.date) ?? [];
    bucket.push(entry);
    byDate.set(entry.date, bucket);
  }
  return [...byDate.entries()]
    .sort(([a], [b]) => (a < b ? 1 : -1))
    .map(([date, entries]) => {
      const counts = new Map<Label, number>();
      for (const e of entries) {
        counts.set(
          e.classification.label,
          (counts.get(e.classification.label) ?? 0) + 1,
        );
      }
      const top = [...counts.entries()].sort((a, b) => b[1] - a[1])[0];
      return { date, count: entries.length, top_label: top[0] };
    });
}

export async function getDigest(date: string): Promise<DigestEntry[]> {
  const flagged = await fetchAllFlagged();
  return flagged
    .map((p) => toDigestEntry(p, p.flagged_at))
    .filter((e) => e.date === date);
}

// No backend routes yet for the lab profile (SPEC §8) — callers surface their
// error states until these land server-side.
export function getProfile(): Promise<Profile> {
  return request<Profile>("/api/profile");
}

export function addMemory(
  kind: ProfileItemKind,
  text: string,
): Promise<Profile> {
  return request<Profile>("/api/profile/memory", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ kind, text }),
  });
}

interface RawSearchHit {
  paper: FlaggedPaper;
  classification: {
    label: FlaggedPaper["label"];
    reason: string;
    keyword: string | null;
    matched_item_id: string | null;
    confidence: number;
  };
}

export async function search(question: string): Promise<SearchHit[]> {
  const raw = await request<RawSearchHit[]>("/api/search", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question }),
  });
  return raw.map((hit) => ({
    paper: toPaper(hit.paper),
    classification: {
      label: toLabel(hit.classification.label),
      reason: hit.classification.reason,
      keyword: hit.classification.keyword,
      matched_item_id: hit.classification.matched_item_id,
      confidence: hit.classification.confidence,
    },
  }));
}

export type Relevance = "relevant" | "irrelevant" | "uncertain";
export function getRelevanceFeedback(id: string) {
  return request<{ feedback: { relevance: Relevance; reason: string } | null }>(`/api/papers/${encodeURIComponent(id)}/feedback`);
}
export function putRelevanceFeedback(id: string, relevance: Relevance, reason: string) {
  return request<{ status: string }>(`/api/papers/${encodeURIComponent(id)}/feedback`, {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ relevance, reason: reason || undefined }),
  });

}

export function dismissPaper(id: string) {
  return request<{ status: string }>(`/api/papers/${encodeURIComponent(id)}/dismiss`, { method: "POST" });
}
export function restorePaper(id: string) {
  return request<{ status: string }>(`/api/papers/${encodeURIComponent(id)}/restore`, { method: "POST" });
}
