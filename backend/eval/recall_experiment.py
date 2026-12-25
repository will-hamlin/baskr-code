"""Offline recall diagnostics and a bounded second-review candidate plan."""
import argparse
import json
from pathlib import Path

RECALL_RUBRIC = '''
Recall experiment: examine each stated assumption and open question separately.
A paper may challenge an assumption through a failed replication, boundary
condition, different population, or contrary mechanism, without using the word
contradiction. Identify the specific supplied claim and opposing evidence.
Prefer a flag over BACKGROUND when a concrete, evidence-based relationship to
the supplied context remains plausible but uncertain; state that uncertainty.
Use EXTENDS for a specific new capability, method, or extension of supplied work,
not merely a shared subject. Never invent findings or infer evidence absent from
the supplied paper. A screening label is a review recommendation, not proof.
'''


def analyze(results: dict, max_extra_calls: int, threshold: float = .35) -> dict:
    if max_extra_calls < 0 or not -1 <= threshold <= 1:
        raise ValueError('Invalid budget or similarity threshold')
    variants = []
    for variant in results.get('variants', []):
        predictions = variant['predictions']
        # Selection uses observable predictions only, never gold labels.
        eligible = [(key, row) for key, row in predictions.items()
                    if row.get('pred_label') == 'BACKGROUND' and row.get('survived_stage1')
                    and (row.get('retrospective') or abs(float(row.get('top_similarity', -2))-threshold) <= .05)]
        eligible.sort(key=lambda pair: (not pair[1].get('retrospective', False), float(pair[1]['top_similarity']), pair[0]))
        contradictions = [key for key, row in predictions.items()
                          if row.get('gold_label') == 'CONTRADICTS' and row.get('pred_label') != 'CONTRADICTS']
        missed_flags = [key for key, row in predictions.items()
                        if row.get('gold_label') in ('ANSWERS', 'EXTENDS', 'CONTRADICTS')
                        and (row.get('pred_label') in ('BACKGROUND', None) or not row.get('survived_stage1'))]
        variants.append({'model': variant.get('model'), 'strategy': variant.get('strategy'),
                         'contradiction_mislabels': contradictions, 'missed_flags': missed_flags,
                         'review_candidates': [key for key, _ in eligible[:max_extra_calls]],
                         'eligible_count': len(eligible), 'deferred_count': max(0, len(eligible)-max_extra_calls)})
    return {'production_ready': False, 'api_calls_made': 0, 'variants': variants,
            'limitation': 'A candidate plan does not measure recovered recall or justify production adoption.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('results', type=Path); parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--max-extra-calls', type=int, default=10)
    parser.add_argument('--threshold', type=float, default=.35)
    args = parser.parse_args()
    args.out.write_text(json.dumps(analyze(json.loads(args.results.read_text(encoding='utf-8')),
                                         args.max_extra_calls, args.threshold), indent=2), encoding='utf-8')
