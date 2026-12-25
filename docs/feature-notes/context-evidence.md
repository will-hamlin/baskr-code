# Explicit evidence for research context

Adds durable Postgres
evidence links (RLS enabled, backend access only), with composite context/tenant
foreign keys. PUT /api/context/{id}/evidence/{paper_id} accepts supports,
contradicts or uncertain plus an explanation and optional excerpt. Both context
and paper must belong to the authenticated tenant. GET returns links and counts;
DELETE removes a link. Updating the same pair edits rather than inflates counts.

This is explicit human attribution. A screening label alone never changes a
belief. Title/DOI snapshots preserve the link after feed pruning; deleting the
context intentionally removes its evidence links. The snapshot is bibliographic
provenance, not a verified quotation. This uses durable Postgres rather than the
older strategy's Redis-only idea, consistent with current system-of-record policy.

Checkpoint: frontend evidence editor, LLM attribution proposals, notifications,
confidence decay/reweighting and Iris integration remain. No confidence formula
or statistical meaning is invented for paper counts. Tenant bearer tokens do
not yet identify individual lab members, so attribution records user, not a
fabricated person identity. Tests include real schema re-run, cross-tenant
rejection, updates, pruning survival and context-deletion cleanup.
