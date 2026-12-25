# Per-tenant vector query mode

Set
CONTEXT_SEARCH_MODE=per_tenant to issue one tenant-filtered KNN per populated
corpus, with at most four concurrent queries. Applies to title gating and
abstract screening. Backfill remains a single tenant-filtered query. Shared
mode remains the default, preserving existing throughput/cost behavior.

This removes the specific global top-k crowding failure where a large tenant
occupies all result slots. HNSW itself is still approximate: the feature is
not a claim of mathematically exact recall. Load-test before enabling at scale;
query count now grows with populated tenants. No production index was changed.

Unit tests verify mode selection, populated-tenant coverage and backfill scope;
real Redis integration builds 30 dominant-context vectors plus one small-tenant
vector and checks that both owners are returned in per-tenant mode.
