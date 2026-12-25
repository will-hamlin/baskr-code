# Optional local embeddings and isolated model spaces

EMBEDDING_PROVIDER=ollama selects a loopback Ollama /api/embed
service. Set EMBEDDING_MODEL to an installed embedding model, EMBEDDING_DIMS to
its supported output dimension, and OLLAMA_URL if using a different local port.
No model is pulled automatically. OpenAI remains the default. Local calls do
not send data to OpenAI and never silently truncate long text or fall back.

Cache identity includes provider, model, dimensions and EMBEDDING_REVISION.
Non-default vector spaces get distinct context/paper index names and key
prefixes. Existing default indexes remain unchanged; old cache keys expire.
Restart after any configuration change; model tags can be mutable, so increment
EMBEDDING_REVISION whenever underlying weights change. Finite, nonzero vectors,
dimensions, counts and provider result indices are checked before caching.

Operational checkpoint: install/run a chosen local model, benchmark multilingual
quality and latency, recalibrate thresholds, and rebuild the paper search index
from durable records before switching production. Startup rebuilds context and restores missing paper vectors in the new space
in background batches. Search coverage grows as each batch completes.
Old indexes consume memory until an operator retires them. No production index
or model server was changed. Local classifier training remains a separate,
data-dependent project; this is embeddings only.

Official API checked 2026-09-06: https://docs.ollama.com/api/embed .
Validation uses a mocked Ollama HTTP response, invalid-vector cases, provider
cache separation, plus real Redis tests with two isolated model spaces. Actual
model quality and hardware throughput have not been measured.
