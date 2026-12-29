# Decisions already made for add-model-router

For the proposal that follows once `add-router-labels` is archived. Not part of this change.

## Decided by the reviewer
- Scope: train, choose on validation, wire the gateway, fix the savings report.
- **Only requests that carry account records go to the large model by rule** (outcome `answered`). Classified-live
  requests answered without account data (`signed_out`) go through the router like static ones.
- Test labels are read once, by the router report only. `add-router-labels` exported and labelled them but evaluated
  nothing on them.
- Label 1: the small answer is as good as the large one, label 0: it is not. The judge is `probabilities-14b`: label 0 only
  when its preference for the large answer, averaged over both orders, is above 0.5.
- Three routers: a length/keyword rule, logistic regression on embeddings, a small MLP. Choose on validation by the
  projected-cost-vs-quality curve.
- Small when P(small is good) >= threshold, else large. The threshold is read from config. Router failure falls back to
  large. Log the route and probability. Report AUC and the curve in `evals/reports/`.

## Quality claims need human verdicts
The judge passed its gate exactly at the bar, and about 30% of its labels disagree with the reviewer ("Known limitations" in the
design of `add-router-labels`). Therefore:
- Judge labels may train the router and choose between routers. They MUST NOT set the routing threshold on their own.
- **Accepting the small answer is where the judge is weak.** When it accepts, the reviewer agrees only 19 of 31 times (61%,
  Wilson 95% interval 44% to 76%). When it rejects, 16 of 19 (84%, 62% to 94%).
- **So two separate human samples are needed**, with no row in both:
  1. the routing threshold MUST be calibrated on fresh human verdicts from validation rows;
  2. the 95% quality floor MUST then be checked on another fresh sample of routed answers with human verdicts.
- Neither may rest on judge labels alone, and the judge's 0.5 margin MUST NOT be changed to make up for it: the margin is
  part of the judge that passed the gate.
- **Soft scores are available.** `router_labels.parquet` keeps the raw probabilities of A, B and TIE for both orders as JSON
  in `verdict_1` and `verdict_2`. `small_first` says whether the small answer was A in the first order; the second is swapped.
  `read_probabilities` in `src/tokensaver/router/judging.py` turns them into small, large and tie. A router may train on
  them, but they come from the same judge and carry the same lean.
- Fresh means rows that nobody has judged yet: not the 30 reference rows, the reviewer's 50 or the `shown_pairs`.
- Judge and human figures are reported separately, each with its number of rows, and never merged into one number.
- **The same rule holds for the final eval's quality claim** ("within 5% of a large-model-only baseline").

Still to be settled in the proposals: the size of both samples (even 100 rows with 95 good ones only show about 89% to 98%), which split the
second sample comes from without breaking the read-once rule, and what a pass is. If other models help with the verdicts, the figure
is called model-assisted, as here.

## Compare with random routing
- **Label shares barely differ between groups** (label 1 for about 58% to 70% on train, by source and live or static). So
  every router MUST be compared with random routing at the same small-model share.
- **At a 95% floor, random routing allows only about 13% small** by the judge labels (62.3% label 1), and about 9% by the
  reviewer's 44% acceptance rate (22 of 50, model-assisted). Large answers count as good, so the share is
  0.05 / (1 - acceptance rate).

## Licence
- The router is trained on labels made from Llama 3.2 outputs. If the trained router is ever distributed, which includes
  committing it to a public repository, the Llama 3.2 Community License asks for a model name that starts with "Llama".
  Decide the name, or keep the model out of git.

## Proposed, still to be reviewed
- Fit routers and their hyperparameters on train only. Quality floor: 95% of answers as good as the large model's,
  checked as in "Quality claims need human verdicts". The
  threshold is calibrated on the first human sample. The cheapest router above the floor wins; within one point of cost, the simpler one.
- Send to large without scoring: more than one user message, tools, non-text content, over 2,000 characters.
- Log `router_probability` and `router_reason` (migration 0008).
- Record the read-once test result in a file, and refuse a second run while it exists.
- Refuse a router whose labels came from other model tags or another embedding model.

## Found in the code
- `evals/report.py::baseline_cost` prices a small-route row as the small model, so routing would show no saving. It must
  use `LARGE_MODEL`.
- The live-data classifier already embeds the user messages. Carry the vectors on `LiveDecision`, so the router needs no
  second encode. Requests made live by a rule or by a fail-safe have no vector and need a fallback.
- `proxy.py` fixes `LARGE_MODEL` in `prepare()`, the base record and the prompt-cache projection.
- `/healthz` checks only `LARGE_MODEL`, and startup prices only `LARGE_MODEL`.
- `chat-completions-api` requires every request to go to the large model. That requirement and its Purpose must change.
