"""The split step: build new splits when there is no manifest, otherwise take every assignment from it.

Build mode (design decisions 5 to 9): cluster, hold out the replay set, split, run the balance and leakage checks,
then write the split files, `data/splits/manifest.parquet` and `data/README.md`.

Manifest mode (decision 10): check the card's fingerprints against the manifest and the source data, check that
the manifest covers exactly the prepared rows, run the checks on its assignment, and write only the split files.
`--verify-rebuild` also rebuilds in memory and fails on any difference. No mode overwrites a manifest.

Every check runs before any file is opened; files are written to temporary names and renamed at the end.
"""

import hashlib
import os
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from tokensaver.data import card, leakage, splits
from tokensaver.data.cluster import cluster_ids
from tokensaver.data.embed import EmbeddingCache, model_slug
from tokensaver.data.fingerprints import content_fingerprint, sha256_file
from tokensaver.data.memory import peak_bytes, read_step
from tokensaver.data.pipeline import PREPARED, Paths, raw_files, sources_info
from tokensaver.data.settings import DataSettings

MANIFEST_SCHEMA = pa.schema(
    [
        ("source", pa.string()),
        ("row_id", pa.string()),
        ("cluster_id", pa.string()),
        ("split", pa.string()),
        ("in_final_replay", pa.bool_()),
    ]
)
QUERY_SOURCES = ("bitext", "arena")


class ManifestMismatch(RuntimeError):
    pass


class InputsChanged(RuntimeError):
    pass


@dataclass
class Inputs:
    queries: (
        pd.DataFrame
    )  # query_id, source, text, stratum, ... (row-aligned with `vectors`)
    vectors: np.ndarray
    chats: pa.Table
    qqp: pd.DataFrame  # qqp_id, question1, question2, label
    question_ids: list[str]  # "qqpq-<sha256[:16]>", sorted
    question_vectors: np.ndarray  # row-aligned with question_ids
    question_of_text: dict[str, str]
    model: str


@dataclass
class Assignment:
    queries: pd.DataFrame  # query_id, source, stratum, cluster, split, in_final_replay
    chats: pd.DataFrame  # chat_id, cluster, split
    chats_left_out: Counter[str]
    qqp: pd.DataFrame  # qqp_id, group, split
    extra: dict[str, Any] = field(default_factory=dict)


def question_id(text: str) -> str:
    return "qqpq-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def load_inputs(paths: Paths, settings: DataSettings) -> Inputs:
    bitext = (
        pq.read_table(paths.prepared("bitext_queries"))
        .to_pandas()
        .assign(source="bitext")
    )
    arena = (
        pq.read_table(paths.prepared("arena_queries"))
        .to_pandas()
        .assign(source="arena")
    )
    queries = pd.concat([bitext, arena], ignore_index=True)
    cache = EmbeddingCache(
        paths.embeddings / model_slug(settings.embedding_model),
        settings.embedding_model,
    )
    vectors = cache.vectors(queries["text"].tolist())
    qqp = pq.read_table(paths.prepared("qqp_pairs")).to_pandas()
    texts = sorted(set(qqp["question1"]) | set(qqp["question2"]), key=question_id)
    question_of_text = {t: question_id(t) for t in texts}
    return Inputs(
        queries=queries,
        vectors=vectors,
        chats=pq.read_table(paths.prepared("arena_chats")),
        qqp=qqp,
        question_ids=[question_of_text[t] for t in texts],
        question_vectors=cache.vectors(texts),
        question_of_text=question_of_text,
        model=settings.embedding_model,
    )


# --- Building an assignment -------------------------------------------------------------------------------


def _assign_chats(
    inp: Inputs, queries: pd.DataFrame
) -> tuple[pd.DataFrame, Counter[str]]:
    chat_ids = inp.chats.column("chat_id").to_pylist()
    split_of = dict(zip(queries["query_id"], queries["split"], strict=True))
    assigned, left_out = splits.assign_chats(chat_ids, split_of)
    cluster_of = dict(zip(queries["query_id"], queries["cluster"], strict=True))
    frame = pd.DataFrame(
        {
            "chat_id": list(assigned),
            "cluster": [cluster_of[c] for c in assigned],
            "split": list(assigned.values()),
        }
    )
    return frame, left_out


def build_assignment(inp: Inputs, seed: int) -> Assignment:
    q = inp.queries[["query_id", "source", "stratum"]].copy()
    q["cluster"] = cluster_ids(q["query_id"].tolist(), inp.vectors)
    replay = splits.draw_replay(q, seed)
    final = splits.final_subset(q[q["query_id"].isin(replay)], seed)
    rest = q[~q["query_id"].isin(replay)]
    split_of = splits.grouped_split(rest, seed)
    q["split"] = q["query_id"].map(split_of).fillna(splits.REPLAY)
    q["in_final_replay"] = q["query_id"].isin(final)
    chats, left_out = _assign_chats(inp, q)

    question_cluster = dict(
        zip(
            inp.question_ids,
            cluster_ids(inp.question_ids, inp.question_vectors),
            strict=True,
        )
    )
    pairs = pd.DataFrame(
        {
            "qqp_id": inp.qqp["qqp_id"],
            "label": inp.qqp["label"],
            "cluster1": inp.qqp["question1"]
            .map(inp.question_of_text)
            .map(question_cluster),
            "cluster2": inp.qqp["question2"]
            .map(inp.question_of_text)
            .map(question_cluster),
        }
    )
    qqp = splits.qqp_split(pairs, seed).reset_index()
    return Assignment(queries=q, chats=chats, chats_left_out=left_out, qqp=qqp)


def manifest_table(a: Assignment) -> pa.Table:
    frames = [
        pd.DataFrame(
            {
                "source": a.queries["source"],
                "row_id": a.queries["query_id"],
                "cluster_id": a.queries["cluster"],
                "split": a.queries["split"],
                "in_final_replay": a.queries["in_final_replay"],
            }
        ),
        pd.DataFrame(
            {
                "source": "arena_chat",
                "row_id": a.chats["chat_id"],
                "cluster_id": a.chats["cluster"],
                "split": a.chats["split"],
                "in_final_replay": False,
            }
        ),
        pd.DataFrame(
            {
                "source": "qqp",
                "row_id": a.qqp["qqp_id"],
                "cluster_id": a.qqp["group"],
                "split": a.qqp["split"],
                "in_final_replay": False,
            }
        ),
    ]
    frame = pd.concat(frames, ignore_index=True).sort_values(
        ["source", "row_id"], kind="stable"
    )
    return pa.Table.from_pandas(
        frame, schema=MANIFEST_SCHEMA, preserve_index=False
    ).replace_schema_metadata(None)


def write_manifest(table: pa.Table, path: Path) -> None:
    """Fixed write options, so the same assignment always gives the same bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        table,
        path,
        compression="zstd",
        compression_level=3,
        use_dictionary=False,
        row_group_size=65_536,
        write_statistics=False,
        store_schema=False,
    )


# --- Reading an assignment from a manifest ----------------------------------------------------------------


def assignment_from_manifest(manifest: pa.Table, inp: Inputs) -> Assignment:
    if manifest.schema.names != MANIFEST_SCHEMA.names:
        raise ManifestMismatch(
            f"the manifest's columns are {manifest.schema.names}, not {MANIFEST_SCHEMA.names}"
        )
    m = manifest.to_pandas()
    if m.duplicated(["source", "row_id"]).any():
        raise ManifestMismatch("the manifest lists a row more than once")

    qm = m[m["source"].isin(QUERY_SOURCES)].set_index("row_id")
    _same_rows("queries", set(qm.index), set(inp.queries["query_id"]))
    q = inp.queries[["query_id", "source", "stratum"]].copy()
    q["cluster"] = q["query_id"].map(qm["cluster_id"])
    q["split"] = q["query_id"].map(qm["split"])
    q["in_final_replay"] = q["query_id"].map(qm["in_final_replay"]).astype(bool)

    chats, left_out = _assign_chats(inp, q)
    cm = m[m["source"] == "arena_chat"]
    expected = dict(zip(chats["chat_id"], chats["split"], strict=True))
    listed = dict(zip(cm["row_id"], cm["split"], strict=True))
    if expected != listed:
        raise ManifestMismatch(
            "the manifest's chats do not follow their first turns' splits "
            f"({len(set(expected.items()) ^ set(listed.items()))} rows differ)"
        )

    pm = m[m["source"] == "qqp"]
    _same_rows("QQP pairs", set(pm["row_id"]), set(inp.qqp["qqp_id"]))
    qqp = pd.DataFrame(
        {"qqp_id": pm["row_id"], "group": pm["cluster_id"], "split": pm["split"]}
    )
    return Assignment(
        queries=q, chats=chats, chats_left_out=left_out, qqp=qqp.reset_index(drop=True)
    )


def _same_rows(what: str, listed: set[str], prepared: set[str]) -> None:
    missing, extra = sorted(prepared - listed), sorted(listed - prepared)
    if missing or extra:
        raise ManifestMismatch(
            f"the manifest's {what} differ from the prepared data: {len(missing)} missing "
            f"(e.g. {missing[:5]}), {len(extra)} extra (e.g. {extra[:5]})"
        )


def compare(manifest: pa.Table, rebuilt: pa.Table) -> list[str]:
    """Rows whose split, cluster or `in_final_replay` differ between a manifest and a rebuild."""
    key = ["source", "row_id"]
    joined = (
        manifest.to_pandas()
        .merge(
            rebuilt.to_pandas(), on=key, how="outer", suffixes=("_manifest", "_rebuild")
        )
        .set_index(key)
    )
    cols = ("cluster_id", "split", "in_final_replay")
    differ = np.zeros(len(joined), dtype=bool)
    for c in cols:
        differ |= (joined[f"{c}_manifest"] != joined[f"{c}_rebuild"]).to_numpy()
    rows = joined[differ]
    return [
        f"{source} {row_id}: manifest {r['split_manifest']}/{r['cluster_id_manifest']}, "
        f"rebuild {r['split_rebuild']}/{r['cluster_id_rebuild']}"
        for (source, row_id), r in rows.iterrows()
    ]


# --- Checks -----------------------------------------------------------------------------------------------


def run_checks(
    inp: Inputs, a: Assignment
) -> tuple[pd.DataFrame, leakage.LeakageReport]:
    q = a.queries
    table = splits.check_balance(
        q[q["split"] != splits.REPLAY], q.set_index("query_id")["split"]
    )
    frame = pd.DataFrame(
        {
            "query_id": q["query_id"],
            "text": inp.queries["text"],
            "cluster": q["cluster"],
            "split": q["split"],
        }
    )
    report = leakage.check(frame, inp.vectors, qqp=a.qqp)
    return table, report


# --- Fingerprints -----------------------------------------------------------------------------------------


def embeddings_fingerprint(inp: Inputs) -> str:
    """The float32 vectors in id order: queries by query id, then QQP questions by question id."""
    digest = hashlib.sha256()
    order = np.argsort(inp.queries["query_id"].to_numpy(), kind="stable")
    for block in (inp.vectors[order], inp.question_vectors):
        for start in range(0, len(block), 4096):
            digest.update(
                np.ascontiguousarray(
                    block[start : start + 4096], dtype=np.float32
                ).tobytes()
            )
    return digest.hexdigest()


def source_fingerprints(paths: Paths) -> dict[str, tuple[str, str]]:
    out = {
        f"raw/{name}": ("file bytes", sha256_file(path))
        for name, path in sorted(raw_files(paths).items())
    }
    for stem, id_column in PREPARED.items():
        out[f"prepared/{stem}"] = (
            "content (rows sorted by id, JSON lines)",
            content_fingerprint(pq.read_table(paths.prepared(stem)), id_column),
        )
    return out


def check_prepare_record(
    paths: Paths, seed: int, current: dict[str, tuple[str, str]]
) -> dict[str, Any]:
    prepared = read_step(paths.steps, "prepare")
    if prepared["seed"] != seed:
        raise InputsChanged(
            f"the prepare step ran with seed {prepared['seed']}, not {seed}: rerun it"
        )
    for stem, digest in prepared["prepared_fingerprints"].items():
        now = current[f"prepared/{stem}"][1]
        if now != digest:
            raise InputsChanged(
                f"prepared/{stem} changed since the prepare step ({digest} recorded, {now} now): rerun prepare"
            )
    return prepared


def check_card_fingerprints(
    paths: Paths, current: dict[str, tuple[str, str]]
) -> dict[str, str]:
    if not paths.card.exists():
        raise ManifestMismatch(
            f"{paths.manifest} exists but {paths.card} does not: cannot check the manifest"
        )
    recorded = card.parse_fingerprints(paths.card.read_text(encoding="utf-8"))
    manifest_now = sha256_file(paths.manifest)
    if recorded.get("manifest") != manifest_now:
        raise ManifestMismatch(
            f"manifest fingerprint differs from the data card: card {recorded.get('manifest')}, "
            f"file {manifest_now}. The manifest was edited after its card was written."
        )
    for name, (_, digest) in current.items():
        if recorded.get(name) != digest:
            raise ManifestMismatch(
                f"{name} differs from the data card: card {recorded.get(name)}, now {digest}. "
                "The source data changed since the splits were built."
            )
    known = set(current) | {"manifest"}
    unknown = sorted(
        k for k in recorded if k not in known and not k.startswith("embeddings/")
    )
    if unknown:
        raise ManifestMismatch(
            f"the data card lists fingerprints for missing inputs: {unknown}"
        )
    return recorded


# --- Writing ----------------------------------------------------------------------------------------------


def _temp(path: Path) -> Path:
    return path.with_name(f".{path.name}.tmp")


def _write_table(table: pa.Table, path: Path, pending: list[Path]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, _temp(path), compression="zstd")
    pending.append(path)


def write_split_files(
    paths: Paths, inp: Inputs, a: Assignment, pending: list[Path]
) -> None:
    q = inp.queries.copy()
    q["cluster_id"] = a.queries["cluster"].to_numpy()
    q["split"] = a.queries["split"].to_numpy()
    q["in_final_replay"] = a.queries["in_final_replay"].to_numpy()
    for name in splits.SPLITS:
        part = q[q["split"] == name].drop(columns=["split", "in_final_replay"])
        _write_table(
            pa.Table.from_pandas(part, preserve_index=False),
            paths.prepared(f"queries_{name}"),
            pending,
        )
    replay = q[q["split"] == splits.REPLAY].drop(columns=["split"])
    _write_table(
        pa.Table.from_pandas(replay, preserve_index=False),
        paths.prepared("replay_test"),
        pending,
    )

    chat_cluster = dict(zip(a.chats["chat_id"], a.chats["cluster"], strict=True))
    for name in splits.SPLITS:
        ids = [
            c
            for c, s in zip(a.chats["chat_id"], a.chats["split"], strict=True)
            if s == name
        ]
        part = inp.chats.filter(
            pc.is_in(inp.chats.column("chat_id"), value_set=pa.array(ids, pa.string()))
        )
        part = part.append_column(
            "cluster_id",
            pa.array([chat_cluster[c] for c in part.column("chat_id").to_pylist()]),
        )
        _write_table(part, paths.prepared(f"chats_{name}"), pending)

    pairs = inp.qqp.merge(
        a.qqp.rename(columns={"group": "group_id"}), on="qqp_id", how="left"
    )
    for name in splits.SPLITS:
        part = pairs[pairs["split"] == name].drop(columns=["split"])
        _write_table(
            pa.Table.from_pandas(part, preserve_index=False),
            paths.prepared(f"qqp_{name}"),
            pending,
        )


def commit(pending: list[Path]) -> None:
    for path in pending:
        os.replace(_temp(path), path)


def discard(pending: list[Path]) -> None:
    for path in pending:
        _temp(path).unlink(missing_ok=True)


# --- The data card summary --------------------------------------------------------------------------------


def _counts(a: Assignment) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for source in QUERY_SOURCES:
        rows = a.queries[a.queries["source"] == source]
        out[source] = {
            **rows["split"].value_counts().to_dict(),
            "in_final_replay": int(rows["in_final_replay"].sum()),
        }
    out["arena_chat"] = a.chats["split"].value_counts().to_dict()
    out["qqp"] = a.qqp["split"].value_counts().to_dict()
    return {s: {k: int(v) for k, v in c.items()} for s, c in out.items()}


def card_summary(
    paths: Paths,
    inp: Inputs,
    a: Assignment,
    balance: pd.DataFrame,
    report: leakage.LeakageReport,
    fingerprints: dict[str, tuple[str, str]],
    seed: int,
    split_seconds: float,
) -> dict[str, Any]:
    prepared = read_step(paths.steps, "prepare")
    embed = read_step(paths.steps, "embed")
    embed_run = embed.get("last_embedding_run") or embed
    q = a.queries
    sizes = q.groupby("cluster").size()
    bins = pd.cut(
        sizes,
        [0, 1, 5, 20, 100, 1_000, 10**9],
        labels=["1", "2-5", "6-20", "21-100", "101-1000", ">1000"],
    )
    arena = q[q["source"] == "arena"]
    labels = inp.qqp.set_index("qqp_id")["label"]
    qqp = a.qqp.assign(label=a.qqp["qqp_id"].map(labels))
    shares = (
        qqp["split"]
        .value_counts(normalize=True)
        .reindex(list(splits.SPLITS), fill_value=0.0)
    )
    dup = qqp.groupby("split")["label"].mean().reindex(list(splits.SPLITS))
    bitext = inp.queries["source"] == "bitext"
    return {
        "seed": seed,
        "sources": sources_info(paths),
        "embedding": {
            "model": inp.model,
            "device": embed_run.get("device"),
            "batch_size": embed_run.get("batch_size"),
            "versions": ", ".join(
                f"{k} {v}" for k, v in sorted((embed_run.get("versions") or {}).items())
            ),
        },
        "threshold_evidence": card.threshold_evidence(
            inp.queries.loc[bitext, "text"],
            inp.queries.loc[bitext, "stratum"],
            inp.vectors[bitext.to_numpy()],
            seed,
        ),
        "arena_largest_cluster": float(
            arena.groupby("cluster").size().max() / len(arena)
        ),
        "rows": prepared["rows"],
        "arena_rows": prepared["arena_rows"],
        "arena_dropped": prepared["arena_dropped"],
        "chats_left_out": dict(a.chats_left_out),
        "replay": {
            "total": int((q["split"] == splits.REPLAY).sum()),
            "final": int(q["in_final_replay"].sum()),
        },
        "counts": _counts(a),
        "balance": balance[["rows", "largest", *splits.SPLITS]].to_dict(orient="index"),
        "cluster_sizes": ", ".join(
            f"{k}: {v:,}" for k, v in bins.value_counts().sort_index().items()
        ),
        "qqp": {
            "shares": " / ".join(f"{100 * shares[s]:.1f}%" for s in splits.SPLITS),
            "duplicate_shares": " / ".join(
                f"{100 * dup[s]:.1f}%" for s in splits.SPLITS
            ),
            "duplicate_share": float(qqp["label"].mean()),
            "groups": int(qqp["group"].nunique()),
            "largest_group": int(qqp.groupby("group").size().max()),
        },
        "leakage": report.as_dict(),
        "steps": {
            "prepare": {
                "peak_bytes": prepared["peak_bytes"],
                "seconds": prepared["seconds"],
            },
            "embed": {
                "peak_bytes": embed_run["peak_bytes"],
                "seconds": embed_run["seconds"],
            },
            "split": {"peak_bytes": peak_bytes(), "seconds": split_seconds},
        },
        "fingerprints": fingerprints,
    }


# --- The step ---------------------------------------------------------------------------------------------


def split(
    paths: Paths, seed: int, settings: DataSettings, verify_rebuild: bool = False
) -> dict[str, Any]:
    started = time.monotonic()
    current = source_fingerprints(paths)
    check_prepare_record(paths, seed, current)
    # With a manifest, the card's fingerprints are checked before anything else is read.
    recorded = (
        check_card_fingerprints(paths, current) if paths.manifest.exists() else None
    )
    inp = load_inputs(paths, settings)
    embeddings_fp = embeddings_fingerprint(inp)
    pending: list[Path] = []
    try:
        if recorded is not None:
            record = _manifest_mode(
                paths, inp, seed, recorded, embeddings_fp, verify_rebuild, pending
            )
        else:
            if verify_rebuild:
                raise ManifestMismatch(
                    f"--verify-rebuild needs a manifest, and {paths.manifest} does not exist"
                )
            record = _build_mode(
                paths, inp, seed, current, embeddings_fp, started, pending
            )
        commit(pending)
    except BaseException:
        discard(pending)
        raise
    return record


def _build_mode(
    paths: Paths,
    inp: Inputs,
    seed: int,
    current: dict[str, tuple[str, str]],
    embeddings_fp: str,
    started: float,
    pending: list[Path],
) -> dict[str, Any]:
    a = build_assignment(inp, seed)
    balance, report = run_checks(inp, a)
    write_split_files(paths, inp, a, pending)
    table = manifest_table(a)
    write_manifest(table, _temp(paths.manifest))
    pending.append(paths.manifest)
    fingerprints = {
        **current,
        f"embeddings/{inp.model}": (
            "float32 vectors in id order (recorded, not enforced)",
            embeddings_fp,
        ),
        "manifest": ("file bytes", sha256_file(_temp(paths.manifest))),
    }
    summary = card_summary(
        paths, inp, a, balance, report, fingerprints, seed, time.monotonic() - started
    )
    _temp(paths.card).write_text(card.render(summary), encoding="utf-8")
    pending.append(paths.card)
    return {
        "mode": "build",
        "seed": seed,
        "counts": summary["counts"],
        "leakage": report.as_dict(),
    }


def _manifest_mode(
    paths: Paths,
    inp: Inputs,
    seed: int,
    recorded: dict[str, str],
    embeddings_fp: str,
    verify_rebuild: bool,
    pending: list[Path],
) -> dict[str, Any]:
    manifest = pq.read_table(paths.manifest)
    a = assignment_from_manifest(manifest, inp)
    if verify_rebuild:
        differences = compare(manifest, manifest_table(build_assignment(inp, seed)))
        if differences:
            card_fp = recorded.get(f"embeddings/{inp.model}")
            cause = (
                "the same embeddings: a code change"
                if card_fp == embeddings_fp
                else "different embeddings"
            )
            raise ManifestMismatch(
                f"a rebuild disagrees with the manifest on {len(differences)} rows ({cause}; embedding fingerprint "
                f"card {card_fp}, now {embeddings_fp}). First rows:\n"
                + "\n".join(differences[:10])
            )
    _, report = run_checks(inp, a)
    write_split_files(paths, inp, a, pending)
    return {
        "mode": "manifest",
        "verified_rebuild": verify_rebuild,
        "seed": seed,
        "counts": _counts(a),
        "leakage": report.as_dict(),
    }
