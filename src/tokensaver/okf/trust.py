"""Which concepts may be used, and how a retired concept leads to its replacement."""

from datetime import datetime

from tokensaver.okf.bundle import Bundle, Concept

USABLE_STATUSES = frozenset({"stable"})


def has_current_human_verification(concept: Concept) -> bool:
    """A `human:` verification not older than `generated.at` (any time counts without `generated`)."""
    generated_at = concept.generated.at if concept.generated else None
    for event in concept.verified:
        if not event.by.startswith("human:") or event.at is None:
            continue
        if generated_at is None or event.at >= generated_at:
            return True
    return False


def is_usable(concept: Concept, now: datetime) -> bool:
    """True only when every condition holds.

    The concept has a current `human:` verification, `verified.lock` maps it to its current
    content hash, its status is `stable` (or absent), and `now` is before a `stale_after` that
    parses. A draft, a deprecated or unknown status, a missing or different locked hash, and a
    missing or unparseable `stale_after` each make it unusable.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return (
        has_current_human_verification(concept)
        and concept.locked_hash is not None
        and concept.locked_hash == concept.content_hash
        and concept.status in USABLE_STATUSES
        and concept.stale_after is not None
        and now < concept.stale_after
    )


def resolve(bundle: Bundle, concept_id: str) -> Concept | None:
    """Follow `superseded_by` from deprecated concepts to the first one that is not deprecated.

    A concept that is not deprecated resolves to itself. A missing target, a cycle, or a
    deprecated concept without `superseded_by` resolves to `None`. Usability is not checked:
    callers check `is_usable` on the result.
    """
    seen: set[str] = set()
    current = bundle.get(concept_id)
    while current is not None:
        if current.status != "deprecated":
            return current
        if current.id in seen or current.superseded_by is None:
            return None
        seen.add(current.id)
        current = bundle.get(current.superseded_by)
    return None
