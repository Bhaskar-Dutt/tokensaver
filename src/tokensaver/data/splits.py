"""Replay holdout, grouped stratified splits, chats and QQP pair splits (design decisions 6 and 8).

Everything here is a pure function of its inputs and a seed: clusters are always sorted by id before a seeded
shuffle, so the result does not depend on row order.
"""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from tokensaver.data.cluster import _compress, _union

SPLITS = ("train", "validation", "test")
TARGETS = (0.70, 0.15, 0.15)
REPLAY = "replay"

REPLAY_BITEXT = 2_000
REPLAY_ARENA = 1_000
FINAL_BITEXT = 667
FINAL_ARENA = 333

STRATUM_TOLERANCE = 0.02
BIG_CLUSTER_SHARE = 0.15
MIN_EVAL_SHARE = 0.10
QQP_TOLERANCE = 0.02


class ReplayQuotaError(RuntimeError):
    pass


class SplitToleranceError(RuntimeError):
    pass


def largest_remainder(total: int, weights: Mapping[str, int]) -> dict[str, int]:
    """Split `total` in proportion to `weights` into whole numbers that sum to exactly `total`."""
    weight_sum = sum(weights.values())
    if weight_sum <= 0:
        raise ValueError("no weight to divide by")
    exact = {k: total * w / weight_sum for k, w in weights.items()}
    quotas = {k: int(v) for k, v in exact.items()}
    left = total - sum(quotas.values())
    # Largest remainder first; ties go to the alphabetically smallest key.
    for k in sorted(exact, key=lambda k: (-(exact[k] - quotas[k]), k))[:left]:
        quotas[k] += 1
    return quotas


def majority(values: Iterable[str]) -> str:
    """The most common value; ties go to the alphabetically smallest."""
    counts = Counter(values)
    best = max(counts.values())
    return min(v for v, c in counts.items() if c == best)


def cluster_strata(queries: pd.DataFrame) -> pd.Series:
    """cluster id -> the cluster's stratum (the most common stratum among its members)."""
    return queries.groupby("cluster")["stratum"].agg(majority)


# --- Replay holdout ---------------------------------------------------------------------------------------


def draw_replay(
    queries: pd.DataFrame,
    seed: int,
    bitext_total: int = REPLAY_BITEXT,
    arena_total: int = REPLAY_ARENA,
) -> set[str]:
    """The replay set's query ids, taken as whole single-source clusters.

    `queries` has `query_id`, `source` (`bitext` or `arena`), `stratum` (the intent, or `arena`) and `cluster`.
    Bitext quotas are proportional to each intent's share of Bitext rows; a cluster is taken only if all its
    members fit their intents' quotas. Raises `ReplayQuotaError` when a quota cannot be filled exactly.
    """
    rng = np.random.default_rng(seed)
    sources_per_cluster = queries.groupby("cluster")["source"].nunique()
    single = queries[queries["cluster"].map(sources_per_cluster) == 1]
    chosen: set[str] = set()

    bitext_rows = queries[queries["source"] == "bitext"]
    quotas = largest_remainder(
        bitext_total, bitext_rows["stratum"].value_counts().to_dict()
    )
    taken: Counter[str] = Counter()
    bitext_clusters = single[single["source"] == "bitext"].groupby("cluster")
    names = sorted(bitext_clusters.groups)
    members = {name: group for name, group in bitext_clusters}
    for idx in rng.permutation(len(names)):
        group = members[names[idx]]
        need = Counter(group["stratum"])
        if all(taken[s] + n <= quotas[s] for s, n in need.items()):
            taken.update(need)
            chosen.update(group["query_id"])
            if sum(taken.values()) == bitext_total:
                break
    short = {s: q - taken[s] for s, q in quotas.items() if taken[s] < q}
    if short:
        raise ReplayQuotaError(
            f"Bitext replay quotas not filled exactly; short by intent: {short}"
        )

    arena_clusters = single[single["source"] == "arena"].groupby("cluster")
    names = sorted(arena_clusters.groups)
    members = {name: group for name, group in arena_clusters}
    arena_taken = 0
    for idx in rng.permutation(len(names)):
        group = members[names[idx]]
        if arena_taken + len(group) <= arena_total:
            arena_taken += len(group)
            chosen.update(group["query_id"])
            if arena_taken == arena_total:
                break
    if arena_taken != arena_total:
        raise ReplayQuotaError(
            f"Arena replay quota of {arena_total} not filled: {arena_taken} taken"
        )
    return chosen


def final_subset(
    replay: pd.DataFrame,
    seed: int,
    bitext: int = FINAL_BITEXT,
    arena: int = FINAL_ARENA,
) -> set[str]:
    """The `in_final_replay` query ids: proportional by intent for Bitext, chosen per query, seeded by seed + 1."""
    rng = np.random.default_rng(seed + 1)
    chosen: set[str] = set()
    b = replay[replay["source"] == "bitext"]
    quotas = largest_remainder(bitext, b["stratum"].value_counts().to_dict())
    for stratum in sorted(quotas):
        ids = sorted(b.loc[b["stratum"] == stratum, "query_id"])
        chosen.update(
            ids[i] for i in rng.choice(len(ids), size=quotas[stratum], replace=False)
        )
    a = sorted(replay.loc[replay["source"] == "arena", "query_id"])
    chosen.update(a[i] for i in rng.choice(len(a), size=arena, replace=False))
    return chosen


# --- Grouped stratified splits ----------------------------------------------------------------------------


def assign_groups(
    groups: Sequence[tuple[str, int]],
    rng: np.random.Generator,
    targets: Sequence[float] = TARGETS,
) -> dict[str, str]:
    """Assign whole groups (name, size) to splits: sorted, shuffled, then largest first to the biggest shortfall."""
    names = sorted(groups)
    shuffled = [names[i] for i in rng.permutation(len(names))]
    ordered = sorted(
        shuffled, key=lambda g: -g[1]
    )  # stable: equal sizes keep the shuffled order
    total = sum(size for _, size in groups)
    filled = [0] * len(targets)
    out = {}
    for name, size in ordered:
        shortfall = [t * total - f for t, f in zip(targets, filled, strict=True)]
        k = int(np.argmax(shortfall))
        filled[k] += size
        out[name] = SPLITS[k]
    return out


def grouped_split(
    queries: pd.DataFrame, seed: int, big_share: float = BIG_CLUSTER_SHARE
) -> pd.Series:
    """query id -> train / validation / test, every cluster whole (design decision 6).

    One pass over all clusters (sorted, shuffled, then largest first), each member counted in its own stratum, so
    clusters that mix two intents keep both intents balanced. A cluster over `big_share` of its majority stratum
    goes to train; any other goes where its members' strata are furthest below 70/15/15, preferring splits that
    can take it without overshooting a member stratum's target.
    """
    rng = np.random.default_rng(seed)
    per = queries.groupby(["cluster", "stratum"]).size()
    n_s = queries["stratum"].value_counts().to_dict()
    members: dict[str, list[tuple[str, int]]] = {}
    for (cluster_id, stratum), m in per.items():
        members.setdefault(str(cluster_id), []).append((str(stratum), int(m)))
    names = sorted(members)
    shuffled = [names[i] for i in rng.permutation(len(names))]
    size = {c: sum(m for _, m in members[c]) for c in names}
    ordered = sorted(shuffled, key=lambda c: -size[c])

    filled = {s: [0.0] * len(SPLITS) for s in n_s}
    by_cluster: dict[str, str] = {}
    for c in ordered:
        group = members[c]
        major = min(group, key=lambda sm: (-sm[1], sm[0]))[0]
        if size[c] > big_share * n_s[major]:
            k = 0
        else:
            shortfall = [
                [TARGETS[k] * n_s[s] - filled[s][k] for s, _ in group]
                for k in range(len(SPLITS))
            ]
            score = [
                sum(
                    m * short / n_s[s]
                    for (s, m), short in zip(group, shortfall[k], strict=True)
                )
                for k in range(len(SPLITS))
            ]
            fits = [
                k
                for k in range(len(SPLITS))
                if all(
                    short >= m
                    for (_, m), short in zip(group, shortfall[k], strict=True)
                )
            ]
            k = max(fits or range(len(SPLITS)), key=lambda k: (score[k], -k))
        for s, m in group:
            filled[s][k] += m
        by_cluster[c] = SPLITS[k]
    return pd.Series(
        queries["cluster"].map(by_cluster).to_numpy(),
        index=queries["query_id"].to_numpy(),
    )


def balance_table(queries: pd.DataFrame, split_of: pd.Series) -> pd.DataFrame:
    """Per stratum: rows, its largest cluster's share (its own members only), and the share of each split."""
    frame = queries.assign(split=queries["query_id"].map(split_of).to_numpy())
    rows = frame.groupby("stratum").size()
    largest = frame.groupby(["stratum", "cluster"]).size().groupby(level=0).max() / rows
    shares = pd.crosstab(frame["stratum"], frame["split"]).reindex(
        columns=list(SPLITS), fill_value=0
    )
    shares = shares.div(rows, axis=0)
    table = pd.DataFrame({"rows": rows, "largest": largest}).join(shares)
    return table.sort_index()


def check_balance(
    queries: pd.DataFrame,
    split_of: pd.Series,
    big_share: float = BIG_CLUSTER_SHARE,
    tolerance: float = STRATUM_TOLERANCE,
    min_share: float = MIN_EVAL_SHARE,
) -> pd.DataFrame:
    """The balance check (before anything is written); returns the per-stratum table or raises.

    Every stratum's largest cluster fits in train, validation and test each hold at least `min_share`, and a
    stratum whose clusters are all at most `big_share` of it is within `tolerance` of 70/15/15.
    """
    table = balance_table(queries, split_of)
    problems = []
    for stratum, row in table.iterrows():
        reasons = []
        if row["largest"] > TARGETS[0]:
            reasons.append(
                f"largest cluster {row['largest']:.1%} does not fit in train"
            )
        if row["validation"] < min_share or row["test"] < min_share:
            reasons.append(f"validation or test below {min_share:.0%}")
        if row["largest"] <= big_share and any(
            abs(row[s] - t) > tolerance for s, t in zip(SPLITS, TARGETS, strict=True)
        ):
            reasons.append(f"more than {tolerance * 100:.0f} points from 70/15/15")
        if reasons:
            shares = "/".join(f"{row[s]:.1%}" for s in SPLITS)
            problems.append(
                f"{stratum} (train/validation/test {shares}): " + "; ".join(reasons)
            )
    if problems:
        raise SplitToleranceError("split balance check failed:\n" + "\n".join(problems))
    return table


def assign_chats(
    chat_ids: Sequence[str], query_split: Mapping[str, str]
) -> tuple[dict[str, str], Counter[str]]:
    """Each chat takes its first turn's split; chats whose first turn is in the replay set, or was not kept as a
    query, are left out and counted by reason."""
    out: dict[str, str] = {}
    left_out: Counter[str] = Counter()
    for chat_id in chat_ids:
        split = query_split.get(chat_id)
        if split is None:
            left_out["first_turn_not_a_query"] += 1
        elif split == REPLAY:
            left_out["first_turn_in_replay"] += 1
        else:
            out[chat_id] = split
    return out, left_out


# --- QQP pair splits --------------------------------------------------------------------------------------


def qqp_groups(cluster1: Sequence[str], cluster2: Sequence[str]) -> np.ndarray:
    """For each pair, its group id: pairs sharing a question cluster are one group, named after its smallest
    question cluster id (so the name does not depend on row order)."""
    codes, uniques = pd.factorize(pd.Series(list(cluster1) + list(cluster2)), sort=True)
    n = len(cluster1)
    parent = np.arange(len(uniques), dtype=np.int64)
    _union(parent, codes[:n].astype(np.int64), codes[n:].astype(np.int64))
    _compress(parent)
    # Roots are the smallest code of their component, and codes follow the sorted cluster ids.
    return np.asarray(uniques)[parent[codes[:n]]]


def qqp_split(pairs: pd.DataFrame, seed: int) -> pd.DataFrame:
    """Per pair (indexed by `qqp_id`): its `group` and `split`, stratified by duplicate label.

    `pairs` has `qqp_id`, `label`, `cluster1` and `cluster2` (the clusters of its two questions).
    """
    frame = pd.DataFrame(
        {
            "qqp_id": pairs["qqp_id"].to_numpy(),
            "label": pairs["label"].to_numpy(),
            "group": qqp_groups(pairs["cluster1"].tolist(), pairs["cluster2"].tolist()),
        }
    )
    # Strata by the group's duplicate fraction (in tenths), so groups mixing both labels are split in
    # proportion too, and every split keeps the sample's duplicate share.
    label_of = frame.groupby("group")["label"].agg(
        lambda s: f"{round(float(s.mean()), 1):.1f}"
    )
    sizes = frame.groupby("group").size()
    rng = np.random.default_rng(seed)
    by_group: dict[str, str] = {}
    for label in sorted(set(label_of)):
        members = label_of.index[label_of == label]
        by_group.update(assign_groups([(str(g), int(sizes[g])) for g in members], rng))
    frame["split"] = frame["group"].map(by_group)
    check_qqp(frame["label"], frame["split"], int(sizes.max()))
    return frame.set_index("qqp_id")[["group", "split"]]


def check_qqp(
    labels: pd.Series,
    splits: pd.Series,
    largest_group: int,
    tolerance: float = QQP_TOLERANCE,
) -> None:
    """Pair shares within 2 points of 70/15/15, and each split's duplicate share within 2 points of the sample's."""
    labels, splits = labels.reset_index(drop=True), splits.reset_index(drop=True)
    shares = splits.value_counts(normalize=True).reindex(list(SPLITS), fill_value=0.0)
    overall_dup = float(labels.mean())
    dup = labels.groupby(splits).mean().reindex(list(SPLITS))
    problems = [
        f"{s}: {shares[s]:.3f} of pairs (target {t:.2f})"
        for s, t in zip(SPLITS, TARGETS, strict=True)
        if abs(shares[s] - t) > tolerance
    ] + [
        f"{s}: duplicate share {dup[s]:.3f} (sample {overall_dup:.3f})"
        for s in SPLITS
        if pd.isna(dup[s]) or abs(dup[s] - overall_dup) > tolerance
    ]
    if problems:
        raise SplitToleranceError(
            f"QQP split misses its tolerance (largest pair group: {largest_group} pairs): "
            + "; ".join(problems)
        )
