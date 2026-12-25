import pytest

from app.config import ALL_SOURCES, Config


def test_sources_enabled_from_csv_string():
    c = Config(sources_enabled="arxiv, pubmed")
    assert c.sources_enabled == ["arxiv", "pubmed"]


def test_sources_enabled_from_list():
    c = Config(sources_enabled=["biorxiv"])
    assert c.sources_enabled == ["biorxiv"]


def test_invalid_source_rejected():
    with pytest.raises(ValueError):
        Config(sources_enabled="arxiv,notreal")


def test_arxiv_categories_from_csv_string():
    c = Config(arxiv_categories="cs.LG, cs.AI")
    assert c.arxiv_categories == ["cs.LG", "cs.AI"]


def test_arxiv_categories_default():
    # _env_file=None ignores any ambient .env so we assert the code default.
    c = Config(_env_file=None)
    assert c.arxiv_categories == ["q-bio", "cs.LG"]


def test_defaults():
    # _env_file=None ignores any ambient .env so we assert the code default.
    c = Config(_env_file=None)
    assert c.embedding_dims == 1536
    # classify() uses Haiku (Batch API); the Sonnet model stays for the
    # quality-sensitive auxiliary calls (PDF extraction, abstract summary).
    assert c.classify_model == "claude-haiku-4-5"
    assert c.classification_model == "claude-sonnet-4-6"
    assert c.vector_threshold == 0.35
    # Defaults to all sources except ChemRxiv (Cloudflare-blocked).
    assert "chemrxiv" not in c.sources_enabled
    assert len(c.sources_enabled) == len(ALL_SOURCES) - 4
