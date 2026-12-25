// Lab Context settings page (handoff "Lab Context").
// Companion to the Research Dashboard welcome screen — lets a user give the
// system background about their lab: reference documents, open questions, and
// miscellaneous notes. Numbered 1-2-3 guide: each input sits beside a circled
// step number, separated by hairline dividers, in a single centred column.
import { useEffect, useRef, useState } from "react";
import {
  addContextText,
  deleteContext,
  extractContextFromPdf,
  getContext,
} from "../../api";
import type { ContextItem, ContextType } from "../../types";
import TopNav from "../welcome/TopNav";

const TYPE_LABELS: Record<ContextType, string> = {
  question: "Open question",
  finding: "Finding",
  assumption: "Assumption",
  method: "Method",
  note: "Note",
};

// A file the user has staged for upload. We hold the File handle so Save can
// POST the actual bytes; name/size are cached for rendering the chip.
interface StagedFile {
  id: string;
  name: string;
  size: number;
  file: File;
}

// B / KB / MB — handoff §"Size formatting".
function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1048576) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / 1048576).toFixed(1)} MB`;
}

// Circled step number on the left rail — 34×34, faint hairline ring.
const stepBadge =
  "flex h-[34px] w-[34px] flex-shrink-0 items-center justify-center rounded-full border-[1.5px] border-step-ring font-sans text-[15px] text-[#d8d8d8]";
const stepTitle = "font-sans text-[19px] font-medium text-primary-text mb-1";
const fieldHelper = "font-sans text-[14px] leading-[1.6] text-muted-text";
const textareaClass =
  "w-full resize-y box-border rounded-[10px] border border-field-border bg-surface px-4 py-[14px] font-sans text-[15px] leading-[1.65] text-primary-text outline-none transition-colors duration-150 placeholder:text-[#6b6f76] focus:border-[#6b6f76] focus:bg-surface-hover";

type SubTab = "current" | "add";

export default function LabContextPage() {
  const [subTab, setSubTab] = useState<SubTab>("current");
  const [uploadedFiles, setUploadedFiles] = useState<StagedFile[]>([]);
  const [openQuestions, setOpenQuestions] = useState("");
  const [miscNotes, setMiscNotes] = useState("");
  const [dragOver, setDragOver] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [contextItems, setContextItems] = useState<ContextItem[]>([]);
  const [autoQuestions, setAutoQuestions] = useState<ContextItem[]>([]);
  const [loadingContext, setLoadingContext] = useState(true);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const loadContext = async () => {
    setLoadingContext(true);
    try {
      const { items, auto_questions } = await getContext();
      setContextItems(
        [...items].sort((a, b) => (a.created_at < b.created_at ? 1 : -1)),
      );
      setAutoQuestions(auto_questions ?? []);
    } catch {
      setContextItems([]);
      setAutoQuestions([]);
    } finally {
      setLoadingContext(false);
    }
  };

  useEffect(() => {
    loadContext();
  }, []);

  const handleDeleteItem = async (id: string) => {
    setDeletingId(id);
    try {
      await deleteContext(id);
      setContextItems((prev) => prev.filter((item) => item.id !== id));
    } catch {
      // Best-effort — leave the item in place so the user can retry.
    } finally {
      setDeletingId(null);
    }
  };

  const addFiles = (files: FileList | null) => {
    if (!files) return;
    const validFiles = Array.from(files).filter((file) => /\.pdf$/i.test(file.name));
    setSaveError(validFiles.length === files.length ? null : "Please choose PDF files. Paste other content into notes.");
    const staged = validFiles.map((file) => ({
      id: `${file.name}-${file.size}-${file.lastModified}-${Math.random()
        .toString(36)
        .slice(2)}`,
      name: file.name,
      size: file.size,
      file,
    }));
    setUploadedFiles((prev) => [...prev, ...staged]);
  };

  const removeFile = (id: string) =>
    setUploadedFiles((prev) => prev.filter((f) => f.id !== id));

  const handleSave = async () => {
    setSaving(true);
    setSaveError(null);
    setSaved(false);
    try {
      for (const staged of uploadedFiles) {
        const { items } = await extractContextFromPdf(staged.file);
        for (const item of items) {
          await addContextText(item.text, item.type);
        }
      }
      const questionLines = openQuestions
        .split("\n")
        .map((line) => line.trim())
        .filter(Boolean);
      for (const line of questionLines) {
        await addContextText(line, "question");
      }
      const noteLines = miscNotes
        .split("\n")
        .map((line) => line.trim())
        .filter(Boolean);
      for (const line of noteLines) {
        await addContextText(line, "note");
      }
      setUploadedFiles([]);
      setOpenQuestions("");
      setMiscNotes("");
      setSaved(true);
      await loadContext();
      setSubTab("current");
    } catch (e) {
      setSaveError(e instanceof Error ? e.message : "Failed to save context.");
    } finally {
      setSaving(false);
    }
  };

  const handleCancel = () => {
    setUploadedFiles([]);
    setOpenQuestions("");
    setMiscNotes("");
    setSaveError(null);
    setSaved(false);
  };

  return (
    <div className="flex h-screen flex-col">
      <TopNav active="labContext" />

      <div className="flex h-[calc(100vh-56px)]">
        {/* Main panel */}
        <main className="lc-scroll box-border flex-1 overflow-y-auto pb-20 pt-14">
          <div className="mx-auto box-border max-w-[720px] px-14">
            {/* Header */}
            <h1 className="mb-1 font-sans text-[34px] font-semibold tracking-[-0.01em] text-primary-text">
              Lab Context
            </h1>
            <p className="mb-8 font-sans text-[15px] leading-[1.6] text-muted-text">
              Three things help us flag the right papers for your lab.
            </p>

            {/* Sub-tabs — view what's already saved, or add more. */}
            <div className="mb-9 flex items-center overflow-hidden self-start rounded-[12px] border border-white/20 bg-white/[0.02]">
              <button
                type="button"
                onClick={() => setSubTab("current")}
                className={`border-r border-white/15 px-[18px] py-2 font-sans text-[14px] tracking-[0.01em] transition-colors duration-200 ${
                  subTab === "current"
                    ? "bg-white/[0.08] text-primary-text"
                    : "text-muted-text hover:bg-white/[0.05] hover:text-primary-text"
                }`}
              >
                Current Context
              </button>
              <button
                type="button"
                onClick={() => setSubTab("add")}
                className={`px-[18px] py-2 font-sans text-[14px] tracking-[0.01em] transition-colors duration-200 ${
                  subTab === "add"
                    ? "bg-white/[0.08] text-primary-text"
                    : "text-muted-text hover:bg-white/[0.05] hover:text-primary-text"
                }`}
              >
                Context Addition
              </button>
            </div>

            {subTab === "current" ? (
              /* Current context set — everything already saved, so a user can
                 see what the pipeline is actually screening against instead of
                 this page being a write-only upload form. */
              <div className="mb-[38px]">
                <p className={`${fieldHelper} mb-4`}>
                  Everything Baskr currently screens incoming papers against.
                </p>
                {loadingContext ? (
                  <p className="font-sans text-[14px] text-muted-text">
                    Loading context…
                  </p>
                ) : contextItems.length === 0 ? (
                  <p className="font-sans text-[14px] text-muted-text">
                    Nothing saved yet — add questions, notes, or documents from
                    the Context Addition tab.
                  </p>
                ) : (
                  <div className="flex flex-col gap-[7px]">
                    {contextItems.map((item) => (
                      <div
                        key={item.id}
                        className="flex items-start gap-3 rounded-[8px] border border-field-border bg-surface px-[14px] py-3"
                      >
                        <span className="mt-[1px] flex-shrink-0 rounded-[5px] bg-white/[0.06] px-2 py-[3px] font-sans text-[11px] font-medium uppercase tracking-[0.04em] text-secondary-text">
                          {TYPE_LABELS[item.type]}
                        </span>
                        <p className="min-w-0 flex-1 whitespace-pre-wrap font-sans text-[13.5px] leading-[1.55] text-primary-text">
                          {item.text}
                        </p>
                        <button
                          type="button"
                          onClick={() => handleDeleteItem(item.id)}
                          disabled={deletingId === item.id}
                          aria-label="Remove context item"
                          className="flex-shrink-0 px-[2px] text-[18px] leading-none text-faint-text transition-colors hover:text-primary-text disabled:opacity-50"
                        >
                          ×
                        </button>
                      </div>
                    ))}
                  </div>
                )}

                {/* Open questions baskr inferred from the context above — the
                    "discovery" surface it also screens against. Read-only: they
                    regenerate whenever the context changes. */}
                {!loadingContext && autoQuestions.length > 0 && (
                  <div className="mt-8">
                    <p className={`${fieldHelper} mb-1`}>
                      Open questions Baskr inferred
                    </p>
                    <p className="mb-4 font-sans text-[12.5px] leading-[1.5] text-faint-text">
                      Auto-generated from your context to surface papers that solve
                      the problems it implies. These update when your context changes.
                    </p>
                    <div className="flex flex-col gap-[7px]">
                      {autoQuestions.map((q) => (
                        <div
                          key={q.id}
                          className="flex items-start gap-3 rounded-[8px] border border-dashed border-field-border bg-transparent px-[14px] py-3"
                        >
                          <span className="mt-[1px] flex-shrink-0 rounded-[5px] bg-emerald-500/10 px-2 py-[3px] font-sans text-[11px] font-medium uppercase tracking-[0.04em] text-emerald-300">
                            Auto
                          </span>
                          <p className="min-w-0 flex-1 whitespace-pre-wrap font-sans text-[13.5px] leading-[1.55] text-secondary-text">
                            {q.text}
                          </p>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <>
                {/* Step 1 — Upload reference documents */}
                <div className="mb-9 flex gap-[22px] border-b border-divider pb-9">
                  <div className={stepBadge}>1</div>
                  <div className="min-w-0 flex-1">
                    <div className={stepTitle}>Upload reference documents</div>
                    <p className={`${fieldHelper} mb-[18px]`}>
                      Prior papers, grant proposals, or lab notes as text-based PDFs.
                      Documents are processed temporarily; only extracted context is saved.
                    </p>
                    <input
                      ref={fileInputRef}
                      type="file"
                      accept="application/pdf,.pdf"
                      multiple
                      className="hidden"
                      onChange={(e) => {
                        addFiles(e.target.files);
                        e.target.value = "";
                      }}
                    />
                    <div
                      role="button"
                      tabIndex={0}
                      onClick={() => fileInputRef.current?.click()}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          fileInputRef.current?.click();
                        }
                      }}
                      onDragOver={(e) => {
                        e.preventDefault();
                        setDragOver(true);
                      }}
                      onDragLeave={() => setDragOver(false)}
                      onDrop={(e) => {
                        e.preventDefault();
                        setDragOver(false);
                        addFiles(e.dataTransfer.files);
                      }}
                      className={`cursor-pointer rounded-[12px] border-[1.5px] border-dashed p-[30px] text-center transition-colors duration-200 ${
                        dragOver
                          ? "border-[#6b6f76] bg-surface-hover"
                          : "border-muted-border bg-surface hover:border-[#6b6f76] hover:bg-surface-hover"
                      }`}
                    >
                      <svg
                        width="26"
                        height="26"
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="#c8c8c8"
                        strokeWidth="1.6"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                        className="mx-auto mb-2.5"
                        aria-hidden="true"
                      >
                        <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                        <polyline points="17 8 12 3 7 8" />
                        <line x1="12" y1="3" x2="12" y2="15" />
                      </svg>
                      <div className="font-sans text-[14px] text-[#d8d8d8]">
                        Drag files here or{" "}
                        <span className="text-primary-text underline">
                          browse
                        </span>
                      </div>
                    </div>

                    {/* File list */}
                    {uploadedFiles.length > 0 && (
                      <div className="mt-3 flex flex-col gap-[7px]">
                        {uploadedFiles.map((f) => (
                          <div
                            key={f.id}
                            className="flex items-center gap-[9px] rounded-[8px] border border-field-border bg-surface px-[11px] py-2"
                          >
                            <svg
                              width="15"
                              height="15"
                              viewBox="0 0 24 24"
                              fill="none"
                              stroke="#c8c8c8"
                              strokeWidth="1.7"
                              strokeLinecap="round"
                              strokeLinejoin="round"
                              className="flex-shrink-0"
                              aria-hidden="true"
                            >
                              <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                              <polyline points="14 2 14 8 20 8" />
                            </svg>
                            <div className="min-w-0 flex-1 truncate font-sans text-[13px] text-[#e2e2e2]">
                              {f.name}
                            </div>
                            <div className="flex-shrink-0 font-sans text-[12px] text-faint-text">
                              {formatSize(f.size)}
                            </div>
                            <button
                              type="button"
                              onClick={() => removeFile(f.id)}
                              aria-label={`Remove ${f.name}`}
                              className="flex-shrink-0 px-[2px] text-[18px] leading-none text-faint-text transition-colors hover:text-primary-text"
                            >
                              ×
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>

                {/* Step 2 — Relevant open questions */}
                <div className="mb-9 flex gap-[22px] border-b border-divider pb-9">
                  <div className={stepBadge}>2</div>
                  <div className="min-w-0 flex-1">
                    <div className={stepTitle}>Relevant open questions</div>
                    <p className={`${fieldHelper} mb-4`}>
                      List the questions your lab is actively trying to answer.
                      Papers that speak to these get prioritised.
                    </p>
                    <textarea
                      value={openQuestions}
                      onChange={(e) => setOpenQuestions(e.target.value)}
                      placeholder={
                        "e.g. What mechanism drives PSL energy transfer at low temperatures?\nDoes the equatorial curvature anomaly replicate across hemispheres?"
                      }
                      className={`${textareaClass} min-h-[120px]`}
                    />
                  </div>
                </div>

                {/* Step 3 — What to focus on */}
                <div className="mb-[38px] flex gap-[22px]">
                  <div className={stepBadge}>3</div>
                  <div className="min-w-0 flex-1">
                    <div className={stepTitle}>What to focus on</div>
                    <p className={`${fieldHelper} mb-4`}>
                      Collaborators, methods you favour, journals you trust,
                      topics to avoid.
                    </p>
                    <textarea
                      value={miscNotes}
                      onChange={(e) => setMiscNotes(e.target.value)}
                      placeholder="e.g. We collaborate closely with the Hertz lab at Stanford. Prefer empirical over purely theoretical work. Skip anything paywalled behind Elsevier."
                      className={`${textareaClass} min-h-[100px]`}
                    />
                  </div>
                </div>

                {/* Footer actions — aligned under the field column (34px badge + 22px gap) */}
                <div className="flex items-center justify-end gap-3 pl-[56px]">
                  {saveError && (
                    <p className="mr-auto font-sans text-[13px] text-red-400">
                      {saveError}
                    </p>
                  )}
                  {saved && !saveError && (
                    <p className="mr-auto font-sans text-[13px] text-emerald-400">
                      Context saved.
                    </p>
                  )}
                  <button
                    type="button"
                    onClick={handleCancel}
                    disabled={saving}
                    className="rounded-[8px] border border-muted-border bg-transparent px-5 py-[9px] font-sans text-[14px] text-[#c8c8c8] transition-colors hover:border-[#6b6f76] hover:bg-surface-hover disabled:opacity-50"
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    onClick={handleSave}
                    disabled={saving}
                    className="rounded-[8px] border border-primary-text bg-primary-text px-[22px] py-[9px] font-sans text-[14px] font-medium text-bg transition-colors hover:bg-white disabled:opacity-50"
                  >
                    {saving ? "Saving…" : "Save context"}
                  </button>
                </div>
              </>
            )}
          </div>
        </main>
      </div>
    </div>
  );
}
