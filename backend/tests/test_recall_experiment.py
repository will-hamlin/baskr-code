import pytest
from eval.recall_experiment import analyze


def result():
    return {'variants': [{'model': 'test', 'strategy': 'full', 'predictions': {
        'a': {'pred_label': 'BACKGROUND', 'gold_label': 'CONTRADICTS', 'survived_stage1': True, 'top_similarity': .36},
        'b': {'pred_label': 'BACKGROUND', 'gold_label': 'BACKGROUND', 'survived_stage1': True, 'top_similarity': .37},
        'c': {'pred_label': 'ANSWERS', 'gold_label': 'CONTRADICTS', 'survived_stage1': True, 'top_similarity': .7},
        'd': {'pred_label': None, 'gold_label': 'ANSWERS', 'survived_stage1': True, 'top_similarity': .5},
    }}]}


def test_second_review_selection_does_not_peek_at_gold():
    data = result()
    before = analyze(data, 1)['variants'][0]
    data['variants'][0]['predictions']['a']['gold_label'] = 'BACKGROUND'
    after = analyze(data, 1)['variants'][0]
    assert before['review_candidates'] == after['review_candidates'] == ['a']
    assert before['contradiction_mislabels'] == ['a', 'c']
    assert before['missed_flags'] == ['a', 'd']
    assert before['deferred_count'] == 1


def test_zero_budget_and_invalid_budget():
    assert analyze(result(), 0)['variants'][0]['review_candidates'] == []
    with pytest.raises(ValueError):
        analyze(result(), -1)
