# Router labels

Written by `make router-label-report` (add-router-labels). Train and validation rows only: test labels are sealed
until the router report of `add-model-router`. No cost is involved: free Colab and local tools only.

The judge's probabilities of A, B and tie are averaged over both answer orders. Label 0 only when the preference
for the large answer is above the margin.

- Small model: `llama3.2:1b` (Ollama digest `baf6a787fdffd633537aa2eb51cfd54cb93ff08e28040095462bb63daf552878`)
- Large model: `llama3.2:3b` (Ollama digest `a80c4f17acd55265feec403c7aef86be0c25983ab279d83f3bcd3abbcb5b8b72`)
- Judge: `Qwen/Qwen2.5-14B-Instruct-AWQ`, 4-bit, commit `539535859b135b0244c91f3e59816150c8056698`
- Pool: `f296ce81d3107cb6d200cfa6878228001c1e1d8dc81ae35abd0fd57c1b96800c`; one labelling run, greedy answers, seed 42

## Label shares

| Rows | Label 1 (small is as good) |
|---|---|
| all | 62.3% (1059 of 1700) |
| train | 62.1% (870 of 1400) |
| train, bitext, classified live | 57.7% (303 of 525) |
| train, bitext, classified static | 59.8% (244 of 408) |
| train, arena, classified live | 67.9% (159 of 234) |
| train, arena, classified static | 70.4% (164 of 233) |
| validation | 63.0% (189 of 300) |
| validation, bitext, classified live | 57.7% (71 of 123) |
| validation, bitext, classified static | 66.2% (51 of 77) |
| validation, arena, classified live | 62.7% (32 of 51) |
| validation, arena, classified static | 71.4% (35 of 49) |

## Position bias

- **The two judgements differ: 49.2% (837 of 1700).** The label uses the average of both, with margin 0.5.
- Small once and large once, so the same place was picked both times: 9.4% (159 of 1700); the first answer 18 times, the second 141.
- Small once and tie once: 7.7% (131 of 1700).
- Large once and tie once: 32.2% (547 of 1700).
- Both judgements the same: 50.8% (863 of 1700).

## Invalid judgements

Rows with a reply that cannot be read are left out: train 0, validation 0 (limit 5%).

## Judge vs reviewer (model-assisted)

ChatGPT, Gemini and DeepSeek gave first-pass verdicts; the reviewer decided the disputed rows and reviewed the
rest. These are not blind human labels.

Agreement with the reviewer (model-assisted) on "the small answer is as good": 70.0% (35 of 50); Cohen's kappa 0.42.
