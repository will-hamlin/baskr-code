import { externalUrl } from "../externalUrl";
import {
  useEffect,
  useRef,
  useState,
  type ReactNode,
  type CSSProperties,
} from "react";
import type { BackendLabel, ContextType, FlaggedPaper } from "../types";

export const labels: Record<BackendLabel, string> = {
  CONTRADICTS: "Proposed contradiction",
  ANSWERS: "Proposed answer to open question",
  EXTENDS: "Possible extension of research",
  BACKGROUND: "Background",
};
export const kinds: Record<ContextType, string> = {
  question: "Open question",
  assumption: "Assumption",
  finding: "Finding",
  method: "Method",
  note: "Background / note",
};
export const errorText = (error: unknown) =>
  error instanceof Error
    ? error.message
    : "Could not complete the request. Please try again.";
export function useResource<T>(loader: () => Promise<T>, revision = 0) {
  const [state, setState] = useState<{
    data?: T;
    loading: boolean;
    error?: string;
  }>({ loading: true });
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    setState({ loading: true });
    loader()
      .then((data) => {
        if (active) setState({ data, loading: false });
      })
      .catch((error) => {
        if (active) setState({ error: errorText(error), loading: false });
      });
    return () => {
      active = false;
    };
  }, [loader, revision, retry]);
  return { ...state, reload: () => setRetry((n) => n + 1) };
}
export function Status({
  loading,
  error,
  retry,
}: {
  loading?: boolean;
  error?: string;
  retry: () => void;
}) {
  if (loading)
    return (
      <p className="load-status" role="status">
        Loading your workspace…
      </p>
    );
  if (error)
    return (
      <div className="load-status" role="alert">
        <p>{error}</p>
        <button className="secondary-button" onClick={retry}>
          Try again
        </button>
      </div>
    );
  return null;
}
export function Score({ score }: { score: number | null | undefined }) {
  if (score == null || !Number.isFinite(score))
    return <span className="muted">—</span>;
  const value = Math.round(Math.max(0, Math.min(1, score)) * 100);
  const shade = Math.round(
    160 * (1 - Math.max(0, Math.min(1, (value - 35) / 65))),
  );
  return (
    <span
      className="relevance-score"
      style={
        { "--score-shade": `rgb(${shade},${shade},${shade})` } as CSSProperties
      }
      title="Stage-1 similarity, on a 0–100 scale"
      aria-label={`Relevance score ${value} out of 100`}
    >
      {value}
    </span>
  );
}
export function Badge({ label }: { label: BackendLabel }) {
  return (
    <span className="relation" data-relation={label}>
      {label} &middot; {labels[label] ?? label}
    </span>
  );
}
export function dateText(value: string | null | undefined) {
  if (!value || !Number.isFinite(Date.parse(value))) return "Date unavailable";
  return new Date(value).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
}
export function sourceUrl(paper: FlaggedPaper): string | null {
  for (const candidate of [
    paper.url,
    paper.doi ? `https://doi.org/${paper.doi}` : null,
    paper.pdf_url,
  ]) {
    const url = externalUrl(candidate);
    if (url) return url;
  }
  return null;
}
export function PaperLink({ paper }: { paper: FlaggedPaper }) {
  const url = sourceUrl(paper);
  return url ? (
    <a
      className="text-link paper-source"
      href={url}
      target="_blank"
      rel="noopener noreferrer"
    >
      View paper <span aria-hidden="true">↗</span>
    </a>
  ) : (
    <span className="muted">Source link unavailable</span>
  );
}
export function Metadata({ paper }: { paper: FlaggedPaper }) {
  return (
    <p className="metadata">
      {paper.authors.join(", ") || "Authors unavailable"}
      <br />
      {paper.source} · {dateText(paper.published_at)}
    </p>
  );
}
export function Matches({ paper }: { paper: FlaggedPaper }) {
  return (
    <>
      {paper.matched_context?.length ? (
        paper.matched_context.map((match) => (
          <div className="context-match" key={match.id}>
            <div className="match-meta">
              <span>{kinds[match.type]}</span>
              <Score score={match.score} />
            </div>
            <p><a href={`#/lab-context?item=${encodeURIComponent(match.id)}`}><q>{match.text}</q></a></p>
          </div>
        ))
      ) : (
        <div className="context-match">
          <div className="match-meta">
            <span>Top relevance</span>
            <Score score={paper.top_similarity} />
          </div>
          <p className="muted">
            Matched context was not recorded for this paper.
          </p>
        </div>
      )}
    </>
  );
}
export function SearchField({
  value,
  onChange,
  context = false,
}: {
  value: string;
  onChange: (value: string) => void;
  context?: boolean;
}) {
  return (
    <label className="search">
      <span className="sr-only">
        {context ? "Search lab context" : "Search papers"}
      </span>
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="10" cy="10" r="6.5" />
        <path d="m15 15 5 5" />
      </svg>
      <input
        type="search"
        placeholder={
          context ? "Search your context" : "Search titles, authors, or topics"
        }
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
    </label>
  );
}
export function Modal({
  children,
  onClose,
  busy = false,
}: {
  children: ReactNode;
  onClose: () => void;
  busy?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const startedOutside = useRef(false);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const dialog = ref.current!;
    dialog.showModal();
    return () => {
      dialog.close();
      previous?.focus();
    };
  }, []);
  const outside = (x: number, y: number) => {
    const r = ref.current!.getBoundingClientRect();
    return x < r.left || x > r.right || y < r.top || y > r.bottom;
  };
  return (
    <dialog
      ref={ref}
      aria-labelledby="dialog-title"
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) onClose();
      }}
      onPointerDown={(e) => {
        startedOutside.current = outside(e.clientX, e.clientY);
      }}
      onClick={(e) => {
        if (!busy && startedOutside.current && outside(e.clientX, e.clientY))
          onClose();
      }}
    >
      <div className="dialog-bar">
        <button disabled={busy} className="text-button" onClick={onClose}>
          Close ×
        </button>
      </div>
      {children}
    </dialog>
  );
}
