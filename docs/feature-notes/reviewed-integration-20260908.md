# Reviewed feature integration - September 8, 2026

## Compatibility decisions

- Preserve the current academic app shell, reading notes, immutable screening evidence, and temporary PDF processing. No PDF routes, thumbnail hosting, or stored-document cleanup return.
- Preserve tenant filters in single-tenant screening and add the earlier integration defense at both classifier prompt entry points. New retry/feedback records receive tenant foreign keys. Manual digest CLI refuses inactive tenants.
- Use the same language-adjusted threshold for admission and saved evidence; test the interaction at threshold boundaries. Restore the asyncio import required by language enrichment and per-tenant retrieval after the newer PDF refactor removed its earlier use.
- Resolve additive API, storage, schema, and test-fixture conflicts; retain both current-dev and feature behavior.
- HAL, SciELO, J-STAGE, local embeddings, failed-pair capture, language offsets, and offline experiments retain their documented opt-in boundaries. No source activation, model downloads, external delivery, or production data changes were performed.
- The feedback, language display, and paper-action branches also change legacy React components that remain outside the active academic shell. Backend endpoints and those components are included; this merge does not claim the features were ported to the academic UI.
- Policy documents remain unpublished drafts. Their data-handling inventory is updated to the current temporary PDF policy.
