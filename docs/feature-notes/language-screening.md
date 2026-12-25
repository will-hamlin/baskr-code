# Calibrated multilingual screening

Settings accepts `language_threshold_offsets`, e.g. `{"fr": 0.02}`. Stage 1
uses `clamp(tenant_base_threshold - offset, 0, 1)`. Unknown/unconfigured languages
use zero offset; the shipped map is empty. Codes normalize to ISO-1; nonfinite,
out-of-range (+/-0.2) and duplicate normalized entries fail validation. The
same prefilter serves forward ingestion and tenant backfill. Stage 0 retains
its independent title threshold, pending title-specific calibration.

Both batch and synchronous classification include the language and original
abstract, requesting English explanations and keywords. No translation cost
is added. DOI-first dedup remains shared. Tests cover thresholds, tenant
inheritance, validation, prompts and real Postgres settings persistence.

No calibration claim: a weeks-long pilot and labeled quality evaluation remain
necessary before choosing production offsets or enabling more sources.
