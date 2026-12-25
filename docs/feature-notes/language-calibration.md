# Offline multilingual calibration audit

The CLI consumes
paired English/original-language cosine scores in CSV and reports distributions,
English-pass papers lost in the original language, a bounded p90 offset candidate,
remaining losses and extra native-language passes. It never changes settings.
Minimum sample counts and a mandatory `deployment_ready=false` prevent confusing
small-sample parity with measured classification quality.

Run from backend:
`python -m scripts.calibrate_languages pairs.csv --output report.json`

Inputs: `language,english_similarity,native_similarity`. Keep the same embedding
model, dimensions and context corpus for both members of a pair. Collect
independent human relevance labels and hold out evaluation papers before changing
thresholds.

Saved checkpoint: tool and CLI tests complete; the specified 2–4 week live pilot,
new Spanish/Portuguese/Japanese labeled data, and provider permissions remain
external prerequisites. No pilot or quality improvement is claimed.
