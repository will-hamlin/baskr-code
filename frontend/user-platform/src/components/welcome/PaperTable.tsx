// Shared database-style paper table — filter chips, search, and a
// sortable date column. Used both by the dashboard (flagged queue) and the
// Saved Papers page (archive), just fed different entries/date labels.
import { useMemo, useState } from "react";
import type { DigestEntry, Label } from "../../types";
import { LABEL_STYLES } from "../../labelStyles";
import PaperExpandModal from "./PaperExpandModal";
import { languageName } from "../../languages";

// Filter order — "all" first, then every flaggable label. NOT_RELEVANT is kept
// out of the quick filters but still searchable / shown under "All".
const FILTERS: { key: Label | "all"; label: string }[] = [
  { key: "all", label: "All" },
  { key: "CONTRADICTS", label: "Contradicts" },
  { key: "EXTENDS", label: "Extends" },
  { key: "ANSWERS", label: "Answers" },
  { key: "SCOOP", label: "Scoop" },
];

function authorLabel(entry: DigestEntry): string {
  const { authors, journal, source } = entry.paper;
  if (authors.length === 0) return journal ?? source;
  return authors.length > 1 ? `${authors[0]} et al.` : authors[0];
}

// Tint the breakthrough-potential badge by band: high scores stand out, low
// scores stay quiet. Semantic-ish (amber = watch, green = high signal), kept
// distinct from the label accent colors.
function discoveryBadgeClass(score: number): string {
  if (score >= 70) return "bg-emerald-500/15 text-emerald-300";
  if (score >= 40) return "bg-amber-500/15 text-amber-300";
  return "bg-white/[0.06] text-faint-text";
}

interface PaperTableProps {
  entries: DigestEntry[];
  loading: boolean;
  dateColumnLabel?: string;
  emptyMessage?: string;
  searchPlaceholder?: string;
}

export default function PaperTable({
  entries,
  loading,
  dateColumnLabel = "Date",
  emptyMessage = "No papers match this view.",
  searchPlaceholder = "Search titles, authors…",
}: PaperTableProps) {
  const [filter, setFilter] = useState<Label | "all">("all");
  const [query, setQuery] = useState("");
  const [language, setLanguage] = useState("all");
  const languages = useMemo(() => [...new Set(entries.map(e => e.paper.language || "unknown"))].sort(), [entries]);
  const [sortDir, setSortDir] = useState<"asc" | "desc">("desc");
  // "date" = newest flagged first (default); "discovery" = highest
  // breakthrough_potential first, so the papers most likely to enable this lab's
  // next step float to the top.
  const [sortMode, setSortMode] = useState<"date" | "discovery">("date");
  const [selected, setSelected] = useState<{
    entry: DigestEntry;
    rect: DOMRect;
  } | null>(null);

  const counts = useMemo(() => {
    const c: Record<string, number> = { all: entries.length };
    for (const e of entries) {
      c[e.classification.label] = (c[e.classification.label] ?? 0) + 1;
    }
    return c;
  }, [entries]);

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    const filtered = entries.filter((e) => {
      if (language !== "all" && (e.paper.language || "unknown") !== language) return false;
      if (filter !== "all" && e.classification.label !== filter) return false;
      if (!q) return true;
      const hay = `${e.paper.title} ${e.paper.authors.join(" ")} ${
        e.paper.journal ?? ""
      }`.toLowerCase();
      return hay.includes(q);
    });
    const score = (e: DigestEntry) =>
      e.classification.breakthrough_potential ?? -1;
    const sorted = [...filtered].sort((a, b) => {
      if (sortMode === "discovery") {
        // Highest breakthrough_potential first; unscored (-1) sink to the
        // bottom; ties fall back to newest-first.
        if (score(a) !== score(b)) return score(b) - score(a);
        return a.date < b.date ? 1 : -1;
      }
      if (a.date !== b.date) {
        return sortDir === "desc"
          ? a.date < b.date
            ? 1
            : -1
          : a.date < b.date
            ? -1
            : 1;
      }
      return b.classification.confidence - a.classification.confidence;
    });
    return sorted;
  }, [entries, filter, language, query, sortDir, sortMode]);

  return (
    <div className="w-full">
      {/* Controls — label filters + search */}
      <div className="mb-5 flex flex-wrap items-center gap-3">
        <label className="text-sm text-muted-text">
          Language{" "}
          <select aria-label="Filter by language" value={language} onChange={e => setLanguage(e.target.value)} className="border border-field-border bg-surface p-2 text-primary-text">
            <option value="all">All languages</option>
            {languages.map(code => <option key={code} value={code}>{languageName(code === "unknown" ? null : code)}</option>)}
          </select>
        </label>
        <div className="flex flex-wrap gap-2">
          {FILTERS.map((f) => {
            const active = filter === f.key;
            const accent = f.key === "all" ? "" : LABEL_STYLES[f.key].labelClass;
            return (
              <button
                key={f.key}
                type="button"
                onClick={() => setFilter(f.key)}
                className={`flex items-center gap-2 rounded-full border px-[14px] py-[6px] font-sans text-[13px] transition-colors duration-150 ${
                  active
                    ? "border-field-border bg-surface-hover text-primary-text"
                    : "border-divider bg-transparent text-muted-text hover:border-field-border hover:text-secondary-text"
                }`}
              >
                {f.key !== "all" && (
                  <span
                    className={`h-2 w-2 rounded-full ${LABEL_STYLES[f.key].dotClass}`}
                  />
                )}
                <span className={active ? accent : ""}>{f.label}</span>
                <span className="text-faint-text">{counts[f.key] ?? 0}</span>
              </button>
            );
          })}
        </div>

        {/* Sort mode: newest-first vs highest breakthrough potential. */}
        <div className="ml-auto flex items-center overflow-hidden rounded-[10px] border border-field-border bg-surface font-sans text-[12.5px]">
          {(
            [
              ["date", "Recent"],
              ["discovery", "Discovery"],
            ] as const
          ).map(([mode, label]) => (
            <button
              key={mode}
              type="button"
              onClick={() => setSortMode(mode)}
              aria-pressed={sortMode === mode}
              title={
                mode === "discovery"
                  ? "Sort by breakthrough potential — papers most likely to enable your next step first"
                  : "Sort by most recently flagged"
              }
              className={`px-3 py-2 transition-colors duration-150 ${
                sortMode === mode
                  ? "bg-surface-hover text-primary-text"
                  : "text-muted-text hover:text-secondary-text"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-2 rounded-[10px] border border-field-border bg-surface px-3 py-2">
          <svg
            width="14"
            height="14"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
            className="flex-shrink-0 text-faint-text"
            aria-hidden="true"
          >
            <circle cx="11" cy="11" r="7" />
            <line x1="21" y1="21" x2="16.65" y2="16.65" />
          </svg>
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={searchPlaceholder}
            className="w-[200px] bg-transparent font-sans text-[13.5px] text-primary-text outline-none placeholder:text-[#6b6f76]"
          />
        </div>
      </div>

      {/* Table */}
      <div className="overflow-hidden rounded-[12px] border border-divider">
        {/* Header row */}
        <div className="grid grid-cols-[minmax(0,1fr)_140px_190px_70px_84px_90px] gap-4 border-b border-divider bg-surface px-5 py-[11px] font-sans text-[11px] font-semibold uppercase tracking-[0.07em] text-faint-text">
          <div>Paper</div>
          <div>Authors</div>
          <div>Classification</div>
          <div className="text-right" title="Stage-1 topical similarity to your context">
            Match
          </div>
          <div
            className="text-right"
            title="Breakthrough potential — likelihood this enables your next step"
          >
            Discovery
          </div>
          <button
            type="button"
            onClick={() =>
              setSortDir((d) => (d === "desc" ? "asc" : "desc"))
            }
            className="flex items-center justify-end gap-1 text-right uppercase tracking-[0.07em] text-faint-text transition-colors hover:text-secondary-text"
            aria-label={`Sort by ${dateColumnLabel}, currently ${sortDir === "desc" ? "newest first" : "oldest first"}`}
          >
            {dateColumnLabel}
            <span aria-hidden="true">{sortDir === "desc" ? "↓" : "↑"}</span>
          </button>
        </div>

        {loading ? (
          <div className="px-5 py-10 text-center font-sans text-[14px] text-muted-text">
            Loading papers…
          </div>
        ) : visible.length === 0 ? (
          <div className="px-5 py-10 text-center font-sans text-[14px] text-muted-text">
            {emptyMessage}
          </div>
        ) : (
          visible.map((entry, i) => {
            const style = LABEL_STYLES[entry.classification.label];
            return (
              <button
                type="button"
                key={`${entry.paper.uid ?? entry.paper.source_id}-${i}`}
                onClick={(e) =>
                  setSelected({
                    entry,
                    rect: e.currentTarget.getBoundingClientRect(),
                  })
                }
                className="grid w-full grid-cols-[minmax(0,1fr)_140px_190px_70px_84px_90px] items-center gap-4 border-b border-divider px-5 py-[14px] text-left transition-colors duration-150 last:border-b-0 hover:bg-surface-hover"
              >
                <div className="flex min-w-0 items-center gap-3">
                  <span
                    className={`h-2 w-2 flex-shrink-0 rounded-full ${style.dotClass}`}
                  />
                  <span className="truncate font-sans text-[14px] font-medium text-primary-text">
                    {entry.paper.title}
                  </span>
                  {entry.paper.language && <span className="text-xs text-muted-text" title={languageName(entry.paper.language)}>{entry.paper.language.toUpperCase()}</span>}
                </div>
                <div className="truncate font-sans text-[13px] text-muted-text">
                  {authorLabel(entry)}
                </div>
                <div className="min-w-0" title={entry.classification.reason || undefined}>
                  <div
                    className={`truncate font-sans text-[12.5px] font-medium ${style.labelClass}`}
                  >
                    {style.category}
                  </div>
                  {entry.classification.keyword && (
                    <span className="mt-1 inline-block max-w-full truncate rounded-[4px] bg-white/[0.06] px-[6px] py-[2px] font-sans text-[11px] text-secondary-text">
                      {entry.classification.keyword}
                    </span>
                  )}
                </div>
                <div className="text-right font-sans text-[13px] tabular-nums text-secondary-text">
                  {entry.classification.confidence > 0
                    ? `${Math.round(entry.classification.confidence * 100)}%`
                    : "—"}
                </div>
                <div className="flex justify-end">
                  {entry.classification.breakthrough_potential != null ? (
                    <span
                      className={`inline-block rounded-[5px] px-[7px] py-[2px] font-sans text-[12px] font-semibold tabular-nums ${discoveryBadgeClass(
                        entry.classification.breakthrough_potential,
                      )}`}
                      title="Breakthrough potential (0–100)"
                    >
                      {entry.classification.breakthrough_potential}
                    </span>
                  ) : (
                    <span className="font-sans text-[13px] tabular-nums text-faint-text">
                      —
                    </span>
                  )}
                </div>
                <div className="text-right font-sans text-[12.5px] tabular-nums text-faint-text">
                  {entry.date}
                </div>
              </button>
            );
          })
        )}
      </div>

      {selected && (
        <PaperExpandModal
          entry={selected.entry}
          originRect={selected.rect}
          onClose={() => setSelected(null)}
        />
      )}
    </div>
  );
}
