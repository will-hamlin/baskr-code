# Feed reasons and feedback

Research review, search and saved papers share the academic paper components. The active feed already rendered the classification reason and stored Stage-1 context snapshots. The legacy card actions and relevance form were absent from these routes. A snapshot describes a topical match at screening time. The classifier considered the whole corpus.

The relationship badge now includes the classifier label and its meaning. Each quoted match links to the current context item. Older papers keep the existing missing-evidence message. Opening a paper offers Useful, Not relevant or Uncertain with an optional note.

Save uses the archive. Dismiss hides the flagged row through the existing endpoint and offers ten seconds to restore it. Both wait for acknowledgement before updating the feed. Explicit judgments use PUT /api/papers/{id}/feedback. A single Postgres statement updates the tenant-scoped relevance record and writes training_log.relevance and relevance_reason, including for legacy feed or archive papers missing a log row. Re-screening updates classification fields independently. The schema copies prior judgments onto matching log rows.

GET /api/feedback/quality counts all non-discarded training rows and their latest explicit judgments in the authenticated workspace. Research review refreshes the count after feedback is saved. Classifier settings are unchanged.
