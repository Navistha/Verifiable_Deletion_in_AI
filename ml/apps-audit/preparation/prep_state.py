"""Offline preparation-state machine bound to explicit gate evidence (ML1 P05F2 v2).

Python 3.11 standard library only. Models the future runtime preparation lifecycle
without executing Docker, Compose, filesystem mutations, or network operations.
Positive forward transitions require explicit `evidence_ok=True` (strict bool).
`execution_authorized` is permanently False.
"""
from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable, Mapping
from typing import Any

import prep_model as pm
import prep_qualify as pq

PREP_STATES = (
    "planned",
    "identity_verified",
    "storage_gated",
    "compose_verified",
    "baseline_frozen",
    "clones_prepared",
    "pair_qualified",
    "blocked_storage",
    "blocked_conflict",
    "blocked_evidence",
    "source_immutability_failed",
    "aborted",
)

FORWARD_STATES = frozenset({
    "identity_verified",
    "storage_gated",
    "compose_verified",
    "baseline_frozen",
    "clones_prepared",
    "pair_qualified",
})

TERMINAL_PREP_STATES = frozenset({
    "pair_qualified",
    "blocked_storage",
    "blocked_conflict",
    "blocked_evidence",
    "source_immutability_failed",
    "aborted",
})

ALLOWED_PREP_TRANSITIONS: dict[str, frozenset[str]] = {
    "planned": frozenset({"identity_verified", "blocked_conflict", "blocked_evidence", "aborted"}),
    "identity_verified": frozenset({"storage_gated", "blocked_storage", "blocked_conflict", "aborted"}),
    "storage_gated": frozenset({"compose_verified", "blocked_storage", "blocked_evidence", "blocked_conflict", "aborted"}),
    "compose_verified": frozenset({"baseline_frozen", "blocked_storage", "blocked_evidence", "source_immutability_failed", "aborted"}),
    "baseline_frozen": frozenset({"clones_prepared", "blocked_storage", "blocked_evidence", "source_immutability_failed", "aborted"}),
    "clones_prepared": frozenset({"pair_qualified", "blocked_storage", "blocked_evidence", "blocked_conflict", "source_immutability_failed", "aborted"}),
    "pair_qualified": frozenset(),
    "blocked_storage": frozenset(),
    "blocked_conflict": frozenset(),
    "blocked_evidence": frozenset(),
    "source_immutability_failed": frozenset(),
    "aborted": frozenset(),
}


class PreparationTransitionError(ValueError):
    """Raised when an invalid, unverified, or out-of-order preparation transition is requested."""


@dataclasses.dataclass(frozen=True)
class PrepTransitionEvent:
    seq: int
    from_state: str
    to_state: str
    monotonic_s: float
    reason_code: str
    evidence_ok: bool
    evidence_ref: str | None = None
    storage_stage_id: str | None = None
    free_gib: float | None = None


class PreparationStateMachine:
    """Strictly sequential offline tracker requiring explicit evidence for forward progression."""

    def __init__(self, pair_id: str, *, clock: Callable[[], float] = time.monotonic) -> None:
        if not isinstance(pair_id, str) or not pair_id:
            raise PreparationTransitionError("pair_id must be a non-empty string")
        self._pair_id = pair_id
        self._clock = clock
        self._state = "planned"
        self._events: list[PrepTransitionEvent] = []
        self._last_t: float | None = None

    @property
    def state(self) -> str:
        return self._state

    @property
    def events(self) -> tuple[PrepTransitionEvent, ...]:
        return tuple(self._events)

    def transition(
        self,
        to_state: str,
        reason_code: str,
        *,
        evidence_ok: bool = False,
        evidence_ref: str | None = None,
        storage_stage_id: str | None = None,
        free_gib: float | None = None,
    ) -> PrepTransitionEvent:
        if to_state not in ALLOWED_PREP_TRANSITIONS:
            raise PreparationTransitionError(f"unknown preparation state: {to_state}")
        if self._state in TERMINAL_PREP_STATES:
            raise PreparationTransitionError(f"cannot transition out of terminal state: {self._state}")
        if to_state not in ALLOWED_PREP_TRANSITIONS[self._state]:
            raise PreparationTransitionError(f"illegal preparation transition: {self._state} -> {to_state}")
        if not isinstance(reason_code, str) or not reason_code:
            raise PreparationTransitionError("reason_code must be a non-empty string")
        if not isinstance(evidence_ok, bool):
            raise PreparationTransitionError("evidence_ok must be a strict boolean")
        if to_state in FORWARD_STATES and evidence_ok is not True:
            raise PreparationTransitionError(f"forward transition to {to_state} requires evidence_ok=True")
        now = float(self._clock())
        if self._last_t is not None and now < self._last_t:
            raise PreparationTransitionError("monotonic clock regression detected")
        self._last_t = now
        ev = PrepTransitionEvent(
            seq=len(self._events) + 1,
            from_state=self._state,
            to_state=to_state,
            monotonic_s=now,
            reason_code=reason_code,
            evidence_ok=evidence_ok,
            evidence_ref=evidence_ref,
            storage_stage_id=storage_stage_id,
            free_gib=free_gib,
        )
        self._events.append(ev)
        self._state = to_state
        return ev

    def summary(self) -> dict[str, Any]:
        offline_verified = self._state in ("baseline_frozen", "clones_prepared", "pair_qualified")
        return {
            "format": pm.PREP_FORMAT,
            "schema_version": pm.PREP_SCHEMA_VERSION,
            "section": "preparation_state",
            "pair_id": self._pair_id,
            "state": self._state,
            "terminal": self._state in TERMINAL_PREP_STATES,
            "pair_qualified": self._state == "pair_qualified",
            "execution_authorized": False,
            "commands_executed": [],
            "resource_status": {
                "planned_resources_only": not offline_verified,
                "offline_prep_manifests_verified": offline_verified,
                "physical_runtime_volumes_materialized": False,
                "containers_started": False,
            },
            "transition_count": len(self._events),
            "transitions": [dataclasses.asdict(e) for e in self._events],
        }


def advance_from_prep_report(
    sm: PreparationStateMachine,
    prep_report: Any,
    *,
    expected_pair_id: str | None = None,
) -> dict[str, Any]:
    """Drive `PreparationStateMachine` strictly via shared `pq.validate_preparation_report`."""
    if not isinstance(prep_report, Mapping) or prep_report.get("format") != pm.PREP_FORMAT or prep_report.get("schema_version") != pm.PREP_SCHEMA_VERSION:
        sm.transition("blocked_evidence", "invalid_prep_report_schema", evidence_ok=False)
        return sm.summary()
    id_blk = prep_report.get("identity")
    verdicts = prep_report.get("verdicts")
    if not isinstance(verdicts, Mapping) or not isinstance(id_blk, Mapping):
        sm.transition("blocked_evidence", "missing_prep_verdicts_or_identity", evidence_ok=False)
        return sm.summary()
    if verdicts.get("identity_ok") is not True or id_blk.get("identity_ok") is not True:
        sm.transition("blocked_conflict", "identity_not_ok", evidence_ok=False)
        return sm.summary()
    if expected_pair_id is not None and id_blk.get("pair_id") != expected_pair_id:
        sm.transition("blocked_conflict", "prep_report_pair_id_mismatch", evidence_ok=False)
        return sm.summary()
    sm.transition("identity_verified", "identity_ok", evidence_ok=True, evidence_ref="prep_report.identity")
    stg_blk = prep_report.get("storage")
    if verdicts.get("storage_gate_ok") is not True or not isinstance(stg_blk, Mapping) or stg_blk.get("storage_gate_ok") is not True:
        sm.transition("blocked_storage", "storage_gate_failed", evidence_ok=False)
        return sm.summary()
    sm.transition("storage_gated", "storage_gate_ok", evidence_ok=True, evidence_ref="prep_report.storage")
    cmp_blk = prep_report.get("compose")
    if verdicts.get("compose_pair_ok") is not True or not isinstance(cmp_blk, Mapping) or cmp_blk.get("compose_pair_ok") is not True:
        sm.transition("blocked_conflict", "compose_pair_failed", evidence_ok=False)
        return sm.summary()
    sm.transition("compose_verified", "compose_pair_ok", evidence_ok=True, evidence_ref="prep_report.compose")
    if verdicts.get("source_immutability_ok") is not True:
        sm.transition("source_immutability_failed", "source_immutability_failed", evidence_ok=False)
        return sm.summary()
    if verdicts.get("archive_structural_valid") is not True or verdicts.get("provenance_ok") is not True:
        sm.transition("blocked_evidence", "archive_or_provenance_failed", evidence_ok=False)
        return sm.summary()
    sm.transition("baseline_frozen", "baseline_archive_and_m0_ok", evidence_ok=True, evidence_ref="prep_report.provenance")
    c_blk = prep_report.get("control")
    d_blk = prep_report.get("treatment")
    if (
        not isinstance(c_blk, Mapping)
        or not isinstance(d_blk, Mapping)
        or c_blk.get("branch_eligible") is not True
        or d_blk.get("branch_eligible") is not True
        or verdicts.get("control_branch_eligible") is not True
        or verdicts.get("treatment_branch_eligible") is not True
    ):
        sm.transition("blocked_evidence", "branch_clone_not_eligible", evidence_ok=False)
        return sm.summary()
    sm.transition("clones_prepared", "both_clones_verified_against_m0", evidence_ok=True, evidence_ref="prep_report.control+treatment")
    report_ok, report_errs = pq.validate_preparation_report(prep_report, expected_pair_id=expected_pair_id)
    if report_ok:
        sm.transition("pair_qualified", "matched_pair_eligible", evidence_ok=True, evidence_ref="prep_report.validated")
    else:
        sm.transition("blocked_evidence", f"prep_report_validation_failed:{','.join(report_errs[:3])}", evidence_ok=False)
    return sm.summary()
