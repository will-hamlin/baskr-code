// Two type families live here.
//
// 1. Design view types (Paper, Label, DigestEntry, …) — the shapes the design
//    components under components/welcome|flagged|labcontext render. api.ts
//    adapts current backend responses into these.
// 2. Backend types (BackendPaper, BackendLabel, FlaggedPaper, …) — mirrors of
//    backend/app/models.py used by the raw API wrappers in api.ts.

// ---------------------------------------------------------------------------
// Design view types
// ---------------------------------------------------------------------------

export type ProfileItemKind =
  | "open_question"
  | "assumption"
  | "finding"
  | "planned_experiment";

export type Label =
  | "ANSWERS"
  | "CONTRADICTS"
  | "EXTENDS"
  | "NOT_RELEVANT"
  | "SCOOP";

export interface ProfileItem {
  id: string;
  kind: ProfileItemKind;
  text: string;
}

export interface Profile {
  lab_id: string;
  niche: string;
  display_name: string;
  items: ProfileItem[];
}

export interface Paper {
  language?: string | null;
  source: string;
  source_id: string;
  title: string;
  abstract: string;
  authors: string[];
  doi: string | null;
  url: string | null;
  journal: string | null;
  published: string | null;
  categories: string[];
  uid: string | null;
}

export interface Classification {
  label: Label;
  reason: string;
  // Short LLM-generated phrase naming the concept that tied the paper to the
  // researcher's context, grounded in the paper's nearest vector match.
  keyword: string | null;
  matched_item_id: string | null;
  confidence: number;
  // Stage-2 "would this enable a breakthrough for this lab?" score (0-100).
  // Null/undefined for papers classified before the score existed.
  breakthrough_potential?: number | null;
}

export interface SearchHit {
  paper: Paper;
  classification: Classification;
}

export interface DigestSummary {
  date: string;
  count: number;
  top_label: Label;
}

export interface DigestEntry {
  date: string;
  paper: Paper;
  classification: Classification;
}

// ---------------------------------------------------------------------------
// Backend types (mirror backend/app/models.py — keep in sync)
// ---------------------------------------------------------------------------

export type Source =
  | "pubmed"
  | "arxiv"
  | "biorxiv"
  | "medrxiv"
  | "openalex"
  | "chemrxiv"
  | "hal"
  | "scielo"
  | "jstage";

export type BackendLabel = "ANSWERS" | "EXTENDS" | "CONTRADICTS" | "BACKGROUND";

export type ContextType =
  | "question"
  | "finding"
  | "assumption"
  | "method"
  | "note";

export interface BackendPaper {
  language?: string | null;
  id: string;
  title: string;
  abstract: string | null;
  authors: string[];
  source: Source;
  doi: string | null;
  published_at: string | null;
  pdf_url: string | null;
  url?: string | null;
}

export interface FlaggedPaper extends BackendPaper {
  matched_context?: { id: string; type: ContextType; text: string; score: number }[];
  label: BackendLabel;
  reason: string;
  keyword: string | null;
  // Stage-1 cosine similarity for this tenant's match. Null for papers
  // flagged before this field existed.
  top_similarity: number | null;
  // Stage-2 breakthrough_potential (0-100) — drives the Discovery sort.
  breakthrough_potential: number | null;
  flagged_at: string;
  reviewed: boolean;
  // Only set on archive (saved) copies — see backend save_to_archive.
  saved_at: string | null;
}

export interface ContextItem {
  id: string;
  type: ContextType;
  text: string;
  embedding_key: string | null;
  // True for the open-question surface baskr synthesized from this context.
  auto_generated?: boolean;
  created_at: string;
}

export interface Settings {
  supported_sources?: Source[];
  sources_enabled: Source[];
  vector_threshold: number;
  poll_interval_seconds: number;
  label_filter: BackendLabel[];
  discard_labels: BackendLabel[];
  source_options: Record<string, string[]>;
}
