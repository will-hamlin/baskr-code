"""
Auto-question surface (discovery-ranking step 2).

When a tenant's context changes, synthesize a few OPEN QUESTIONS from their real
(user-authored) context and store them as ``auto_generated`` ContextItems of type
``question``. They flow into the shared context vector index on rebuild, so
screening matches incoming papers against the problems a lab implies — not just
its topics. An internal study found this lifts breakthrough-vs-routine
separation at zero user effort.

Bounded + idempotent: each refresh REPLACES the tenant's prior auto-questions
(``delete_auto_context``), so the machine-made set never grows unbounded and never
feeds on itself (generation ignores auto_generated items). Best-effort: a failure
never affects the triggering request (see ``run_safe``).
"""
from __future__ import annotations

import logging

from .. import llm, vector_store
from ..config import get_config
from ..models import ContextItem, ContextType
from ..quotas import reserve
from ..storage import store

logger = logging.getLogger("baskr.questions")


async def refresh_questions(tenant_id: str) -> list[ContextItem]:
    """Regenerate one tenant's auto-question surface. Returns the new items.

    Loads the tenant's context, synthesizes open questions from the user-authored
    part, replaces the prior auto-generated items, and rebuilds the shared context
    index so the new questions are searchable. Returns [] if there's nothing to
    generate from or the model yields nothing.
    """
    cfg = get_config()
    if await store.erasure_requested(tenant_id):
        return []
    corpus = await store.list_context(tenant_id)
    await reserve(tenant_id, "question_refreshes")
    questions = await llm.generate_questions(corpus, n=cfg.auto_questions_count)
    if not questions:
        return []

    new_items = [
        ContextItem(
            tenant_id=tenant_id,
            type=ContextType.QUESTION,
            text=q,
            auto_generated=True,
        )
        for q in questions
    ]
    await store.replace_auto_context(tenant_id, new_items)

    # Rebuild the shared context index from the durable store so the new
    # questions (and the removal of the old ones) take effect.
    await vector_store.build_context_index(await store.list_all_context())
    logger.info("refreshed %d auto-questions for tenant %s", len(new_items), tenant_id)
    return new_items


async def run_safe(tenant_id: str) -> None:
    """Fire-and-forget wrapper for background execution — swallows everything.

    Used by the add-context handlers (via FastAPI BackgroundTasks) so a failure in
    the enhancement can never surface as a request error or crash the worker.
    """
    try:
        await refresh_questions(tenant_id)
    except Exception:  # noqa: BLE001 — background task must never propagate
        logger.warning("auto-question refresh failed for %s", tenant_id)
