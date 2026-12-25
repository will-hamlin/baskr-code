from dataclasses import dataclass

import pytest

from app import config, llm
from app.models import ContextItem, ContextType, Label, Paper, Source


@dataclass
class _Block:
    text: str


@dataclass
class _Msg:
    content: list


# Sentinel: mark a batch entry as a non-"succeeded" (errored/expired) result.
_ERRORED = object()
_EXPIRED = object()
_CANCELED = object()


@dataclass
class _Result:
    type: str
    message: _Msg | None = None


@dataclass
class _Entry:
    custom_id: str
    result: _Result


@dataclass
class _Batch:
    id: str
    processing_status: str


class FakeMessages:
    def __init__(self, parent):
        self.parent = parent
        self.batches = FakeBatches(parent)

    async def create(self, model, max_tokens, system, messages):
        self.parent.calls.append(
            {"model": model, "system": system, "messages": messages}
        )
        reply = self.parent.replies[self.parent.i]
        self.parent.i += 1
        return _Msg(content=[_Block(text=reply)])


class FakeBatches:
    def __init__(self, parent):
        self.parent = parent

    async def create(self, *, requests):
        self.parent.batch_requests = list(requests)
        return _Batch(id="batch-1", processing_status="submitted")

    async def retrieve(self, batch_id):
        seq = self.parent.batch_statuses
        # Pop until one remains, then hold on the final status.
        status = seq.pop(0) if len(seq) > 1 else seq[0]
        return _Batch(id=batch_id, processing_status=status)

    async def results(self, batch_id):
        # Emit in REVERSE insertion order to prove the caller keys by custom_id,
        # not by position.
        entries = []
        for cid, reply in reversed(list(self.parent.batch_replies.items())):
            if reply is _CANCELED:
                entries.append(_Entry(cid, _Result(type="canceled")))
            elif reply is _EXPIRED:
                entries.append(_Entry(cid, _Result(type="expired")))
            elif reply is _ERRORED:
                entries.append(_Entry(cid, _Result(type="errored")))
            else:
                entries.append(
                    _Entry(
                        cid,
                        _Result(
                            type="succeeded", message=_Msg(content=[_Block(text=reply)])
                        ),
                    )
                )

        async def _gen():
            for entry in entries:
                yield entry

        return _gen()


class FakeAnthropic:
    def __init__(self, replies=None, *, batch_replies=None, batch_statuses=None):
        self.replies = replies or []
        self.i = 0
        self.calls = []
        self.batch_requests = None
        self.batch_replies = batch_replies or {}
        self.batch_statuses = list(batch_statuses or ["ended"])
        self.messages = FakeMessages(self)


def _use(replies=None, **kw):
    client = FakeAnthropic(replies, **kw)
    llm.set_client(client)
    return client


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    llm.set_client(None)
    config.get_config.cache_clear()


def _paper(title="T"):
    return Paper(title=title, source=Source.ARXIV, abstract="we study X")


def _ctx():
    return [ContextItem(text="does X cause Y?", type=ContextType.QUESTION)]


# --- classify() (single-call path) ------------------------------------------


async def test_classify_clean_json():
    _use([
        '{"label": "ANSWERS", "reason": "It directly answers the question.", '
        '"keyword": "X-Y causation", "breakthrough_potential": 88}'
    ])
    label, reason, keyword, score = await llm.classify(_paper(), _ctx())
    assert label is Label.ANSWERS
    assert reason.startswith("It directly")
    assert keyword == "X-Y causation"
    assert score == 88


async def test_classify_strips_code_fences():
    _use(['```json\n{"label": "EXTENDS", "reason": "Builds on it.", "keyword": "k"}\n```'])
    label, reason, _, _ = await llm.classify(_paper(), _ctx())
    assert label is Label.EXTENDS


async def test_classify_tolerates_surrounding_prose():
    _use([
        'Sure! {"label": "CONTRADICTS", "reason": "Challenges the assumption.", '
        '"keyword": "k"} done'
    ])
    label, _, _, _ = await llm.classify(_paper(), _ctx())
    assert label is Label.CONTRADICTS


async def test_classify_retries_then_succeeds():
    client = _use([
        "not json at all",
        '{"label": "BACKGROUND", "reason": "Related.", "keyword": "k"}',
    ])
    label, _, _, _ = await llm.classify(_paper(), _ctx())
    assert label is Label.BACKGROUND
    assert client.i == 2  # one retry consumed


async def test_classify_raises_after_exhausting_retries():
    _use(["nope", "still nope", "garbage"])
    with pytest.raises(ValueError):
        await llm.classify(_paper(), _ctx())


async def test_classify_missing_keyword_still_succeeds():
    """keyword is best-effort — a reply that omits it still yields a usable
    classification instead of burning a retry."""
    _use(['{"label": "ANSWERS", "reason": "r"}'])
    label, reason, keyword, score = await llm.classify(_paper(), _ctx())
    assert label is Label.ANSWERS
    assert keyword == ""
    assert score is None  # best-effort: omitted score parses as None


async def test_classify_uses_haiku_and_cached_system():
    client = _use(['{"label": "ANSWERS", "reason": "r", "keyword": "k"}'])
    await llm.classify(_paper(), _ctx())
    call = client.calls[0]
    # Stage-2 classification runs on the Haiku model, not Sonnet.
    assert call["model"] == "claude-haiku-4-5"
    # System is a block-list with cache_control on the last (corpus) block.
    assert isinstance(call["system"], list)
    assert call["system"][-1]["cache_control"] == {"type": "ephemeral"}


# --- system/user prompt assembly --------------------------------------------


def test_build_classify_system_caches_both_blocks():
    blocks = llm._build_classify_system(_ctx())
    assert len(blocks) == 2
    # Two cache breakpoints: the rubric (shared across ALL tenants' requests)
    # and the tenant corpus (shared across that tenant's papers).
    assert "screening assistant" in blocks[0]["text"].lower()
    assert blocks[0]["cache_control"] == {"type": "ephemeral"}
    assert blocks[1]["cache_control"] == {"type": "ephemeral"}
    assert "does X cause Y?" in blocks[1]["text"]


def test_build_classify_system_empty_corpus():
    blocks = llm._build_classify_system([])
    assert "(none provided)" in blocks[1]["text"]
    assert blocks[1]["cache_control"] == {"type": "ephemeral"}


def test_build_classify_user_has_title_and_abstract():
    user = llm._build_classify_user(_paper())
    assert "Title: T" in user
    assert "Abstract: we study X" in user
    assert "Classify" in user
    assert "NEAREST-MATCHED CONTEXT" not in user


def test_build_classify_user_includes_matched_context():
    user = llm._build_classify_user(_paper(), _ctx())
    assert "NEAREST-MATCHED CONTEXT" in user
    assert "does X cause Y?" in user


# --- classify_batch() -------------------------------------------------------


async def test_classify_batch_empty_returns_empty():
    _use()
    assert await llm.classify_batch([]) == {}


async def test_classify_batch_keys_by_custom_id():
    p1, p2 = _paper("First"), _paper("Second")
    client = _use(
        batch_replies={
            "p0": '{"label": "ANSWERS", "reason": "a1", "keyword": "k1"}',
            "p1": '{"label": "EXTENDS", "reason": "a2", "keyword": "k2"}',
        }
    )
    out = await llm.classify_batch(
        [(p1, "lab-a", _ctx(), _ctx()), (p2, "lab-b", _ctx(), _ctx())]
    )
    # Results emitted reversed; keying by custom_id still lines up, and the
    # returned map is keyed (paper_id, tenant_id).
    assert out[(p1.id, "lab-a")] == (Label.ANSWERS, "a1", "k1", None)
    assert out[(p2.id, "lab-b")] == (Label.EXTENDS, "a2", "k2", None)
    # One request per (paper, tenant) pair with opaque index custom_ids.
    assert {r["custom_id"] for r in client.batch_requests} == {"p0", "p1"}
    # Each request carries the Haiku model + cached system block-list.
    req0 = client.batch_requests[0]["params"]
    assert req0["model"] == "claude-haiku-4-5"
    assert req0["system"][-1]["cache_control"] == {"type": "ephemeral"}


async def test_classify_batch_same_paper_two_tenants():
    p = _paper()
    _use(
        batch_replies={
            "p0": '{"label": "ANSWERS", "reason": "for a"}',
            "p1": '{"label": "CONTRADICTS", "reason": "for b"}',
        }
    )
    out = await llm.classify_batch(
        [(p, "lab-a", _ctx(), _ctx()), (p, "lab-b", _ctx(), _ctx())]
    )
    # The same paper resolves independently per tenant.
    assert out[(p.id, "lab-a")] == (Label.ANSWERS, "for a", "", None)
    assert out[(p.id, "lab-b")] == (Label.CONTRADICTS, "for b", "", None)


async def test_classify_batch_parse_failure_falls_back_to_sync():
    p1, p2 = _paper("First"), _paper("Second")
    # p1's batch result is garbage → synchronous classify() fallback rescues it.
    client = _use(
        ['{"label": "CONTRADICTS", "reason": "rescued", "keyword": "k"}'],
        batch_replies={
            "p0": "not json",
            "p1": '{"label": "ANSWERS", "reason": "ok", "keyword": "k2"}',
        },
    )
    out = await llm.classify_batch(
        [(p1, "t", _ctx(), _ctx()), (p2, "t", _ctx(), _ctx())]
    )
    assert out[(p1.id, "t")] == (Label.CONTRADICTS, "rescued", "k", None)
    assert out[(p2.id, "t")] == (Label.ANSWERS, "ok", "k2", None)
    # The fallback made exactly one synchronous messages.create call.
    assert client.i == 1


async def test_classify_batch_errored_entry_falls_back():
    p1 = _paper()
    client = _use(
        ['{"label": "BACKGROUND", "reason": "recovered", "keyword": "k"}'],
        batch_replies={"p0": _ERRORED},
    )
    out = await llm.classify_batch([(p1, "t", _ctx(), _ctx())])
    assert out[(p1.id, "t")] == (Label.BACKGROUND, "recovered", "k", None)
    assert client.i == 1


async def test_classify_batch_unrecoverable_parse_failure_omitted():
    p1 = _paper()
    # Batch garbage AND the sync fallback also can't parse → pair omitted.
    _use(
        ["still not json", "nope", "garbage"],
        batch_replies={"p0": "not json"},
    )
    out = await llm.classify_batch([(p1, "t", _ctx(), _ctx())])
    assert (p1.id, "t") not in out


async def test_classify_batch_polls_until_ended(monkeypatch):
    p1 = _paper()
    slept = []

    async def _fake_sleep(secs):
        slept.append(secs)

    monkeypatch.setattr(llm.asyncio, "sleep", _fake_sleep)
    _use(
        batch_replies={"p0": '{"label": "ANSWERS", "reason": "ok", "keyword": "k"}'},
        batch_statuses=["in_progress", "ended"],
    )
    out = await llm.classify_batch([(p1, "t", _ctx(), _ctx())])
    assert out[(p1.id, "t")] == (Label.ANSWERS, "ok", "k", None)
    assert slept  # slept once between the in_progress and ended polls


async def test_classify_batch_timeout_raises(monkeypatch):
    p1 = _paper()
    monkeypatch.setenv("BATCH_POLL_TIMEOUT_SECONDS", "0")
    config.get_config.cache_clear()
    _use(
        batch_replies={"p0": '{"label": "ANSWERS", "reason": "ok", "keyword": "k"}'},
        batch_statuses=["in_progress"],
    )
    with pytest.raises(llm.BatchTimeout):
        await llm.classify_batch([(p1, "t", _ctx(), _ctx())])


# --- extract_context_from_pdf() ---------------------------------------------


async def test_extract_context_filters_and_coerces():
    _use([
        '[{"type":"question","text":"Q1"},'
        '{"type":"weird","text":"note text"},'
        '{"type":"finding","text":""},'
        '{"type":"method","text":"M1"}]'
    ])
    items = await llm.extract_context_from_pdf("some pdf text")
    assert items == [
        {"type": "question", "text": "Q1"},
        {"type": "note", "text": "note text"},
        {"type": "method", "text": "M1"},
    ]


async def test_extract_context_non_array_raises():
    _use(['{"type":"question","text":"Q1"}'])
    with pytest.raises(ValueError):
        await llm.extract_context_from_pdf("x")


async def test_extract_uses_sonnet_model():
    client = _use(['[{"type":"question","text":"Q1"}]'])
    await llm.extract_context_from_pdf("x")
    # Auxiliary extraction stays on the Sonnet classification_model.
    assert client.calls[0]["model"] == "claude-sonnet-4-6"


# --- generate_questions() ---------------------------------------------------


async def test_generate_questions_parses_array():
    _use(['["How can we do X without Y?", "What causes Z?"]'])
    ctx = [ContextItem(text="we study X", type=ContextType.NOTE)]
    qs = await llm.generate_questions(ctx, n=4)
    assert qs == ["How can we do X without Y?", "What causes Z?"]


async def test_generate_questions_uses_haiku():
    client = _use(['["Q1?"]'])
    await llm.generate_questions([ContextItem(text="c", type=ContextType.NOTE)])
    assert client.calls[0]["model"] == "claude-haiku-4-5"


async def test_generate_questions_ignores_auto_generated_and_empty():
    # A corpus of only auto-generated items has no real seed → no LLM call, [].
    client = _use(['["should not be used"]'])
    ctx = [ContextItem(text="prior auto q", type=ContextType.QUESTION, auto_generated=True)]
    qs = await llm.generate_questions(ctx)
    assert qs == []
    assert client.calls == []


async def test_generate_questions_caps_and_swallows_bad_json():
    _use(["not json at all"])
    qs = await llm.generate_questions([ContextItem(text="c", type=ContextType.NOTE)])
    assert qs == []  # best-effort: parse failure yields no questions, no raise


@pytest.fixture
async def pending_submission(fake_redis, monkeypatch):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    from app.pipeline import ingestion_loop as loop, screener
    from app.storage import store

    monkeypatch.setenv("BATCH_POLL_TIMEOUT_SECONDS", "0")
    config.get_config.cache_clear()
    # A tick with no research context is skipped, so give the tenant one item.
    await store.add_context(ContextItem(text="Research", tenant_id="default"))
    papers = [Paper(title=f"paper {i}", source=Source.ARXIV, abstract="abstract")
              for i in range(2)]
    source = SimpleNamespace(fetch=AsyncMock(return_value=papers))
    monkeypatch.setattr(loop.sources, "build_source", lambda *args: source)

    async def prefilter(paper, tick):
        return screener.PendingClassification(paper, [("default", .88)], .88)

    monkeypatch.setattr(screener, "screen_prefilter", prefilter)
    monkeypatch.setattr(screener.vector_store, "upsert_paper", AsyncMock())
    client = _use(batch_statuses=["in_progress"], batch_replies={
        f"p{i}": '{"label":"ANSWERS","reason":"match","keyword":"topic"}' for i in range(2)
    })
    return loop, store, papers, client


async def test_timeout_restart_and_replay(pending_submission, fake_db, monkeypatch):
    from unittest.mock import Mock
    loop, store, papers, client = pending_submission
    await loop.run_once()
    assert len(await store.pending_batches()) == 1
    monkeypatch.setattr(client.messages.batches, "create", Mock(side_effect=AssertionError))
    await loop.run_once()
    client.messages.batches.create.assert_not_called()
    client.batch_statuses = ["ended"]
    original = loop._finalize_one

    async def crash(pc, labels, tick, counts=None):
        if pc.paper.id == papers[1].id:
            raise RuntimeError("simulated interruption")
        return await original(pc, labels, tick, counts)

    with monkeypatch.context() as local:
        local.setattr(loop, "_finalize_one", crash)
        with pytest.raises(RuntimeError, match="interruption"):
            await loop.reconcile_batches()
    assert len(await store.pending_batches()) == 1
    assert not fake_db.flagged
    scheduler = loop.IngestionScheduler()
    monkeypatch.setattr(scheduler.scheduler, "start", Mock())
    await scheduler.start(run_immediately=False)
    assert await store.count_flagged("default") == 2
    assert await store.set_training_feedback("default", papers[0].id, "saved")
    await loop.reconcile_batches()
    assert fake_db.training_log[papers[0].id, "default"]["feedback"] == "saved"
    assert await store.get_tenant_metrics("default") == {"screened": 2, "flagged": 2}


@pytest.mark.parametrize("failure", ["missing", "stuck", "expired", "canceled", "partial"])
async def test_reconcile_terminal_failures(pending_submission, fake_db, monkeypatch, failure):
    from datetime import timedelta
    from unittest.mock import AsyncMock
    import httpx
    from anthropic import NotFoundError

    loop, store, papers, client = pending_submission
    await loop.run_once()
    if failure == "missing":
        response = httpx.Response(404, request=httpx.Request("GET", "https://example.invalid"))
        monkeypatch.setattr(client.messages.batches, "retrieve",
                            AsyncMock(side_effect=NotFoundError("missing", response=response, body=None)))
    elif failure == "stuck":
        fake_db.batches["batch-1"]["submitted_at"] -= timedelta(hours=26)
    else:
        client.batch_statuses = ["ended"]
        client.batch_replies["p1"] = _ERRORED if failure == "partial" else _EXPIRED
        if failure == "canceled":
            client.batch_replies = dict.fromkeys(["p0", "p1"], _CANCELED)
        if failure == "expired":
            client.batch_replies["p0"] = _EXPIRED
        monkeypatch.setattr(llm, "classify", AsyncMock(side_effect=ValueError))
    await loop.reconcile_batches()
    assert not await store.pending_batches()
    assert (await store.get_tenant_metrics("default"))["errors"] == (1 if failure == "partial" else 2)
    assert await store.is_seen(papers[0].dedup_key()) == (failure == "partial")
    assert not await store.is_seen(papers[1].dedup_key())

@pytest.mark.parametrize("late", [True, False])
async def test_batch_tick_counts(pending_submission, late):
    from app.observations import read

    loop, store, papers, client = pending_submission
    client.batch_replies["p1"] = '{"label":"BACKGROUND","reason":"background","keyword":"topic"}'
    if late:
        await loop.run_once()
        counts = await read("tenant:default")
        assert counts["pending"] == 2
        assert counts["classified"] == 0
    client.batch_statuses = ["ended"]
    await loop.run_once()
    counts = await read("tenant:default")
    assert [counts[k] for k in ("pending", "classified", "flagged", "discarded")] == [0, 2, 1, 1]
    await loop.run_once()
    assert (await read("tenant:default"))["classified"] == 0
    assert await store.get_tenant_metrics("default") == {"screened": 2, "flagged": 1, "discarded_llm": 1}

@pytest.mark.parametrize("reason", [None, "", "  ", {}, []])
def test_reason_must_contain_text(reason):
    import json
    with pytest.raises(ValueError):
        llm._parse_classification(json.dumps({"label": "ANSWERS", "reason": reason}))


async def test_duplicate_result_uses_one_fallback(monkeypatch):
    paper = _paper()
    client = _use(['{"label":"ANSWERS","reason":"fallback"}'])

    async def duplicate_results(batch_id):
        async def entries():
            for cid in ["unknown", "p0", "p0", "p0"]:
                yield _Entry(cid, _Result("succeeded", _Msg([_Block('{"label":"BACKGROUND","reason":"ambiguous"}')])))
        return entries()

    monkeypatch.setattr(client.messages.batches, "results", duplicate_results)
    results = await llm.classify_batch([(paper, "t", _ctx(), _ctx())])
    assert results[(paper.id, "t")][:2] == (Label.ANSWERS, "fallback")
    assert client.i == 1
