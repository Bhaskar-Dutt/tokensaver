"""The live/static label of each Bitext intent (`config/live_data_intents.yaml`)."""

from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal

import yaml

DEFAULT_PATH = Path("config/live_data_intents.yaml")

type Label = Literal["live", "static"]
LABELS: tuple[Label, ...] = ("live", "static")


class IntentLabelError(ValueError):
    """The intent label file is malformed or does not cover the known intents exactly once."""


def load_intent_labels(path: Path, known_intents: Iterable[str]) -> dict[str, Label]:
    """Every known intent mapped to `live` or `static`.

    Raises `IntentLabelError` naming the intents that are unlabelled, labelled more than once,
    or not among `known_intents`.
    """
    try:
        document: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise IntentLabelError(
            f"cannot read the intent labels in {path}: {exc}"
        ) from exc
    if not isinstance(document, dict) or set(document) - set(LABELS):
        raise IntentLabelError(f"{path} must hold only the lists `live` and `static`")

    labels: dict[str, Label] = {}
    duplicated: set[str] = set()
    for label in LABELS:
        for entry in document.get(label) or []:
            if not isinstance(entry, dict) or not isinstance(entry.get("intent"), str):
                raise IntentLabelError(
                    f"{path}: every `{label}` entry needs an `intent` name (got {entry!r})"
                )
            intent = entry["intent"]
            if intent in labels:
                duplicated.add(intent)
            labels[intent] = label

    known = set(known_intents)
    problems = []
    if missing := sorted(known - set(labels)):
        problems.append(f"unlabelled: {', '.join(missing)}")
    if duplicated:
        problems.append(f"labelled more than once: {', '.join(sorted(duplicated))}")
    if unknown := sorted(set(labels) - known):
        problems.append(f"not a Bitext intent: {', '.join(unknown)}")
    if problems:
        raise IntentLabelError(f"{path}: " + "; ".join(problems))
    return labels
