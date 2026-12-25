import pytest

from app import llm
from app.models import Settings, TenantSettings, Paper, Source
from app.pipeline.screener import TickContext


def test_offsets_preserve_tenant_base_and_unknown_default():
    tick = TickContext(Settings(language_threshold_offsets={"fra": 0.02}),
                       tenant_settings={"strict": TenantSettings(vector_threshold=0.6)})
    assert tick.threshold("default", "fr") == pytest.approx(0.33)
    assert tick.threshold("strict", "fr") == pytest.approx(0.58)
    assert tick.threshold("default", None) == 0.35
    assert tick.threshold("default", "en") == 0.35
    assert TickContext(Settings()).threshold("default", "fr") == 0.35


@pytest.mark.parametrize("offsets", [{"fr": float("nan")}, {"fr": 0.3}, {"zz": 0.01}, {"fr": 0.01, "fra": 0.02}])
def test_bad_offsets_rejected(offsets):
    with pytest.raises(ValueError):
        Settings(language_threshold_offsets=offsets)


def test_prompt_keeps_original_text_and_requests_english():
    paper = Paper(title="Étude des cellules", abstract="Résultats originaux.", language="fr", source=Source.OPENALEX)
    prompt = llm._build_classify_user(paper)
    assert "Language: fr" in prompt and "Résultats originaux." in prompt
    assert "reason and keyword in English" in llm._CLASSIFY_SYSTEM


@pytest.mark.integration
async def test_offsets_persist_with_settings(durable_db):
    from app.storage import db
    await db.put_settings(Settings(language_threshold_offsets={"fr": 0.02}))
    assert (await db.get_settings()).language_threshold_offsets == {"fr": 0.02}
