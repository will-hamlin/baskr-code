# Shared classification retry limit

`classify` now spends a single maximum of three HTTP attempts across malformed
responses and transient errors, with backoff. Terminal errors still fail fast.
The Anthropic client disables SDK-level retries so they cannot multiply this
limit. Auxiliary calls retain the application's existing `with_retry` policy.
Batch fallback invokes this bounded single-call classifier.

Verification: backend unit suite **218 passed, 39 deselected** (13.10s). Added
mixed transport/parse failure, recovery on the final attempt, terminal failure,
and SDK retry configuration coverage. Full integration invocation started with
explicit disposable localhost DSNs; Docker engine availability is the current
environment blocker. No external paid inference calls or production changes.

Provider behavior reference: https://github.com/anthropics/anthropic-sdk-python#retries
The installed SDK exposes `max_retries`; regression test verifies construction.
