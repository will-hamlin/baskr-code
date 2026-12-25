# Portable saved-research exports

POST /api/papers/export with paper_ids (1–100 saved ids) and
format (markdown-zip or csl-json). The authenticated tenant must own every
requested saved paper; a missing id fails the whole request. ZIP files contain
one safely named Markdown note per paper and a CSL JSON bibliography, suitable
for a notes-tool import workflow. Screening reasons are explicitly assessments,
and machine-generated abstracts are marked in Markdown and omitted from CSL's
publisher-abstract field. No local PDFs, credentials or context corpus exported.

Checkpoint: native Obsidian vault writing, Notion OAuth/page creation, ORCID
identity linking and Semantic Scholar library sync are not implemented. This
branch provides portable files without pretending to have linked any account.
Source type in CSL is a generic article-journal pending richer publication type
metadata (preprints are not journal-verified by this export).

Tests verify archive tenant isolation using real Postgres, all-or-nothing API
selection, path-safe ZIP entries and markup/synthetic-summary handling.
