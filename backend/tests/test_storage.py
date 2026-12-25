import pytest

from app.models import ContextItem, ContextType, FlaggedPaper, Label, Paper, Settings, Source
from app.storage import redis_client as rc


def _flagged(title="P", doi="10.1/x", label=Label.ANSWERS):
    p = Paper(title=title, source=Source.ARXIV, doi=doi, abstract="abstract text")
    return FlaggedPaper(**p.model_dump(), label=label, reason="relevant")


async def test_hash_roundtrip_preserves_fields(fake_redis):
    fp = _flagged()
    await rc.save_flagged(fp)
    got = await rc.get_flagged(fp.id)
    assert got is not None
    assert got.id == fp.id
    assert got.title == "P"
    assert got.label is Label.ANSWERS
    assert got.source is Source.ARXIV
    assert got.reviewed is False


async def test_seen_dois_dedup(fake_redis):
    assert await rc.mark_seen("10.1/abc") is True
    assert await rc.mark_seen("10.1/abc") is False
    assert await rc.is_seen("10.1/abc") is True
    assert await rc.is_seen("10.1/other") is False


async def test_flagged_queue_newest_first(fake_redis):
    a = _flagged(title="old", doi="10.1/a")
    b = _flagged(title="new", doi="10.1/b")
    a.flagged_at = a.flagged_at.replace(year=2020)
    await rc.save_flagged(a)
    await rc.save_flagged(b)
    feed = await rc.list_flagged()
    assert [p.title for p in feed] == ["new", "old"]
    assert await rc.count_flagged() == 2


async def test_save_to_archive(fake_redis):
    fp = _flagged()
    await rc.save_flagged(fp)
    assert await rc.save_to_archive(fp.id) is True
    archive = await rc.list_archive()
    assert len(archive) == 1 and archive[0].id == fp.id


async def test_archive_missing_paper(fake_redis):
    assert await rc.save_to_archive("nope") is False


async def test_context_crud(fake_redis):
    item = ContextItem(text="we study protein folding", type=ContextType.QUESTION)
    await rc.add_context(item)
    items = await rc.list_context()
    assert len(items) == 1 and items[0].type is ContextType.QUESTION
    assert await rc.delete_context(item.id) is True
    assert await rc.list_context() == []


async def test_settings_seed_and_update(fake_redis):
    s = await rc.get_settings()  # seeds from config
    assert s.vector_threshold == 0.35
    s.vector_threshold = 0.5
    await rc.put_settings(s)
    again = await rc.get_settings()
    assert again.vector_threshold == 0.5


async def test_metrics_counters(fake_redis):
    await rc.incr_metric("papers_scanned", 3)
    await rc.incr_metric("papers_flagged")
    await rc.incr_label("ANSWERS")
    await rc.incr_label("ANSWERS")
    await rc.incr_source("arxiv")
    m = await rc.get_metrics()
    assert m.papers_scanned == 3
    assert m.papers_flagged == 1
    assert m.by_label == {"ANSWERS": 2}
    assert m.by_source == {"arxiv": 1}


async def test_embedding_cache(fake_redis):
    assert await rc.get_cached_embedding("h1") is None
    await rc.set_cached_embedding("h1", [0.1, 0.2, 0.3])
    # Stored as float32 (base64-packed), so compare approximately.
    assert await rc.get_cached_embedding("h1") == pytest.approx([0.1, 0.2, 0.3])


async def test_embedding_cache_reads_legacy_json(fake_redis):
    # Entries written before the float32 migration are plain JSON arrays.
    await fake_redis.set(rc.K_EMB.format(hash="legacy"), "[0.5, -0.25, 0.125]")
    assert await rc.get_cached_embedding("legacy") == [0.5, -0.25, 0.125]


async def test_last_run_roundtrip(fake_redis):
    assert await rc.get_last_run() is None
    await rc.set_last_run()
    assert await rc.get_last_run() is not None
