from app import llm
from app.models import ContextItem
from tests.test_llm import _paper, _use


async def test_shared_matches_do_not_leak_another_corpus_in_single_or_batch():
    own = ContextItem(tenant_id='a', text='OWN RESEARCH')
    foreign = ContextItem(tenant_id='b', text='FOREIGN SECRET')
    client = _use(['{"label":"ANSWERS","reason":"r"}'], batch_replies={'p0': '{"label":"ANSWERS","reason":"r"}'})
    try:
        await llm.classify(_paper(), [own], matched_context=[foreign, own])
        assert 'FOREIGN SECRET' not in str(client.calls)
        await llm.classify_batch([(_paper(), 'a', [own], [foreign, own])])
        assert 'FOREIGN SECRET' not in str(client.batch_requests)
        assert 'OWN RESEARCH' in str(client.batch_requests)
    finally:
        llm.set_client(None)
