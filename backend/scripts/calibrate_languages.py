"""Offline paired-score audit. Never selects or changes production thresholds.

python -m scripts.calibrate_languages pairs.csv --threshold .35 --output report.json
CSV: language,english_similarity,native_similarity (one paired abstract per row).
"""
import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean


def percentile(values, q):
    ordered = sorted(values)
    i = (len(ordered) - 1) * q
    lo, hi = math.floor(i), math.ceil(i)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (i - lo)


def analyze(rows, threshold=0.35, min_pairs=100):
    if not 0 <= threshold <= 1 or not math.isfinite(threshold):
        raise ValueError("threshold must be finite and in [0, 1]")
    if min_pairs < 1:
        raise ValueError("min_pairs must be positive")
    grouped = defaultdict(list)
    for row in rows:
        language = row["language"].strip().lower()
        if len(language) != 2 or not language.isascii() or not language.isalpha():
            raise ValueError("language must be a two-letter ISO code")
        en, native = float(row["english_similarity"]), float(row["native_similarity"])
        if not all(math.isfinite(x) and -1 <= x <= 1 for x in (en, native)):
            raise ValueError("cosine similarities must be finite and in [-1, 1]")
        grouped[language].append((en, native))
    report = {"threshold": threshold, "minimum_pairs": min_pairs, "languages": {}}
    for language, pairs in sorted(grouped.items()):
        gaps = [en - native for en, native in pairs]
        # A candidate to evaluate, not an automatic recommendation. Bound it to
        # the runtime settings' admissible range; show added flags explicitly.
        candidate = min(0.2, max(0.0, percentile(gaps, 0.9)))
        adjusted = max(0.0, threshold - candidate)
        report["languages"][language] = {
            "pairs": len(pairs), "enough_pairs": len(pairs) >= min_pairs,
            "mean_bias": mean(gaps), "p90_bias": percentile(gaps, .9),
            "english_pass": sum(en >= threshold for en, _ in pairs),
            "native_pass": sum(native >= threshold for _, native in pairs),
            "missed_english_pass": sum(en >= threshold > native for en, native in pairs),
            "candidate_offset_for_evaluation": candidate,
            "remaining_missed_english_pass": sum(en >= threshold and native < adjusted for en, native in pairs),
            "additional_native_pass": sum(adjusted <= native < threshold for _, native in pairs),
            "deployment_ready": False,
            "note": "Paired-score parity does not establish relevance precision; validate on held-out labeled papers and a 2–4 week pilot.",
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--threshold", type=float, default=.35)
    parser.add_argument("--min-pairs", type=int, default=100)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with args.input.open(encoding="utf-8-sig", newline="") as source:
        report = analyze(csv.DictReader(source), args.threshold, args.min_pairs)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote calibration audit for {len(report['languages'])} languages to {args.output}")


if __name__ == "__main__":
    main()
