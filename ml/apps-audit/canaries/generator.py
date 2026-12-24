"""Seeded synthetic canaries for ML 1 deletion audits (generator v0).

A canary is one synthetic user, one synthetic document and one unique marker string that
will be written into that document. Everything is derived from the seed with SHA-256 and
name-based UUIDs (version 5), so the same seed gives the same canaries on any machine.
No random numbers, clock, network or real identifiers are used.

Kinds of canary:
  target            planted, then deleted through the app; should disappear
  retained          planted and never deleted; must survive (catches over-deletion)
  negative_control  reserved but never planted; any hit means the scan is contaminated

Python 3.11 standard library only.
"""
from __future__ import annotations

import dataclasses
import hashlib
import re
import uuid

GENERATOR = "ml1-canary-v0"
KINDS = ("target", "retained", "negative_control")
# Name-based UUIDs need a namespace. ".invalid" is a reserved domain, so it belongs to nobody.
NAMESPACE = uuid.uuid5(uuid.NAMESPACE_DNS, "canaries.ml1.invalid")
# Lowercase letters and digits only: no spaces or punctuation, safe as raw bytes. Whether a
# tool keeps a marker as one token depends on that tool's tokenizer; check it per app.
MARKER_PREFIX = "ml1canary"
MARKER_RE = re.compile(r"ml1canary[0-9a-f]{32}")
MAX_SEED = 2**63 - 1
MAX_PER_KIND = 1000
ID_FIELDS = ("canary_id", "synthetic_user_id", "synthetic_document_id", "marker")


class CanaryCollisionError(ValueError):
    """Two canaries share an identifier or a marker."""


@dataclasses.dataclass(frozen=True)
class Canary:
    canary_id: str
    kind: str
    index: int
    synthetic_user_id: str
    synthetic_document_id: str
    marker: str
    marker_sha256: str
    plant: bool  # False only for negative controls: never send them to an app

    def to_dict(self) -> dict[str, object]:
        return dataclasses.asdict(self)


def _derivation_name(seed: int, kind: str, index: int, part: str) -> str:
    return f"{GENERATOR}/seed={seed}/{kind}/{index}/{part}"


def derive_id(seed: int, kind: str, index: int, part: str) -> str:
    return str(uuid.uuid5(NAMESPACE, _derivation_name(seed, kind, index, part)))


def derive_marker(seed: int, kind: str, index: int) -> str:
    digest = hashlib.sha256(_derivation_name(seed, kind, index, "marker").encode("ascii")).hexdigest()
    return MARKER_PREFIX + digest[:32]


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def make_canary(seed: int, kind: str, index: int) -> Canary:
    marker = derive_marker(seed, kind, index)
    return Canary(
        canary_id=derive_id(seed, kind, index, "canary"),
        kind=kind,
        index=index,
        synthetic_user_id=derive_id(seed, kind, index, "user"),
        synthetic_document_id=derive_id(seed, kind, index, "document"),
        marker=marker,
        marker_sha256=sha256_text(marker),
        plant=kind != "negative_control",
    )


def validate_seed(seed: object) -> int:
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= MAX_SEED:
        raise ValueError(f"seed must be a whole number from 0 to {MAX_SEED}")
    return seed


def validate_count(count: object, kind: str) -> int:
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= MAX_PER_KIND:
        raise ValueError(f"number of {kind} canaries must be a whole number from 1 to {MAX_PER_KIND}")
    return count


def check_unique(canaries: list[Canary]) -> None:
    """Reject any identifier or marker used twice, in any field. Values are never echoed."""
    first_use: dict[str, str] = {}
    for canary in canaries:
        for field in ID_FIELDS:
            value = getattr(canary, field)
            where = f"{field} of {canary.kind} #{canary.index}"
            if value in first_use:
                raise CanaryCollisionError(f"{where} repeats the {first_use[value]}")
            first_use[value] = where


def generate(seed: int, targets: int = 1, retained: int = 1, negative_controls: int = 1) -> list[Canary]:
    """Return the canaries for this seed: targets first, then retained, then negative controls.

    Canary number i of a kind depends only on the seed, the kind and i, so asking for more
    canaries keeps the earlier ones unchanged.
    """
    validate_seed(seed)
    counts = dict(zip(KINDS, (targets, retained, negative_controls)))
    for kind, count in counts.items():
        validate_count(count, kind)
    canaries = [make_canary(seed, kind, index) for kind in KINDS for index in range(counts[kind])]
    check_unique(canaries)
    return canaries
