# Recall rubric and bounded second-review experiment

eval/run_eval.py now accepts --rubric baseline|recall and writes
the variant into result metadata. The recall draft explicitly examines boundary
conditions, failed replication and methodological contradictions; uncertainty
must remain visible, and evidence cannot be invented. **Production prompts are
unchanged.** Run --estimate first; only that flag is fully offline.

`python -m eval.recall_experiment results.json --max-extra-calls 10 --out review.json`
extracts contradiction mislabels, missed flags, and a budgeted BACKGROUND review
candidate list near the Stage-1 threshold or marked retrospective. Selection
uses predicted/observable fields only; gold labels are diagnostic. It does not
make a second model call, claim recovered recall, or deploy an automatic net.

Offline prompt-cost
estimation was run on the bundled synthetic set; its hardcoded July pricing
table is only an estimate. No paid evaluation or real API call was made.

Checkpoint: paired labeled evaluation, contradiction-case review, bounded real
second-pass experiments and live A/B feed ordering require further evidence.
Optional novelty/fusion pre-ranking is already prototyped under experiments;
do not promote it to a hard gate from synthetic results or claim zero recall
loss. Tests verify that selection cannot depend on gold labels and respects
the extra-call budget. Existing full backend/Redis/Postgres CI also runs.
