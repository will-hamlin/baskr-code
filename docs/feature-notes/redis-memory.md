# Redis memory bounds

Operations health now reports maxmemory, usage and eviction policy. It warns
above 80%, with no memory ceiling, on unsafe/non-cache eviction, or when the
managed server prevents inspection. It never changes server configuration.

`docker compose -f compose.test.yml -p baskr-feature-tests up -d --wait` creates
isolated localhost Postgres/Redis with a 256 MB Redis dataset ceiling and
volatile-lru cache eviction. Configure production through its host dashboard.
For self-hosted Redis, use `maxmemory 256mb` and `maxmemory-policy volatile-lru`.
Size the actual ceiling from measured vectors plus working overhead; leave
container headroom beyond maxmemory. The sample is a test baseline, not a
claim that 256 MB serves every deployment.

Only TTL-bearing embeddings can be evicted. Context and paper vectors are not
silently evicted, which would hide relevant results. Once persistent vector
memory fills the ceiling, writes can still fail: prune the paper index, reduce
retention or increase capacity. Cache eviction does not solve index capacity.

Reference: https://redis.io/docs/latest/develop/reference/eviction/
Unit coverage: bounded/unbounded, high usage, unsafe policy and denied INFO.
Integration verification: existing CI disposable Redis/Postgres job.
