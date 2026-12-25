# Server-confirmed card actions

Extra planned-feature gap discovered in baseline usePaperActions: dismiss was
still a localStorage-only TODO. The legacy interface connects
card dismiss to the existing backend endpoint, adds tenant-scoped restore/undo,
and clears only a prior dismissed training signal on undo. Saves are loaded
from the durable archive, acknowledged before UI success, and no longer offer
a fake local-only unsave. Errors remain visible and per-paper concurrent actions
are blocked. Old global localStorage action sets are no longer read, so they
cannot leak action state across research workspaces.

The toast no longer claims the classifier has automatically learned from a
dismissal. Real archive removal is outside this branch; Saved is a one-way
action. New frontend hook tests exercise failure, successful undo and repeated
save; a real Postgres integration test verifies scoped restoration.
