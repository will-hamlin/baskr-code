from datetime import datetime

from app.models import (
    ContextItem,
    ContextType,
    FlaggedPaper,
    Label,
    Metrics,
    Paper,
    Settings,
    Source,
)


def test_paper_defaults_and_id():
    p = Paper(title="A study", source=Source.ARXIV)
    assert len(p.id) == 32
    assert p.authors == []
    assert p.abstract is None


def test_dedup_key_prefers_doi_normalized():
    p = Paper(title="X", source=Source.PUBMED, doi="10.1234/AbC.42 ")
    assert p.dedup_key() == "10.1234/abc.42"


def test_dedup_key_falls_back_to_title_hash():
    a = Paper(title="Same Title", source=Source.ARXIV)
    b = Paper(title="  same title  ", source=Source.BIORXIV)
    assert a.dedup_key() == b.dedup_key()
    assert a.dedup_key().startswith("title:")


def test_flagged_paper_extends_paper():
    p = Paper(title="X", source=Source.ARXIV, doi="10.1/x")
    fp = FlaggedPaper(**p.model_dump(), label=Label.EXTENDS, reason="builds on context")
    assert fp.doi == "10.1/x"
    assert fp.label is Label.EXTENDS
    assert fp.reviewed is False
    assert isinstance(fp.flagged_at, datetime)


def test_context_item_default_type():
    c = ContextItem(text="we assume X")
    assert c.type is ContextType.NOTE
    assert len(c.id) == 32


def test_settings_defaults():
    s = Settings()
    assert s.vector_threshold == 0.35
    assert s.poll_interval_seconds == 3600
    assert set(s.sources_enabled) == set(Source) - {Source.HAL, Source.SCIELO, Source.JSTAGE}
    assert set(s.label_filter) == set(Label)


def test_metrics_defaults():
    m = Metrics()
    assert m.papers_scanned == 0
    assert m.by_label == {}
    assert m.last_run is None
