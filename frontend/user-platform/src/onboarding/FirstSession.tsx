import { externalUrl } from "../externalUrl";
import "./first-session.css";
import { useEffect, useRef, useState } from "react";
import {
  assertRequestScope,
  captureRequestScope,
  extractContextFromPdf,
  getContext,
  request,
  savePaper,
  type SessionScope,
} from "../api";
import { isSessionScopeCurrent } from "../auth";
import type { ContextItem, FlaggedPaper, Source } from "../types";

const coverage: Record<Source, string> = {
  arxiv: "Preprints in the selected arXiv categories.",
  pubmed: "Biomedical publications matching your PubMed search.",
  biorxiv: "Recent biology preprints.",
  medrxiv: "Recent clinical and health preprints.",
  openalex: "Recent scholarly works across disciplines.",
  chemrxiv: "Recent chemistry preprints.",
  hal: "Research deposited in the French HAL archive.",
  scielo: "Open-access SciELO journal articles.",
  jstage: "Articles from the selected Japanese journals.",
};
type Report = {
  status: string;
  recalled?: number;
  screened?: number;
  already_seen?: number;
  flagged?: number;
  discarded?: number;
  errors?: number;
  failures?: { step: string }[];
  queries?: string[];
  skipped?: boolean;
  top_paper?: FlaggedPaper;
};
function post(body: unknown) {
  return {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

/** `request` captures the session at the moment it is called, so checking the
 * scope right before the call pins the request to that scope. */
async function send<T>(scope: SessionScope, path: string, init?: RequestInit): Promise<T> {
  assertRequestScope(scope);
  return request<T>(path, init);
}

export function RunResult({ report }: { report: Report }) {
  const p = report.top_paper;
  const url = externalUrl(p?.url);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");
  return (
    <section aria-live="polite">
      <h3>
        {report.status === "complete" ? "Search complete" : report.status}
      </h3>
      {report.skipped && (
        <p>Retrospective search is disabled in backend settings.</p>
      )}
      {report.queries?.length ? (
        <p>OpenAlex searches: {report.queries.join(" / ")}</p>
      ) : null}
      {report.recalled !== undefined && (
        <p>
          {report.recalled} retrieved · {report.already_seen} already seen ·{" "}
          {report.screened} screened · {report.flagged} flagged ·{" "}
          {report.discarded} discarded · {report.errors} failures
        </p>
      )}
      {Array.from(new Set(report.failures?.map((f) => f.step))).map((step) => (
        <p key={step}>
          {step === "source_unreachable"
            ? "OpenAlex could not be reached."
            : step.replace(/_/g, " ")}
        </p>
      ))}
      {p && (
        <article>
          <h3>{p.title}</h3>
          <b>{p.label}</b>
          <p>{p.reason}</p>
          {p.matched_context?.map((c) => (
            <blockquote key={c.id}>{c.text}</blockquote>
          ))}
          {url && <a href={url}>Read paper</a>}{" "}
          <button
            disabled={saved}
            onClick={() =>
              savePaper(p.id)
                .then(() => setSaved(true))
                .catch((e) => setError(String(e)))
            }
          >
            {saved ? "Saved" : "Save paper"}
          </button>
          {error}
        </article>
      )}
    </section>
  );
}

export default function FirstSession({ tenant, server = "" }: { tenant: string; server?: string }) {
  // Installed servers share tenant ids such as "server-operator". Without a
  // chosen server the page talks to its own, and this storage is that server's.
  const key = "first-session:" + (server && server + ":") + tenant;
  const [open, setOpen] = useState(false);
  const [question, setQuestion] = useState("");
  const [item, setItem] = useState<ContextItem>();
  const [settings, setSettings] = useState<{sources_enabled: Source[]; source_options: Record<string, string[]>}>();
  const [run, setRun] = useState("");
  const [report, setReport] = useState<Report>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // One guided search belongs to the session it was started in: from the saved
  // question or library, through its sources, to the run and its results.
  const workflow = useRef<SessionScope>();
  function restart() {
    setItem(undefined);
    setSettings(undefined);
    setRun("");
    setReport(undefined);
  }
  function fail(e: unknown) {
    // The saved question is out of reach, so go back to the first step.
    if (workflow.current && !isSessionScopeCurrent(workflow.current)) restart();
    setError(e instanceof DOMException ? e.message : String(e));
  }
  useEffect(() => {
    let active = true;
    getContext()
      .then((r) => {
        if (active && !r.items.length && !localStorage.getItem(key))
          setOpen(true);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [key]);
  useEffect(() => {
    if (!run || !open) return;
    let active = true,
      timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const data = await send<Report>(workflow.current!, "/api/first-session/runs/" + run);
        if (!active) return;
        setReport(data);
        setError("");
        if (!["complete", "failed"].includes(data.status))
          timer = setTimeout(poll, 1000);
      } catch (e) {
        if (active) {
          fail(e);
          if (isSessionScopeCurrent(workflow.current!)) timer = setTimeout(poll, 3000);
        }
      }
    }
    void poll();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [open, run]);
  async function act(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  }
  async function configure(scope: SessionScope, ctx: ContextItem) {
    setItem(ctx);
    const criteria = await send<Record<string, string[]>>(
      scope,
      "/api/first-session/criteria/" + ctx.id,
    );
    const saved = await send<{criteria: Record<string, string[]> | null; sources_enabled: Source[]}>(scope, "/api/first-session/sources");
    setSettings({ sources_enabled: saved.sources_enabled, source_options: saved.criteria ?? criteria });
  }
  /** Saves the question in the box, then loads the sources to choose from. */
  async function ask() {
    const scope = workflow.current = captureRequestScope();
    await configure(scope, await send<ContextItem>(
      scope,
      "/api/context/text?defer_backfill=true",
      post({ text: question, type: "question" }),
    ));
  }
  async function start() {
    const scope = workflow.current!;
    const options = Object.fromEntries(Object.entries(settings!.source_options)
      .map(([key, values]) => [key, values.map(value => value.trim()).filter(Boolean)]));
    await send(scope, "/api/first-session/sources", {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ criteria: options }),
    });
    const r = await send<{ id: string }>(
      scope,
      "/api/first-session/runs/" + item!.id,
      { method: "POST" },
    );
    setReport({ status: "searching" });
    setRun(r.id);
  }
  async function upload(file: File) {
    const scope = workflow.current = captureRequestScope();
    if (file.name.toLowerCase().endsWith(".pdf")) {
      const pdf = await extractContextFromPdf(file, scope);
      setQuestion(pdf.items.map((i) => i.text).join("\n"));
      return;
    }
    const body = post({
      format: file.name.toLowerCase().endsWith(".ris") ? "ris" : "csl-json",
      content: await file.text(),
    });
    const preview = await send<{ items: ContextItem[] }>(
      scope,
      "/api/library/preview",
      body,
    );
    const imported = await send<{ index_status: string }>(
      scope,
      "/api/library/import?defer_backfill=true",
      body,
    );
    if (imported.index_status !== "ready")
      throw Error(
        "Library saved. Retry the import to rebuild its search index.",
      );
    await configure(scope, preview.items[0]);
  }
  if (!open)
    return (
      <button className="guide-trigger" onClick={() => setOpen(true)}>
        Guided first search
      </button>
    );
  return (
    <section className="first-session" aria-label="Guided first search">
      <button
        onClick={() => {
          localStorage.setItem(key, "1");
          setOpen(false);
        }}
      >
        Close guide
      </button>
      <fieldset disabled={busy}>
        {!settings ? (
          <>
            <h2>What question are you researching?</h2>
            <textarea
              aria-label="Research question"
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
            />
            <button
              disabled={!question.trim()}
              onClick={() => act(ask)}
            >
              Choose sources
            </button>
            <label>
              Or upload a PDF, RIS or CSL-JSON library{" "}
              <input
                type="file"
                accept=".pdf,.ris,.json"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) void act(() => upload(f));
                }}
              />
            </label>
          </>
        ) : !report ? (
          <>
            <h2>Sources for ongoing monitoring</h2>
            <p>
              These interests apply to your workspace. The first
              search uses OpenAlex.
            </p>
            {settings.sources_enabled.map(
              (s) => (
                <div key={s}>
                  <label>
                    {s} — {coverage[s]}
                  </label>
                  {["pubmed", "arxiv", "jstage"].includes(s) && (
                    <input
                      aria-label={s + " criteria"}
                      value={(settings.source_options[s] ?? []).join(",")}
                      onChange={(e) =>
                        setSettings({
                          ...settings,
                          source_options: {
                            ...settings.source_options,
                            [s]:
                              s === "pubmed"
                                ? [e.target.value]
                                : e.target.value.split(","),
                          },
                        })
                      }
                    />
                  )}
                </div>
              ),
            )}
            <button onClick={() => act(start)}>Search prior work</button>
          </>
        ) : (
          <>
            <RunResult report={report} />
            {["complete", "failed"].includes(report.status) && (
              <>
                <button onClick={() => act(start)}>Retry search</button>
                <button
                  onClick={restart}
                >
                  Broaden question
                </button>
              </>
            )}
          </>
        )}
      </fieldset>
      {busy && <p role="status">Working…</p>}
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
