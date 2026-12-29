# Decisions already made for add-model-router

For the proposal that follows once `add-router-labels` is archived. Not part of this change.

## Decided by the reviewer
- Scope: train, choose on validation, wire the gateway, fix the savings report.
- **Only requests that carry account records go to the large model by rule** (outcome `answered`). Classified-live
  requests answered without account data (`signed_out`) go through the router like static ones.
- Test labels are read once, by the router report only. `add-router-labels` exported and labelled them but evaluated
  nothing on them.
- Label 1: the small answer is as good as the large one, label 0: it is not. The rule depends on the judging method that
  passes the trust gate; the label report names it.
- Three routers: a length/keyword rule, logistic regression on embeddings, a small MLP. Choose on validation by the
  projected-cost-vs-quality curve.
- Small when P(small is good) >= threshold, else large. The threshold is read from config. Router failure falls back to
  large. Log the route and probability. Report AUC and the curve in `evals/reports/`.

## If no judge passes
`add-router-labels` tries one last judge (its design decision 11). If that fails, the router is trained on Arena 55k's human
votes instead (decision 12 there), and the label rule, the training data and the test report above must be decided again.

## Licence
- The router is trained on labels made from Llama 3.2 outputs. If the trained router is ever distributed, which includes
  committing it to a public repository, the Llama 3.2 Community License asks for a model name that starts with "Llama".
  Decide the name, or keep the model out of git.

## Proposed, still to be reviewed
- Fit routers and their hyperparameters on train only. Quality floor: 95% of answers as good as the large model's. The
  cheapest router above it wins; within one point of cost, the simpler one.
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
