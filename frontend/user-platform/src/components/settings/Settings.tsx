import { FormEvent, KeyboardEvent, useEffect, useState } from "react";
import { getSettings, putSettings, triggerIngest } from "../../api";
import type { BackendLabel as Label, Settings, Source } from "../../types";

const ALL_SOURCES: Source[] = [
  "pubmed",
  "arxiv",
  "biorxiv",
  "medrxiv",
  "openalex",
  "chemrxiv",
];

const ALL_LABELS: Label[] = [
  "ANSWERS",
  "EXTENDS",
  "CONTRADICTS",
  "BACKGROUND",
];

const INTERVALS = [
  { label: "15 min", value: 900 },
  { label: "1 hr", value: 3600 },
  { label: "6 hr", value: 21600 },
  { label: "24 hr", value: 86400 },
];

const LABEL_DESCRIPTIONS: Record<Label, string> = {
  ANSWERS: "Directly addresses a research question",
  EXTENDS: "Builds on or supports your work",
  CONTRADICTS: "Challenges or refutes your findings",
  BACKGROUND: "Provides relevant context",
};

type IngestStatus =
  | { state: "idle" }
  | { state: "running" }
  | { state: "done"; result: { scanned: number; flagged: number; discarded: number; errors: number } }
  | { state: "error"; message: string };

export default function SettingsView() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [arxivInput, setArxivInput] = useState("");
  const [ingestStatus, setIngestStatus] = useState<IngestStatus>({ state: "idle" });

  useEffect(() => {
    getSettings()
      .then(setSettings)
      .catch((err) =>
        setError(err instanceof Error ? err.message : "Failed to load settings"),
      );
  }, []);

  function toggleSource(source: Source) {
    if (!settings) return;
    const enabled = settings.sources_enabled.includes(source);
    setSettings({
      ...settings,
      sources_enabled: enabled
        ? settings.sources_enabled.filter((s) => s !== source)
        : [...settings.sources_enabled, source],
    });
  }

  function toggleLabel(label: Label) {
    if (!settings) return;
    const enabled = settings.label_filter.includes(label);
    setSettings({
      ...settings,
      label_filter: enabled
        ? settings.label_filter.filter((l) => l !== label)
        : [...settings.label_filter, label],
    });
  }

  function arxivCategories(): string[] {
    return settings?.source_options?.arxiv ?? [];
  }

  function addArxivCategory() {
    if (!settings) return;
    const cat = arxivInput.trim();
    if (!cat || arxivCategories().includes(cat)) {
      setArxivInput("");
      return;
    }
    setSettings({
      ...settings,
      source_options: {
        ...settings.source_options,
        arxiv: [...arxivCategories(), cat],
      },
    });
    setArxivInput("");
  }

  function removeArxivCategory(cat: string) {
    if (!settings) return;
    setSettings({
      ...settings,
      source_options: {
        ...settings.source_options,
        arxiv: arxivCategories().filter((c) => c !== cat),
      },
    });
  }

  function handleArxivKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === "Enter") {
      e.preventDefault();
      addArxivCategory();
    }
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (!settings) return;
    try {
      const saved = await putSettings(settings);
      setSettings(saved);
      setMessage("Settings saved");
      setError(null);
      setTimeout(() => setMessage(null), 3000);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save settings");
    }
  }

  async function handleRunNow() {
    setIngestStatus({ state: "running" });
    try {
      const result = await triggerIngest();
      setIngestStatus({ state: "done", result });
    } catch (err) {
      setIngestStatus({
        state: "error",
        message: err instanceof Error ? err.message : "Ingestion failed",
      });
    }
  }

  if (!settings && !error) {
    return <p className="text-sm text-slate-500">Loading settings…</p>;
  }

  if (!settings) {
    return (
      <p className="rounded border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
        {error}
      </p>
    );
  }

  const arxivEnabled = settings.sources_enabled.includes("arxiv");
  const cats = arxivCategories();

  return (
    <form onSubmit={(e) => void handleSubmit(e)} className="mx-auto max-w-2xl space-y-10">

      {/* ── Sources ── */}
      <section>
        <h2 className="mb-1 text-lg font-semibold text-white">Sources</h2>
        <p className="mb-3 text-sm text-slate-400">
          Which paper databases the ingestion loop polls each tick.
        </p>
        <div className="grid gap-2 sm:grid-cols-2">
          {(settings.supported_sources ?? ALL_SOURCES).map((source) => (
            <label
              key={source}
              className="flex cursor-pointer items-center gap-2 rounded-md border border-slate-800 bg-slate-900 px-3 py-2 text-sm capitalize text-white hover:border-slate-600"
            >
              <input
                type="checkbox"
                checked={settings.sources_enabled.includes(source)}
                onChange={() => toggleSource(source)}
                className="accent-sky-500"
              />
              {source}
            </label>
          ))}
        </div>
      </section>

      {/* ── arXiv categories (only shown when arxiv is enabled) ── */}
      {arxivEnabled && (
        <section>
          <h2 className="mb-1 text-lg font-semibold text-white">arXiv categories</h2>
          <p className="mb-3 text-sm text-slate-400">
            Category codes to include in the arXiv search query (OR-joined). Leave
            empty to use the server default (<code className="text-slate-300">q-bio, cs.LG</code>).
          </p>
          <div className="flex flex-wrap gap-2 rounded-md border border-slate-700 bg-slate-900 p-2 min-h-[44px]">
            {cats.map((cat) => (
              <span
                key={cat}
                className="flex items-center gap-1 rounded bg-sky-900/60 px-2 py-0.5 text-xs font-mono text-sky-200"
              >
                {cat}
                <button
                  type="button"
                  onClick={() => removeArxivCategory(cat)}
                  className="ml-0.5 text-sky-400 hover:text-red-400"
                  aria-label={`Remove ${cat}`}
                >
                  ×
                </button>
              </span>
            ))}
            <input
              type="text"
              value={arxivInput}
              onChange={(e) => setArxivInput(e.target.value)}
              onKeyDown={handleArxivKeyDown}
              placeholder="e.g. cs.AI"
              className="min-w-[90px] flex-1 bg-transparent text-sm text-slate-200 placeholder:text-slate-600 focus:outline-none"
            />
          </div>
          <p className="mt-1.5 text-xs text-slate-500">
            Type a category code and press Enter to add it.
          </p>
          {arxivInput.trim() && (
            <button
              type="button"
              onClick={addArxivCategory}
              className="mt-2 rounded bg-slate-800 px-3 py-1 text-xs text-slate-300 hover:bg-slate-700"
            >
              Add "{arxivInput.trim()}"
            </button>
          )}
        </section>
      )}

      {/* ── Vector threshold ── */}
      <section>
        <h2 className="mb-1 text-lg font-semibold text-white">Vector threshold</h2>
        <p className="mb-3 text-sm text-slate-400">
          Cosine similarity floor for the embedding pre-filter. Papers scoring
          below this are discarded without calling the LLM. Lower = more papers
          reach Claude; higher = faster, stricter pre-screening.
        </p>
        <div className="flex items-center gap-4">
          <input
            type="range"
            min={0.25}
            max={0.75}
            step={0.125}
            value={settings.vector_threshold}
            onChange={(e) =>
              setSettings({
                ...settings,
                vector_threshold: Number(e.target.value),
              })
            }
            className="flex-1 accent-sky-500"
          />
          <span className="w-10 text-right font-mono text-sm text-slate-300">
            {settings.vector_threshold.toFixed(3)}
          </span>
        </div>
        <div className="mt-1 flex justify-between text-xs text-slate-600">
          <span>0.25 (pass most)</span>
          <span>0.75 (pass fewest)</span>
        </div>
      </section>

      {/* ── Poll interval ── */}
      <section>
        <h2 className="mb-1 text-lg font-semibold text-white">Poll interval</h2>
        <p className="mb-3 text-sm text-slate-400">
          How often the ingestion loop runs. Changing this takes effect
          immediately without restarting the server.
        </p>
        <select
          value={settings.poll_interval_seconds}
          onChange={(e) =>
            setSettings({
              ...settings,
              poll_interval_seconds: Number(e.target.value),
            })
          }
          className="rounded-md border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-200"
        >
          {INTERVALS.map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
      </section>

      {/* ── Label filter ── */}
      <section>
        <h2 className="mb-1 text-lg font-semibold text-white">Label filter</h2>
        <p className="mb-3 text-sm text-slate-400">
          Which classification labels appear in the dashboard feed. Unchecked
          labels are still stored — you can re-enable them any time.
        </p>
        <div className="grid gap-2 sm:grid-cols-2">
          {ALL_LABELS.map((label) => (
            <label
              key={label}
              className="flex cursor-pointer items-start gap-2 rounded-md border border-slate-800 bg-slate-900 px-3 py-2 text-sm hover:border-slate-600"
            >
              <input
                type="checkbox"
                checked={settings.label_filter.includes(label)}
                onChange={() => toggleLabel(label)}
                className="mt-0.5 accent-sky-500"
              />
              <span>
                <span className="font-medium text-slate-200">{label}</span>
                <span className="ml-1 text-slate-500">— {LABEL_DESCRIPTIONS[label]}</span>
              </span>
            </label>
          ))}
        </div>
      </section>

      {/* ── Actions ── */}
      <div className="flex flex-wrap items-center gap-3">
        <button
          type="submit"
          className="rounded-md bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-500"
        >
          Save settings
        </button>

        <button
          type="button"
          onClick={() => void handleRunNow()}
          disabled={ingestStatus.state === "running"}
          className="rounded-md border border-slate-700 bg-slate-900 px-4 py-2 text-sm font-medium text-slate-300 hover:border-slate-500 hover:text-white disabled:opacity-50"
        >
          {ingestStatus.state === "running" ? "Running…" : "Run ingestion now"}
        </button>

        {message && <p className="text-sm text-emerald-400">{message}</p>}
      </div>

      {/* Ingestion result */}
      {ingestStatus.state === "done" && (
        <div className="rounded-md border border-slate-700 bg-slate-900 px-4 py-3 text-sm text-slate-300">
          <p className="mb-1 font-medium text-slate-200">Ingestion complete</p>
          <div className="flex gap-4 font-mono text-xs">
            <span>scanned <strong className="text-white">{ingestStatus.result.scanned}</strong></span>
            <span>flagged <strong className="text-emerald-400">{ingestStatus.result.flagged}</strong></span>
            <span>discarded <strong className="text-slate-500">{ingestStatus.result.discarded}</strong></span>
            {ingestStatus.result.errors > 0 && (
              <span>errors <strong className="text-amber-400">{ingestStatus.result.errors}</strong></span>
            )}
          </div>
        </div>
      )}

      {(error || ingestStatus.state === "error") && (
        <p className="rounded border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
          {error ?? (ingestStatus.state === "error" ? ingestStatus.message : "")}
        </p>
      )}
    </form>
  );
}
