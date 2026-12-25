import pytest

from app.languages import detect_language, enrich_language, normalize_language
from app.models import Paper, Source, FlaggedPaper, Label
from app.pipeline.sources import OpenAlexSource, PubMedSource
from app.storage.redis_client import hash_to_model, model_to_hash


@pytest.mark.parametrize("raw,expected", [
    ("eng", "en"), ("fre", "fr"), ("fra", "fr"), ("pt-BR", "pt"),
    ("zh_CN", "zh"), ("Japanese", "ja"), ("und", None),
    ("garbage", None), (None, None), ([], None),
])
def test_normalize(raw, expected):
    assert normalize_language(raw) == expected


def test_detection_is_conservative_and_repeatable():
    assert detect_language("RNA seq") is None
    text = ("Cette recherche présente les résultats de notre étude sur les cellules "
            "et les mécanismes biologiques qui expliquent la réponse du système immunitaire.")
    assert [detect_language(text) for _ in range(3)] == ["fr"] * 3


def test_declared_metadata_wins():
    paper = Paper(title="English title", source=Source.OPENALEX, language="jpn")
    enrich_language(paper)
    assert paper.language == "ja"


def test_source_metadata_and_legacy_hash_roundtrip():
    paper = OpenAlexSource.parse({"results": [{"title": "T", "language": "pt"}]})[0]
    fp = FlaggedPaper(**paper.model_dump(), label=Label.EXTENDS, reason="r")
    assert hash_to_model(FlaggedPaper, model_to_hash(fp)).language == "pt"
    xml = "<PubmedArticleSet><PubmedArticle><Article><ArticleTitle>T</ArticleTitle><Language>fre</Language></Article></PubmedArticle></PubmedArticleSet>"
    assert PubMedSource.parse(xml)[0].language == "fr"


@pytest.mark.integration
async def test_language_survives_durable_save_archive_and_schema_rerun(durable_db):
    from app.storage import db
    paper = FlaggedPaper(title="T", source=Source.ARXIV, language="fr", label=Label.ANSWERS, reason="r")
    await db.save_flagged(paper)
    assert (await db.get_flagged("default", paper.id)).language == "fr"
    await db.save_to_archive("default", paper.id)
    await db.init_db()
    assert (await db.get_archived("default", paper.id)).language == "fr"


async def test_language_visible_in_tenant_api(fake_redis):
    import httpx
    from app.main import app
    from app.storage import store
    paper = FlaggedPaper(title="T", source=Source.ARXIV, language="es", label=Label.ANSWERS, reason="r")
    await store.save_flagged(paper)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        response = await client.get("/api/papers/flagged")
    assert response.status_code == 200
    assert response.json()["items"][0]["language"] == "es"
