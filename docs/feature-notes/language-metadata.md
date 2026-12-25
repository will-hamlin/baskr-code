# Language-aware papers

Nullable ISO 639-1 language flows from Paper to flagged/archive Postgres rows,
Redis serialization and API output. PubMed and OpenAlex declared metadata is
normalized (including ISO-3, language names and region variants). The shared
screening prefilter detects language offline only when metadata is missing,
with 80 alphabetic characters minimum, a fixed seed and 90% detector confidence.
Detection runs off the event loop. Short/ambiguous/unsupported text stays unknown.

The schema uses the repository's idempotent additive ALTER pattern. Existing
rows remain null; no live database or production indexes were modified. No
threshold adjustment, translation or new source enablement is implied.

Tests cover normalization, deterministic detection, source metadata, Redis and
API propagation, and real Postgres save/archive/schema re-application (CI).
Dependencies pinned: langdetect 1.0.9 and pycountry 24.6.1.

References: https://pypi.org/project/langdetect/ and https://pypi.org/project/pycountry/
