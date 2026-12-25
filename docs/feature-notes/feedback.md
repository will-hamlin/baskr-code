# Relevance feedback with a reason

Paper details now offer relevant / not relevant / uncertain
plus a required explanation. The form loads prior feedback, waits for server
acknowledgement, and displays failures. GET/PUT /api/papers/{id}/feedback scopes
access to the authenticated tenant. A durable RLS-enabled feedback table keeps
the current corrected judgment, title/DOI snapshot and timestamps after pruning.
It works for older papers without a training-log row. Save/dismiss behavior is
unchanged; relevance feedback is a separate explicit signal.

Checkpoint: training dataset export/join, per-person attribution and any trained
local classifier remain. Feedback does not automatically change thresholds or
claim the classifier has learned. Existing baseline usePaperActions still has
a local-only dismiss TODO despite historical docs implying otherwise; a separate
paper-actions branch will address that discovered gap.

Validation: input/scope API tests, real Postgres correction/pruning/schema tests,
and React success/failure tests. No live researcher feedback was submitted.
