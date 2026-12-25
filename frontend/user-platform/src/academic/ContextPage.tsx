import { useEffect, useRef, useState } from "react";
import {
  addContextText,
  captureRequestScope,
  deleteContext,
  extractContextFromPdf,
  getContext,
  request,
  type SessionScope,
} from "../api";
import type { ContextItem, ContextType } from "../types";
import {
  errorText,
  kinds,
  Modal,
  SearchField,
  Status,
  useResource,
} from "./shared";

export default function ContextPage() {
  const resource = useResource(getContext);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("ALL");
  const [editing, setEditing] = useState<ContextItem | "new">();
  const [deleting, setDeleting] = useState<ContextItem>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [candidates, setCandidates] =
    useState<{ scope: SessionScope; items: { type: ContextType; text: string }[] }>();
  const fileRef = useRef<HTMLInputElement>(null);
  const target = new URLSearchParams(location.hash.split("?")[1]).get("item");
  useEffect(() => {
    if (target && resource.data) document.getElementById("context-" + target)?.focus();
  }, [target, resource.data]);
  const searched = (resource.data?.items ?? []).filter((c) =>
    c.text.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()),
  );
  const rows = searched.filter((c) => filter === "ALL" || c.type === filter);
  return (
    <main id="main" tabIndex={-1} className="index-page context-page">
      <div className="page-heading">
        <h1>Lab context</h1>
        <SearchField context value={query} onChange={setQuery} />
        <div className="page-controls context-controls">
          <label className="select-label" data-tour="context-filter">
            <span className="sr-only">Type</span>
            <select
              id="filter"
              aria-label="Type"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            >
              <option value="ALL">All types ({searched.length})</option>
              {Object.entries(kinds).map(([key, label]) => (
                <option key={key} value={key}>
                  {label} ({searched.filter((c) => c.type === key).length})
                </option>
              ))}
            </select>
          </label>
          <button
            className="primary-button"
            data-tour="context-add"
            onClick={() => setEditing("new")}
          >
            Add context
          </button>
        </div>
      </div>
      <Status {...resource} retry={resource.reload} />
      {error && (
        <p className="load-status" role="alert">
          {error}
        </p>
      )}
      <div data-tour="context-list">
      {resource.data &&
        (rows.length ? (
          <div
            className="condensed-scroll"
            role="region"
            aria-label="Lab context"
            tabIndex={0}
          >
            <table className="context-index condensed-table">
              <caption className="sr-only">Lab research context</caption>
              <colgroup>
                <col style={{ width: "16%" }} />
                <col style={{ width: "68%" }} />
                <col style={{ width: "16%" }} />
              </colgroup>
              <thead>
                <tr>
                  <th>Type</th>
                  <th>Research context</th>
                  <th>
                    <span className="sr-only">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {rows.map((c) => (
                  <tr key={c.id} id={"context-" + c.id} tabIndex={-1}>
                    <td>
                      <span className="context-kind">{kinds[c.type]}</span>
                    </td>
                    <td>
                      <h2>{c.text}</h2>
                    </td>
                    <td>
                      <div className="context-actions">
                        <button
                          className="text-button"
                          aria-label={`Edit ${c.text}`}
                          onClick={() => setEditing(c)}
                        >
                          Edit
                        </button>
                        <button
                          className="text-button"
                          aria-label={`Delete ${c.text}`}
                          onClick={() => {
                            setError("");
                            setDeleting(c);
                          }}
                        >
                          Delete
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="empty">
            <h2>
              {query || filter !== "ALL"
                ? "No matching context"
                : "Add your research context"}
            </h2>
            <p>
              Add an open question, assumption, finding, method, or background
              note to guide discovery.
            </p>
          </div>
        ))}
      </div>
      <div className="context-import">
        <button
          className="secondary-button"
          data-tour="context-import"
          disabled={busy}
          onClick={() => fileRef.current?.click()}
        >
          {busy ? "Extracting…" : "Import from PDF"}
        </button>
        <p className="muted">
          Review extracted context before saving. The PDF is processed
          temporarily.
        </p>
        <input
          ref={fileRef}
          className="sr-only"
          tabIndex={-1}
          type="file"
          accept="application/pdf,.pdf"
          aria-label="PDF file"
          onChange={async (e) => {
            const field = e.currentTarget;
            const file = field.files?.[0];
            if (!file) return;
            setBusy(true);
            setError("");
            // What is read from this PDF may only be saved in this workspace.
            const scope = captureRequestScope();
            try {
              const result = await extractContextFromPdf(file, scope);
              setCandidates({ scope, items: result.items });
            } catch (err) {
              setError(errorText(err));
            } finally {
              setBusy(false);
              field.value = "";
            }
          }}
        />
      </div>
      {!!resource.data?.auto_questions?.length && (
        <section className="generated-context">
          <h2>Suggested open questions</h2>
          <p className="muted">
            Generated from your context; refreshed automatically when your
            context changes.
          </p>
          {resource.data.auto_questions.map((c) => (
            <div className="context-match" key={c.id} id={"context-" + c.id} tabIndex={-1}>
              <p>{c.text}</p>
            </div>
          ))}
        </section>
      )}
      {editing && (
        <ContextEditor
          item={editing === "new" ? undefined : editing}
          close={() => setEditing(undefined)}
          saved={() => {
            setEditing(undefined);
            resource.reload();
          }}
        />
      )}
      {deleting && (
        <Modal busy={busy} onClose={() => setDeleting(undefined)}>
          <div className="context-form">
            <h1 id="dialog-title">Delete context?</h1>
            <p>{deleting.text}</p>
            <p className="muted">
              This removes it from future screening. Recorded paper matches
              remain unchanged.
            </p>
            {error && <p role="alert">{error}</p>}
            <div className="form-actions">
              <button
                className="primary-button"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  setError("");
                  try {
                    await deleteContext(deleting.id);
                    setDeleting(undefined);
                    resource.reload();
                  } catch (err) {
                    setError(errorText(err));
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                {busy ? "Deleting…" : "Delete context"}
              </button>
              <button
                disabled={busy}
                className="text-button"
                onClick={() => setDeleting(undefined)}
              >
                Cancel
              </button>
            </div>
          </div>
        </Modal>
      )}
      {candidates && (
        <PdfReview
          initial={candidates.items}
          scope={candidates.scope}
          close={() => setCandidates(undefined)}
          changed={resource.reload}
        />
      )}
    </main>
  );
}
function ContextEditor({
  item,
  close,
  saved,
}: {
  item?: ContextItem;
  close: () => void;
  saved: () => void;
}) {
  const [text, setText] = useState(item?.text ?? "");
  const [type, setType] = useState<ContextType>(item?.type ?? "question");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <Modal onClose={close} busy={busy}>
      <form
        className="context-form"
        onSubmit={async (e) => {
          e.preventDefault();
          if (!text.trim()) return;
          setBusy(true);
          setError("");
          try {
            if (item)
              await request(`/api/context/${encodeURIComponent(item.id)}`, {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ text: text.trim(), type }),
              });
            else await addContextText(text.trim(), type);
            saved();
          } catch (err) {
            setError(errorText(err));
          } finally {
            setBusy(false);
          }
        }}
      >
        <h1 id="dialog-title">{item ? "Edit" : "Add"} context</h1>
        <label htmlFor="context-kind">Type</label>
        <select
          disabled={busy}
          id="context-kind"
          value={type}
          onChange={(e) => setType(e.target.value as ContextType)}
        >
          {Object.entries(kinds).map(([key, label]) => (
            <option value={key} key={key}>
              {label}
            </option>
          ))}
        </select>
        <label htmlFor="context-text">Research context</label>
        <textarea
          id="context-text"
          rows={5}
          maxLength={10000}
          required
          disabled={busy}
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        {error && <p role="alert">{error}</p>}
        <div className="form-actions">
          <button className="primary-button" disabled={busy || !text.trim()}>
            {busy ? "Saving…" : "Save context"}
          </button>
          <button
            type="button"
            className="text-button"
            disabled={busy}
            onClick={close}
          >
            Cancel
          </button>
        </div>
      </form>
    </Modal>
  );
}
function PdfReview({
  initial,
  scope,
  close,
  changed,
}: {
  initial: { type: ContextType; text: string }[];
  scope: SessionScope;
  close: () => void;
  changed: () => void;
}) {
  const [items, setItems] = useState(
    initial.map((item, id) => ({ ...item, id, selected: true })),
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <Modal onClose={close} busy={busy}>
      <form
        className="context-form"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError("");
          try {
            for (const item of items.filter((c) => c.selected)) {
              await addContextText(item.text.trim(), item.type, scope);
              setItems((prev) => prev.filter((c) => c.id !== item.id));
              changed();
            }
            close();
          } catch (err) {
            setError(errorText(err));
          } finally {
            setBusy(false);
          }
        }}
      >
        <h1 id="dialog-title">Review extracted context</h1>
        <p>
          {items.length
            ? "Select and edit the context you want to save."
            : "No context was extracted from this PDF."}
        </p>
        {items.map((item) => (
          <div className="pdf-candidate" key={item.id}>
            <label>
              <input
                disabled={busy}
                type="checkbox"
                checked={item.selected}
                onChange={(e) =>
                  setItems((prev) =>
                    prev.map((c) =>
                      c.id === item.id
                        ? { ...c, selected: e.target.checked }
                        : c,
                    ),
                  )
                }
              />{" "}
              Include context {item.id + 1}
            </label>
            <select
              aria-label={`Type for context ${item.id + 1}`}
              disabled={busy}
              value={item.type}
              onChange={(e) =>
                setItems((prev) =>
                  prev.map((c) =>
                    c.id === item.id
                      ? { ...c, type: e.target.value as ContextType }
                      : c,
                  ),
                )
              }
            >
              {Object.entries(kinds).map(([key, label]) => (
                <option value={key} key={key}>
                  {label}
                </option>
              ))}
            </select>
            <textarea
              aria-label={`Extracted context ${item.id + 1}`}
              required={item.selected}
              disabled={busy}
              value={item.text}
              onChange={(e) =>
                setItems((prev) =>
                  prev.map((c) =>
                    c.id === item.id ? { ...c, text: e.target.value } : c,
                  ),
                )
              }
            />
          </div>
        ))}
        {error && (
          <p role="alert">
            {error} Successfully saved items have been removed from this list.
          </p>
        )}
        <button
          className="primary-button"
          disabled={
            busy ||
            !items.some((c) => c.selected) ||
            items.some((c) => c.selected && !c.text.trim())
          }
        >
          {busy ? "Saving…" : "Save selected context"}
        </button>
      </form>
    </Modal>
  );
}
