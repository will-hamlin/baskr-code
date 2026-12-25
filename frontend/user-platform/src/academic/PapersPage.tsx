import FeedbackForm from "../components/welcome/FeedbackForm";
import { MonitoringEmpty } from "./Monitoring";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  dismissPaper, restorePaper,
  fetchAllFlagged,
  getArchive,
  getContext,
  request,
  savePaper,
} from "../api";
import type { FlaggedPaper } from "../types";
import { useOnboarding } from "../onboarding/OnboardingContext";
import { DEMO_PAPER, DEMO_PAPER_ID } from "../onboarding/tour";
import {
  Badge,
  errorText,
  labels,
  Matches,
  Metadata,
  Modal,
  PaperLink,
  Score,
  SearchField,
  Status,
  useResource,
} from "./shared";

const loadQuality = () => request<{ flagged: number; useful: number; irrelevant: number }>("/api/feedback/quality");
const loadPapers = async () => {
  const [flagged, archive] = await Promise.all([
    fetchAllFlagged(),
    getArchive(),
  ]);
  return { flagged, saved: archive.items };
};
export function PaperDetail({
  paper,
  close, onFeedback,
}: {
  paper: FlaggedPaper;
  close: () => void;
  onFeedback?: () => void;
}) {
  const path = `/api/papers/${encodeURIComponent(paper.id)}/note`;
  const loader = useCallback(() => request<{ note: string }>(path), [path]);
  const resource = useResource(loader);
  const [draft, setDraft] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  return (
    <Modal onClose={close} busy={busy}>
      <article className="paper-detail">
        <Badge label={paper.label} />
        <h1 id="dialog-title">{paper.title}</h1>
        <Metadata paper={paper} />
        <div className="paper-actions">
          <PaperLink paper={paper} />
        </div>
        <section className="assessment">
          <h2>Why it matters to your lab</h2>
          <p>{paper.reason}</p>
        </section>
        <section>
          <h2>Abstract</h2>
          <p>{paper.abstract || "Abstract unavailable."}</p>
        </section>
        <section>
          <h2>Matched research context</h2>
          <Matches paper={paper} />
        </section>
        <FeedbackForm paperId={paper.id} onSaved={onFeedback} />
        <form
          className="note-form"
          onSubmit={async (e) => {
            e.preventDefault();
            setBusy(true);
            setError("");
            setMessage("");
            try {
              await request(path, {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  note: draft ?? resource.data?.note ?? "",
                }),
              });
              setMessage("Note saved.");
            } catch (err) {
              setError(errorText(err));
            } finally {
              setBusy(false);
            }
          }}
        >
          <label htmlFor="reading-note">Reading note</label>
          <Status {...resource} retry={resource.reload} />
          {resource.data && (
            <>
              <textarea
                id="reading-note"
                rows={3}
                maxLength={10000}
                value={draft ?? resource.data.note}
                disabled={busy}
                onChange={(e) => {
                  setDraft(e.target.value);
                  setMessage("");
                }}
              />
              <button className="secondary-button" disabled={busy}>
                {busy ? "Saving…" : "Save note"}
              </button>
            </>
          )}
          {error && <p role="alert">{error}</p>}
          <p role="status">{message}</p>
        </form>
      </article>
    </Modal>
  );
}
export default function PapersPage({
  saved = false,
  semanticQuery,
  onChange,
  onSummary,
}: {
  saved?: boolean;
  semanticQuery?: string;
  onChange: () => void;
  onSummary: (text: string | null) => void;
}) {
  const loader = useCallback(async () => {
    if (saved)
      return {
        flagged: [] as FlaggedPaper[],
        saved: (await getArchive()).items,
      };
    if (semanticQuery === undefined) return loadPapers();
    // Opening search without a query asks the server nothing.
    if (!semanticQuery.trim())
      return { flagged: [] as FlaggedPaper[], saved: (await getArchive()).items };
    const [hits, archive] = await Promise.all([
      request<{ paper: FlaggedPaper }[]>("/api/search", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: semanticQuery }),
      }),
      getArchive(),
    ]);
    return { flagged: hits.map((hit) => hit.paper), saved: archive.items };
  }, [semanticQuery, saved]);
  const resource = useResource(loader);
  const onboarding = useOnboarding();
  const showDemo = saved
    ? onboarding.demoStage === "saved"
    : onboarding.demoStage === "flagged";
  const contextLoader = useCallback(
    () => (saved ? Promise.resolve(null) : getContext()),
    [saved],
  );
  const context = useResource(contextLoader);
  const hasNoContext =
    context.data !== null &&
    context.data !== undefined &&
    context.data.items.length === 0 &&
    (context.data.auto_questions?.length ?? 0) === 0;
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("ALL");
  const [sort, setSort] = useState("recent");
  const [condensed, setCondensed] = useState(false);
  const [overrides, setOverrides] = useState<Record<string, boolean>>({});
  const [pending, setPending] = useState<Set<string>>(new Set());
  const [error, setError] = useState("");
  const [detail, setDetail] = useState<FlaggedPaper>();
  const quality = useResource(loadQuality);
  const [hidden, setHidden] = useState<string[]>([]);
  const [undo, setUndo] = useState<FlaggedPaper>();
  const [working, setWorking] = useState(false);
  useEffect(() => {
    if (!undo || working) return;
    const timer = window.setTimeout(() => setUndo(undefined), 10000);
    return () => window.clearTimeout(timer);
  }, [undo, working]);
  async function changeDismissal(paper: FlaggedPaper, restoring = false) {
    setWorking(true);
    setError("");
    try {
      await (restoring ? restorePaper : dismissPaper)(paper.id);
      setHidden(ids => restoring ? ids.filter(id => id !== paper.id) : [...ids, paper.id]);
      setUndo(restoring ? undefined : paper);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setWorking(false);
    }
  }
  const initialSaved = useMemo(
    () => new Set(resource.data?.saved.map((p) => p.id)),
    [resource.data],
  );
  const isSaved = (id: string) => overrides[id] ?? initialSaved.has(id);
  const all = useMemo(
    () => [
      ...new Map(
        [
          ...(resource.data?.flagged ?? []),
          ...(resource.data?.saved ?? []),
        ].map((p) => [p.id, p]),
      ).values(),
    ],
    [resource.data],
  );
  const base = saved
    ? all.filter((p) => isSaved(p.id))
    : (resource.data?.flagged ?? []).filter(p => !hidden.includes(p.id));
  const searched = base.filter((p) =>
    `${p.title} ${p.authors.join(" ")} ${p.keyword ?? ""} ${p.reason}`
      .toLocaleLowerCase()
      .includes(query.trim().toLocaleLowerCase()),
  );
  const rows = searched
    .filter((p) => filter === "ALL" || p.label === filter)
    .sort((a, b) =>
      sort === "title"
        ? a.title.localeCompare(b.title)
        : sort === "relevance"
          ? (b.top_similarity ?? -1) - (a.top_similarity ?? -1)
          : (Date.parse(b.published_at ?? "") || 0) -
            (Date.parse(a.published_at ?? "") || 0),
    );
  // While the demo card is on screen, it's the only thing shown — mixing it
  // into hundreds of real papers would bury the example the tour is trying
  // to walk through.
  const effectiveRows = showDemo ? [DEMO_PAPER] : rows;
  useEffect(() => {
    const ordering =
      sort === "title"
        ? "Title A–Z"
        : sort === "relevance"
          ? "Most relevant first"
          : "Newest first";
    onSummary(
      resource.data
        ? `${rows.length} ${rows.length === 1 ? "paper" : "papers"} · ${ordering}`
        : resource.error
          ? "Papers unavailable"
          : null,
    );
  }, [rows.length, sort, resource.data, resource.error, onSummary]);
  async function toggle(paper: FlaggedPaper) {
    if (pending.has(paper.id)) return;
    const next = !isSaved(paper.id);
    setPending((prev) => new Set(prev).add(paper.id));
    setError("");
    try {
      if (next) await savePaper(paper.id);
      else
        await request(`/api/papers/${encodeURIComponent(paper.id)}/save`, {
          method: "DELETE",
        });
      setOverrides((prev) => ({ ...prev, [paper.id]: next }));
      onChange();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setPending((prev) => {
        const copy = new Set(prev);
        copy.delete(paper.id);
        return copy;
      });
    }
  }
  const title = (p: FlaggedPaper) =>
    p.id === DEMO_PAPER_ID ? (
      <span className="paper-title">{p.title}</span>
    ) : (
      <button className="paper-title" onClick={() => setDetail(p)}>
        {p.title}
      </button>
    );
  const action = (p: FlaggedPaper) =>
    p.id === DEMO_PAPER_ID ? (
      <span className="text-button tour-demo-tag" aria-hidden="true">
        {saved ? "Saved (example)" : "Flagged (example)"}
      </span>
    ) : (
      <button
        className="text-button"
        disabled={pending.has(p.id)}
        aria-label={`${isSaved(p.id) ? "Remove" : "Save"} ${p.title}${isSaved(p.id) ? " from saved papers" : ""}`}
        aria-pressed={isSaved(p.id)}
        onClick={() => toggle(p)}
      >
        {pending.has(p.id)
          ? "Saving…"
          : isSaved(p.id)
            ? saved
              ? "Remove"
              : "Saved"
            : "Save paper"}
      </button>
    );
  return (
    <main
      id="main"
      tabIndex={-1}
      className={saved ? "index-page saved-page" : "journal review-page"}
    >
      <div className="page-heading">
        <h1 data-tour={saved ? "saved-heading" : "papers-heading"}>
          {saved ? (
            <>
              Saved papers{" "}
              <span className="saved-count">({effectiveRows.length})</span>
            </>
          ) : semanticQuery === undefined ? (
            "Flagged publications"
          ) : (
            "Search results"
          )}
        </h1>
        <SearchField value={query} onChange={setQuery} />
        <div className="page-controls">
          <label className="select-label" data-tour="papers-filter">
            <span className="sr-only">Flag</span>
            <select
              id="filter"
              aria-label="Flag"
              value={filter}
              data-relation={filter === "ALL" ? undefined : filter}
              onChange={(e) => setFilter(e.target.value)}
            >
              <option value="ALL">All flags ({searched.length})</option>
              {Object.entries(labels).map(([key, label]) => (
                <option value={key} key={key}>
                  {label} ({searched.filter((p) => p.label === key).length})
                </option>
              ))}
            </select>
          </label>
          {saved && (
            <>
              <label className="select-label" data-tour="saved-sort">
                <span className="sr-only">Sort</span>
                <select
                  id="sort"
                  aria-label="Sort"
                  value={sort}
                  onChange={(e) => setSort(e.target.value)}
                >
                  <option value="recent">Newest published</option>
                  <option value="title">Title A–Z</option>
                  <option value="relevance">Highest relevance</option>
                </select>
              </label>
              <label className="select-label" data-tour="saved-view">
                <span className="sr-only">Saved paper view</span>
                <select
                  id="view"
                  aria-label="Saved paper view"
                  value={condensed ? "condensed" : "detailed"}
                  onChange={(e) => setCondensed(e.target.value === "condensed")}
                >
                  <option value="detailed">Detailed</option>
                  <option value="condensed">Condensed</option>
                </select>
              </label>
            </>
          )}
        </div>
      </div>
      <Status
        {...resource}
        retry={() => {
          setOverrides({});
          resource.reload();
        }}
      />
      {!saved && semanticQuery === undefined && <section aria-label="Workspace feedback">
        <Status {...quality} retry={quality.reload} />
        {quality.data && <p>Of {quality.data.flagged} flagged papers, you marked {quality.data.useful} useful and {quality.data.irrelevant} not relevant.</p>}
      </section>}
      {working && <p role="status">Updating feed...</p>}
      {undo && <p role="status">Dismissed {undo.title}. <button className="text-button" disabled={working} onClick={() => changeDismissal(undo, true)}>Undo</button></p>}
      {error && (
        <div className="load-status" role="alert">
          {error}
        </div>
      )}
      {!saved && (
        <div className="review-columns">
          <div>Publication</div>
          <div className="context-column-heading">
            Matched context &amp; relevance score
          </div>
        </div>
      )}
      {resource.data &&
        (effectiveRows.length === 0 ? (
          <div className="empty">
            <h2>
              {query || filter !== "ALL"
                ? "No matching papers"
                : saved
                  ? "No saved papers yet"
                  : "No flagged publications yet"}
            </h2>
            <p>
              {saved ? (
                "Save a publication to revisit it here."
              ) : hasNoContext ? (
                <a href="#/lab-context">Add context to start flagging papers</a>
              ) : (
                query || filter !== "ALL" || semanticQuery ? "Try changing your search or filter." : <MonitoringEmpty />
              )}
            </p>
            {(query || filter !== "ALL") && (
              <button
                className="text-button"
                onClick={() => {
                  setQuery("");
                  setFilter("ALL");
                }}
              >
                Clear filters
              </button>
            )}
          </div>
        ) : saved && condensed ? (
          <div
            className="condensed-scroll"
            role="region"
            aria-label="Condensed saved papers"
            tabIndex={0}
          >
            <table className="condensed-table">
              <caption className="sr-only">Saved papers</caption>
              <colgroup>
                <col style={{ width: "35%" }} />
                <col style={{ width: "22%" }} />
                <col style={{ width: "30%" }} />
                <col style={{ width: "13%" }} />
              </colgroup>
              <thead>
                <tr>
                  <th>Title</th>
                  <th>Flag</th>
                  <th>Most relevant context</th>
                  <th>Relevance score</th>
                </tr>
              </thead>
              <tbody>
                {effectiveRows.map((p) => (
                  <tr key={p.id}>
                    <td>{title(p)}</td>
                    <td>
                      <Badge label={p.label} />
                    </td>
                    <td>
                      {[...(p.matched_context ?? [])].sort(
                        (a, b) => b.score - a.score,
                      )[0]?.text ?? "Not recorded"}
                    </td>
                    <td>
                      <Score score={p.top_similarity} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : saved ? (
          <section className="saved-list" aria-label="Saved research papers">
            {effectiveRows.map((p) => (
              <article
                className="saved-paper"
                key={p.id}
                data-tour={p.id === DEMO_PAPER_ID ? "demo-paper-saved" : undefined}
              >
                <div className="saved-paper-info">
                  <h2>{title(p)}</h2>
                  <Metadata paper={p} />
                  <div className="paper-actions">
                    <PaperLink paper={p} />
                    {action(p)}
                  </div>
                </div>
                <div className="saved-reason">
                  <Badge label={p.label} />
                  {p.id === DEMO_PAPER_ID && (
                    <span className="tour-example-tag">Example</span>
                  )}
                  <p>{p.reason}</p>
                  <div className="saved-context">
                    <Matches paper={p} />
                  </div>
                </div>
              </article>
            ))}
          </section>
        ) : (
          <>
            <section className="review-list" aria-label="New research papers">
              {effectiveRows.map((p) => (
                <article
                  className="journal-paper"
                  key={p.id}
                  data-tour={p.id === DEMO_PAPER_ID ? "demo-paper" : undefined}
                >
                  <div className="paper-body">
                    <div className="paper-top">
                      <Badge label={p.label} />
                      {p.id === DEMO_PAPER_ID && (
                        <span className="tour-example-tag">Example</span>
                      )}
                    </div>
                    <h2>{title(p)}</h2>
                    <Metadata paper={p} />
                    <p className="reason">{p.reason}</p>
                    <div className="paper-actions">
                      <PaperLink paper={p} />
                      {action(p)}
                      {p.id !== DEMO_PAPER_ID && <button className="text-button" disabled={working || pending.has(p.id)} onClick={() => changeDismissal(p)}>Dismiss</button>}
                    </div>
                  </div>
                  <aside
                    className="context-matches"
                    aria-label={`Matched context for ${p.title}`}
                  >
                    <h3>Matched context &amp; relevance score</h3>
                    <Matches paper={p} />
                  </aside>
                </article>
              ))}
            </section>
          </>
        ))}
      {detail && (
        <PaperDetail
          key={detail.id}
          paper={detail}
          onFeedback={quality.reload}
          close={() => setDetail(undefined)}
        />
      )}
    </main>
  );
}
