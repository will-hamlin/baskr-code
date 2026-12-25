# Guided first search

An empty workspace opens a guide for entering a research question, extracting context from a PDF, or importing a reference library. Close the guide to skip it, or use Guided first search to reopen it. Review source coverage before starting the retrospective search.

Forward polling uses the global settings row. PubMed uses the editable search expression and arXiv uses the editable category list. Installation environment values seed new settings. For new research context the guide suggests a PubMed expression using up to eight subject terms from the first deterministic OpenAlex query. Other sources keep their adapter-specific coverage.

The text and library routes accept defer_backfill=true during setup. Starting the guided search explicitly queues one bounded OpenAlex run. Ordinary library imports schedule one run after a successful index refresh when new references were added and automatic backfill is enabled. The first reference supplies the search title and screening uses the tenant corpus.

GET /api/first-session/criteria/{item_id} returns suggested criteria. POST /api/first-session/runs/{item_id} starts a rate-limited run and returns its ID. GET /api/first-session/runs/{run_id} returns its tenant-scoped progress and outcome. The additive backfill_runs table stores the report and highest-similarity flagged paper. Retrieved counts distinct candidates within the cap. Failures include source requests and screening errors. Successful empty searches and failed queries remain distinguishable.
