# Reference-manager import

POST /api/library/preview accepts {format: "ris" | "csl-json",
content: "export contents"}; POST /api/library/import persists the same input.
Both resolve the authenticated tenant. Exported titles, authors, DOIs and
abstracts become explicitly labeled bibliographic notes, never claims the lab
has established. A batch is limited to 100 records / 1 MB. Preview is read-only.
Import uses one transaction and stable tenant + DOI/title ids; repeated imports
do not overwrite edited notes. It refreshes the vector index once and reports
pending_rebuild if that fails; restarting the app or repeating the import
rebuilds it. No automatic backfill or question generation is started.

This delivers file-based interoperability, not OAuth or continuous sync. No
external library was accessed. Frontend file picker remains a checkpoint; the
documented API is usable now. Attachments/collections/annotations are not
imported. Malformed records reject the whole batch rather than silently drop.

Provider references checked September 6, 2026:
- https://www.zotero.org/support/kb/field_mappings
- https://www.zotero.org/support/dev/web_api/v3/basics
- https://www.elsevier.support/mendeley/answer/how-can-i-export-my-library

Validation: parser and ASGI unit coverage, plus real Postgres duplicate and
tenant-isolation integration tests in CI. No live OAuth credential was needed.
