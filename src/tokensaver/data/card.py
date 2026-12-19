"""The data card, `data/README.md`: written by the split step in build mode, never by hand (design decision 9).

`parse_fingerprints` reads the card's fingerprint table back, so a later run can check that the source data and the
manifest are still the ones the card describes (design decision 10).
"""

import re
from typing import Any

import numpy as np
import pandas as pd

from tokensaver.data.cluster import THRESHOLD, similar_pairs

FINGERPRINTS_HEADING = "## Fingerprints (SHA-256)"
EVIDENCE_BANDS = ((0.95, 0.97), (0.97, 0.98), (0.98, 0.99), (0.99, 1.0))
_FINGERPRINT_ROW = re.compile(r"^\| `([^`]+)` \| [^|]+ \| `([0-9a-f]{64})` \|$")


class CardError(RuntimeError):
    pass


def threshold_evidence(
    texts: pd.Series,
    strata: pd.Series,
    vectors: np.ndarray,
    seed: int,
    samples: int = 2,
) -> list[dict[str, Any]]:
    """Same-stratum pairs per cosine band (count, identical texts, seeded sample pairs), recomputed from the data."""
    text_arr, strata_arr = texts.to_numpy(), strata.to_numpy()
    found_i, found_j, found_c = [], [], []
    lowest = EVIDENCE_BANDS[0][0]
    for i, j in similar_pairs(vectors, threshold=lowest):
        same = strata_arr[i] == strata_arr[j]
        i, j = i[same], j[same]
        found_i.append(i)
        found_j.append(j)
        found_c.append(np.einsum("ij,ij->i", vectors[i], vectors[j]))
    if not found_i:
        return []
    pi, pj, cos = (
        np.concatenate(found_i),
        np.concatenate(found_j),
        np.concatenate(found_c),
    )
    rng = np.random.default_rng(seed)
    bands = []
    for lo, hi in EVIDENCE_BANDS:
        in_band = np.flatnonzero(
            (cos >= lo) & ((cos < hi) if hi < 1.0 else np.ones_like(cos, dtype=bool))
        )
        picked: list[int] = (
            [
                int(k)
                for k in rng.choice(
                    in_band, size=min(samples, len(in_band)), replace=False
                )
            ]
            if len(in_band)
            else []
        )
        bands.append(
            {
                "band": f"[{lo:.2f}, {hi:.2f}{')' if hi < 1.0 else ']'}",
                "pairs": len(in_band),
                "identical": int(
                    (text_arr[pi[in_band]] == text_arr[pj[in_band]]).sum()
                ),
                "examples": [
                    (
                        round(float(cos[k]), 3),
                        str(strata_arr[pi[k]]),
                        str(text_arr[pi[k]]),
                        str(text_arr[pj[k]]),
                    )
                    for k in picked
                ],
            }
        )
    return bands


def _pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def _mib(n: float) -> str:
    return f"{n / 1024**2:,.0f} MiB"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render(d: dict[str, Any]) -> str:
    """The card's Markdown from the split step's summary `d`."""
    out: list[str] = []
    w = out.append
    w("# Data card: TokenSaver datasets and splits")
    w("")
    w(
        "Written by `scripts/prepare_datasets.py split` when it built the splits. Do not edit by hand: "
        "`data/splits/manifest.parquet` is the record of the splits, and its fingerprint below must match it."
    )
    w("")
    w("## How to use")
    w("")
    w(
        "- Tune only on `queries_train` / `queries_validation` (and `qqp_*`, `chats_*` likewise)."
    )
    w(
        "- `queries_test`, `chats_test`, `qqp_test` and `replay_test` are read only by `make final-eval`."
    )
    w(
        f"- `replay_test.parquet` holds {d['replay']['total']:,} held-out queries; `make final-eval` replays the "
        f"{d['replay']['final']:,} marked `in_final_replay`. PR and nightly evals never read it."
    )
    w(
        "- Report results per source: Bitext and Arena separately (see *What the scores mean*)."
    )
    w("")
    w("## Sources")
    w("")
    w("| Source | Dataset | Commit | Licence | Rows downloaded |")
    w("|---|---|---|---|---|")
    for name, s in d["sources"].items():
        w(
            f"| {name} | `{s['dataset']}` | `{s['revision']}` | {s['license']} | {s['rows']:,} |"
        )
    w("")
    w(
        f"Seed: **{d['seed']}**. Embedding model: `{d['embedding']['model']}` on {d['embedding']['device']} "
        f"(batch {d['embedding']['batch_size']}; {d['embedding']['versions']})."
    )
    w("")
    w("## Near-duplicate threshold: cosine 0.98 or more")
    w("")
    w(
        f"Queries whose embeddings have a cosine of {THRESHOLD} or more share a cluster (transitively), and a "
        "cluster never spans two splits; the leakage check uses the same threshold. 0.9 was tried first: it "
        "chained whole Bitext intents into single clusters. 0.98 was chosen by reading seeded random same-intent "
        "Bitext pairs per cosine band: at 0.98 and above they are trivial variants (identical text, casing, "
        'punctuation, polite openings such as "I want help…" / "could you help me…", small typos); below it '
        "they are real rephrasings, which may cross splits so the test measures generalisation. Some typo "
        "variants fall in [0.97, 0.98) and may cross splits."
    )
    w("")
    w(
        "| Cosine band | Same-intent Bitext pairs | Identical texts | Sample pair (cosine, intent) |"
    )
    w("|---|---|---|---|")
    for band in d["threshold_evidence"]:
        examples = "<br>".join(
            f'{c:.3f} `{intent}`: "{_cell(a)}" / "{_cell(b)}"'
            for c, intent, a, b in band["examples"]
        )
        w(
            f"| {band['band']} | {band['pairs']:,} | {band['identical']:,} | {examples} |"
        )
    w("")
    w("## What the scores mean")
    w("")
    w(
        "Bitext is templated: many questions are the same request in different wording, and rephrasings below "
        "0.98 are allowed in different splits. Paraphrase-level overlap between Bitext train and test is therefore "
        "unavoidable, and Bitext scores are optimistic. Arena (largest cluster "
        f"{_pct(d['arena_largest_cluster'])} of its queries) is the harder, more honest test. Later reports give "
        "results per source."
    )
    w("")
    w("## Prepared rows and what was left out")
    w("")
    drops = d["arena_dropped"]
    w(
        f"- Bitext: {d['rows']['bitext_queries']:,} queries, one per row (no row left out)."
        f"\n- Arena: {d['arena_rows']:,} conversations; {d['rows']['arena_queries']:,} kept as queries "
        f"(English first turns of 1 to 2,000 characters). Left out: {drops['not_english']:,} not English, "
        f"{drops['too_long']:,} too long, {drops['empty']:,} empty, {drops['unparseable']:,} unparseable."
        f"\n- Arena chats: {d['rows']['arena_chats']:,} English conversations with two or more user turns; "
        f"{d['chats_left_out'].get('first_turn_in_replay', 0):,} left out because their first turn is in the "
        f"replay set, {d['chats_left_out'].get('first_turn_not_a_query', 0):,} because their first turn was not "
        "kept as a query (too long)."
        f"\n- QQP: a seeded sample of {d['rows']['qqp_pairs']:,} labelled pairs from GLUE train and validation."
    )
    w("")
    w("## Rows per split")
    w("")
    w("| Source | train | validation | test | replay | of which `in_final_replay` |")
    w("|---|---|---|---|---|---|")
    for source, c in d["counts"].items():
        w(
            f"| {source} | {c.get('train', 0):,} | {c.get('validation', 0):,} | {c.get('test', 0):,} | "
            f"{c.get('replay', 0):,} | {c.get('in_final_replay', 0):,} |"
        )
    w("")
    w("## Split balance per stratum")
    w("")
    w(
        "70/15/15 within each Bitext intent (Arena is one stratum), every cluster whole, each query counted in its "
        "own stratum. A cluster larger than 15% of its stratum goes to train. The check: every stratum's largest "
        "cluster fits in train, validation and test each hold at least 10%, and strata without such a cluster are "
        "within 2 points of 70/15/15."
    )
    w("")
    w("| Stratum | Rows | Largest cluster | train | validation | test |")
    w("|---|---|---|---|---|---|")
    for stratum, r in d["balance"].items():
        note = " (to train)" if r["largest"] > 0.15 else ""
        w(
            f"| {stratum} | {r['rows']:,} | {_pct(r['largest'])}{note} | {_pct(r['train'])} | "
            f"{_pct(r['validation'])} | {_pct(r['test'])} |"
        )
    w("")
    w(f"Cluster sizes (Bitext and Arena queries): {d['cluster_sizes']}.")
    w("")
    q = d["qqp"]
    w(
        f"QQP pairs: train / validation / test {q['shares']}; duplicate share {q['duplicate_shares']} "
        f"(sample {_pct(q['duplicate_share'])}); {q['groups']:,} pair groups, the largest {q['largest_group']} pairs."
    )
    w("")
    w("## Leakage check")
    w("")
    leak = d["leakage"]
    w(f"- Clusters in more than one split: **{leak['shared_clusters']}**.")
    w(
        f"- Replay queries found in another split: **{leak['replay_ids_elsewhere']}** by id, "
        f"**{leak['replay_texts_elsewhere']}** by normalised text."
    )
    w(
        f"- Highest replay cosine: **{leak['max_replay_cosine_train_validation']:.6f}** with train/validation, "
        f"**{leak['max_replay_cosine_test']:.6f}** with test (must be below {leak['threshold']})."
    )
    w(f"- QQP question groups in more than one split: **{leak['qqp_shared_groups']}**.")
    w("")
    w("## Peak memory and run time")
    w("")
    w("Limit: 2 GiB per step. Each step runs in its own process.")
    w("")
    w("| Step | Peak memory | Run time |")
    w("|---|---|---|")
    for step, r in d["steps"].items():
        w(f"| {step} | {_mib(r['peak_bytes'])} | {r['seconds']:.0f} s |")
    w("")
    w(FINGERPRINTS_HEADING)
    w("")
    w(
        "Checked by every later run of the split step; a mismatch is an error, never a silent rebuild."
    )
    w("")
    w("| Item | Hashed over | SHA-256 |")
    w("|---|---|---|")
    for name, (kind, digest) in d["fingerprints"].items():
        w(f"| `{name}` | {kind} | `{digest}` |")
    w("")
    return "\n".join(out)


def parse_fingerprints(card: str) -> dict[str, str]:
    """item -> SHA-256 from the card's fingerprint table."""
    if FINGERPRINTS_HEADING not in card:
        raise CardError(f"the data card has no '{FINGERPRINTS_HEADING}' section")
    section = card.split(FINGERPRINTS_HEADING, 1)[1]
    found = {}
    for line in section.splitlines():
        match = _FINGERPRINT_ROW.match(line.strip())
        if match:
            found[match.group(1)] = match.group(2)
    if not found:
        raise CardError("the data card's fingerprint table is empty")
    return found
