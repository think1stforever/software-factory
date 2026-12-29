from __future__ import annotations

import ast
import hashlib
import json
import random
import re
import tomllib
from collections import deque
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Generic, TypeVar

from sf_gates.common import HOME_DIR, resolve_harness_home, resolve_tool_bin, run_cmd
from sf_gates.dod import evaluate_dod

StateT = TypeVar("StateT")
EventT = TypeVar("EventT", bound=Enum)


class DodEvent(str, Enum):
    SUBMIT_VAGUE = "submit_vague"
    SUBMIT_CONCRETE = "submit_concrete"
    REFINE_CONCRETE = "refine_concrete"
    LOCK = "lock"
    REQUEST_MUTATION = "request_mutation"
    SUBMIT_READONLY = "submit_readonly"


@dataclass(frozen=True)
class DodState:
    status: str = "uninitialized"
    source: str = "none"
    has_concrete_criteria: bool = False
    is_readonly: bool = False
    mutation_permitted: bool = False


def dod_init() -> DodState:
    return DodState()


def dod_enabled_events(state: DodState) -> tuple[DodEvent, ...]:
    events: list[DodEvent] = [
        DodEvent.SUBMIT_VAGUE,
        DodEvent.SUBMIT_CONCRETE,
        DodEvent.SUBMIT_READONLY,
        DodEvent.REQUEST_MUTATION,
    ]
    if state.status in {"needs_refinement", "ready"}:
        events.append(DodEvent.REFINE_CONCRETE)
    if state.status in {"needs_refinement", "ready", "locked", "readonly_locked"}:
        events.append(DodEvent.LOCK)
    return tuple(events)


def dod_step(state: DodState, event: DodEvent) -> DodState:
    if event is DodEvent.SUBMIT_VAGUE:
        return DodState(
            status="needs_refinement",
            source="vague",
            has_concrete_criteria=False,
            is_readonly=False,
            mutation_permitted=False,
        )
    if event is DodEvent.SUBMIT_CONCRETE:
        return DodState(
            status="ready",
            source="explicit",
            has_concrete_criteria=True,
            is_readonly=False,
            mutation_permitted=False,
        )
    if event is DodEvent.SUBMIT_READONLY:
        return DodState(
            status="readonly_locked",
            source="explicit",
            has_concrete_criteria=True,
            is_readonly=True,
            mutation_permitted=False,
        )
    if event is DodEvent.REFINE_CONCRETE:
        if state.status in {"needs_refinement", "ready"} and not state.is_readonly:
            return DodState(
                status="ready",
                source="refined",
                has_concrete_criteria=True,
                is_readonly=False,
                mutation_permitted=False,
            )
        return state
    if event is DodEvent.LOCK:
        if state.is_readonly:
            return DodState(
                status="readonly_locked",
                source=state.source,
                has_concrete_criteria=state.has_concrete_criteria,
                is_readonly=True,
                mutation_permitted=False,
            )
        if state.has_concrete_criteria and state.source != "vague":
            return DodState(
                status="locked",
                source=state.source,
                has_concrete_criteria=True,
                is_readonly=False,
                mutation_permitted=state.mutation_permitted,
            )
        return state
    if event is DodEvent.REQUEST_MUTATION:
        if state.status == "locked" and not state.is_readonly and state.has_concrete_criteria:
            return DodState(
                status=state.status,
                source=state.source,
                has_concrete_criteria=state.has_concrete_criteria,
                is_readonly=False,
                mutation_permitted=True,
            )
        return DodState(
            status=state.status,
            source=state.source,
            has_concrete_criteria=state.has_concrete_criteria,
            is_readonly=state.is_readonly,
            mutation_permitted=False,
        )
    return state


def dod_invariants(state: DodState) -> list[str]:
    violations: list[str] = []
    if state.mutation_permitted and not (
        state.status == "locked" and not state.is_readonly and state.has_concrete_criteria
    ):
        violations.append(f"Inv_NoMutationUnlessLocked violated: {state}")
    if state.source == "vague" and state.status == "locked":
        violations.append(f"Inv_VagueNeverLocked violated: {state}")
    if state.is_readonly and state.mutation_permitted:
        violations.append(f"Inv_ReadonlyNeverMutates violated: {state}")
    return violations


def dod_transition_invariants(prev: DodState, event: DodEvent, nxt: DodState) -> list[str]:
    violations: list[str] = []
    if event is DodEvent.SUBMIT_VAGUE and nxt.status == "locked":
        violations.append(f"Transition Inv_VagueNeverLocked violated on {event.value}: {prev} -> {nxt}")
    if event is DodEvent.SUBMIT_READONLY and nxt.mutation_permitted:
        violations.append(f"Transition Inv_ReadonlyNeverMutates violated on {event.value}: {prev} -> {nxt}")
    return violations


class WaveEvent(str, Enum):
    INIT_WAVE = "init_wave"
    RUN_GATES_PASS = "run_gates_pass"
    RUN_GATES_FAIL = "run_gates_fail"
    ASSIGN_SELF_REVIEWER = "assign_self_reviewer"
    REVIEW_APPROVE_CURRENT_SHA = "review_approve_current_sha"
    REVIEW_REQUEST_CHANGES = "review_request_changes"
    MUTATE_CODE_NEW_SHA = "mutate_code_new_sha"
    REWORK_STEP = "rework_step"
    FINALIZE_WAVE = "finalize_wave"
    FAIL_WAVE = "fail_wave"


@dataclass(frozen=True)
class WaveState:
    phase: str = "uninitialized"
    attempt_count: int = 0
    rework_round: int = 0
    max_reworks: int = 3
    local_review_round: int = 0
    max_local_review_rounds: int = 2
    dod_locked: bool = False
    gates_green: bool = False
    reviewer_is_author: bool = False
    review_verdict: str = "none"
    head_sha: int = 0
    reviewed_sha: int = -1


def wave_init() -> WaveState:
    return WaveState()


def wave_enabled_events(state: WaveState) -> tuple[WaveEvent, ...]:
    if state.phase == "uninitialized":
        return (WaveEvent.INIT_WAVE,)
    if state.phase in {"finalized", "failed"}:
        return ()
    return (
        WaveEvent.RUN_GATES_PASS,
        WaveEvent.RUN_GATES_FAIL,
        WaveEvent.ASSIGN_SELF_REVIEWER,
        WaveEvent.REVIEW_APPROVE_CURRENT_SHA,
        WaveEvent.REVIEW_REQUEST_CHANGES,
        WaveEvent.MUTATE_CODE_NEW_SHA,
        WaveEvent.REWORK_STEP,
        WaveEvent.FINALIZE_WAVE,
        WaveEvent.FAIL_WAVE,
    )


def wave_step(state: WaveState, event: WaveEvent) -> WaveState:
    if event is WaveEvent.INIT_WAVE:
        if state.phase != "uninitialized":
            return state
        return WaveState(
            phase="implementing",
            attempt_count=1,
            rework_round=0,
            max_reworks=min(state.max_reworks, 3),
            local_review_round=0,
            max_local_review_rounds=min(state.max_local_review_rounds, 2),
            dod_locked=True,
            gates_green=False,
            reviewer_is_author=False,
            review_verdict="none",
            head_sha=1,
            reviewed_sha=-1,
        )
    if state.phase in {"uninitialized", "finalized", "failed"}:
        return state
    if event is WaveEvent.RUN_GATES_PASS:
        return WaveState(
            phase="review_ready",
            attempt_count=state.attempt_count,
            rework_round=state.rework_round,
            max_reworks=state.max_reworks,
            local_review_round=state.local_review_round,
            max_local_review_rounds=state.max_local_review_rounds,
            dod_locked=state.dod_locked,
            gates_green=True,
            reviewer_is_author=False,
            review_verdict=state.review_verdict if state.reviewed_sha == state.head_sha else "none",
            head_sha=state.head_sha,
            reviewed_sha=state.reviewed_sha,
        )
    if event is WaveEvent.RUN_GATES_FAIL:
        return WaveState(
            phase="gates_failed",
            attempt_count=state.attempt_count,
            rework_round=state.rework_round,
            max_reworks=state.max_reworks,
            local_review_round=state.local_review_round,
            max_local_review_rounds=state.max_local_review_rounds,
            dod_locked=state.dod_locked,
            gates_green=False,
            reviewer_is_author=False,
            review_verdict="none",
            head_sha=state.head_sha,
            reviewed_sha=-1,
        )
    if event is WaveEvent.ASSIGN_SELF_REVIEWER:
        return state
    if event is WaveEvent.REVIEW_APPROVE_CURRENT_SHA:
        if (
            state.gates_green
            and not state.reviewer_is_author
            and state.local_review_round < state.max_local_review_rounds
        ):
            return WaveState(
                phase="approved",
                attempt_count=state.attempt_count,
                rework_round=state.rework_round,
                max_reworks=state.max_reworks,
                local_review_round=state.local_review_round + 1,
                max_local_review_rounds=state.max_local_review_rounds,
                dod_locked=state.dod_locked,
                gates_green=True,
                reviewer_is_author=False,
                review_verdict="approved",
                head_sha=state.head_sha,
                reviewed_sha=state.head_sha,
            )
        return state
    if event is WaveEvent.REVIEW_REQUEST_CHANGES:
        if state.gates_green and not state.reviewer_is_author:
            if state.local_review_round < state.max_local_review_rounds:
                return WaveState(
                    phase="changes_requested",
                    attempt_count=state.attempt_count,
                    rework_round=state.rework_round,
                    max_reworks=state.max_reworks,
                    local_review_round=state.local_review_round + 1,
                    max_local_review_rounds=state.max_local_review_rounds,
                    dod_locked=state.dod_locked,
                    gates_green=state.gates_green,
                    reviewer_is_author=False,
                    review_verdict="rework",
                    head_sha=state.head_sha,
                    reviewed_sha=state.head_sha,
                )
            return WaveState(
                phase="failed",
                attempt_count=state.attempt_count,
                rework_round=state.rework_round,
                max_reworks=state.max_reworks,
                local_review_round=state.local_review_round,
                max_local_review_rounds=state.max_local_review_rounds,
                dod_locked=state.dod_locked,
                gates_green=False,
                reviewer_is_author=False,
                review_verdict="exhausted",
                head_sha=state.head_sha,
                reviewed_sha=state.reviewed_sha,
            )
        return state
    if event is WaveEvent.MUTATE_CODE_NEW_SHA:
        next_sha = (state.head_sha % 5) + 1
        return WaveState(
            phase="implementing",
            attempt_count=state.attempt_count,
            rework_round=state.rework_round,
            max_reworks=state.max_reworks,
            local_review_round=state.local_review_round,
            max_local_review_rounds=state.max_local_review_rounds,
            dod_locked=state.dod_locked,
            gates_green=False,
            reviewer_is_author=False,
            review_verdict="none",
            head_sha=next_sha,
            reviewed_sha=-1,
        )
    if event is WaveEvent.REWORK_STEP:
        if state.rework_round >= state.max_reworks:
            return WaveState(
                phase="failed",
                attempt_count=state.attempt_count,
                rework_round=state.rework_round,
                max_reworks=state.max_reworks,
                local_review_round=state.local_review_round,
                max_local_review_rounds=state.max_local_review_rounds,
                dod_locked=state.dod_locked,
                gates_green=False,
                reviewer_is_author=False,
                review_verdict="exhausted",
                head_sha=state.head_sha,
                reviewed_sha=-1,
            )
        next_sha = (state.head_sha % 5) + 1
        return WaveState(
            phase="implementing",
            attempt_count=min(state.attempt_count + 1, 6),
            rework_round=state.rework_round + 1,
            max_reworks=state.max_reworks,
            local_review_round=state.local_review_round,
            max_local_review_rounds=state.max_local_review_rounds,
            dod_locked=state.dod_locked,
            gates_green=False,
            reviewer_is_author=False,
            review_verdict="none",
            head_sha=next_sha,
            reviewed_sha=-1,
        )
    if event is WaveEvent.FINALIZE_WAVE:
        if (
            state.dod_locked
            and state.gates_green
            and not state.reviewer_is_author
            and state.review_verdict == "approved"
            and state.reviewed_sha == state.head_sha
        ):
            return WaveState(
                phase="finalized",
                attempt_count=state.attempt_count,
                rework_round=state.rework_round,
                max_reworks=state.max_reworks,
                local_review_round=state.local_review_round,
                max_local_review_rounds=state.max_local_review_rounds,
                dod_locked=state.dod_locked,
                gates_green=True,
                reviewer_is_author=False,
                review_verdict="approved",
                head_sha=state.head_sha,
                reviewed_sha=state.reviewed_sha,
            )
        return state
    if event is WaveEvent.FAIL_WAVE:
        return WaveState(
            phase="failed",
            attempt_count=state.attempt_count,
            rework_round=state.rework_round,
            max_reworks=state.max_reworks,
            local_review_round=state.local_review_round,
            max_local_review_rounds=state.max_local_review_rounds,
            dod_locked=state.dod_locked,
            gates_green=state.gates_green,
            reviewer_is_author=state.reviewer_is_author,
            review_verdict=state.review_verdict,
            head_sha=state.head_sha,
            reviewed_sha=state.reviewed_sha,
        )
    return state


def wave_invariants(state: WaveState) -> list[str]:
    violations: list[str] = []
    if state.local_review_round > state.max_local_review_rounds or state.local_review_round > 2:
        violations.append(f"Inv_BoundedLocalReview violated: {state}")
    if state.rework_round > state.max_reworks or state.rework_round > 3:
        violations.append(f"Inv_BoundedRework violated: {state}")
    if state.phase == "finalized" and state.reviewer_is_author:
        violations.append(f"Inv_NoSelfReview violated: {state}")
    if state.phase == "finalized" and not (
        state.dod_locked
        and state.gates_green
        and state.review_verdict == "approved"
        and state.reviewed_sha == state.head_sha
    ):
        violations.append(f"Inv_FinalizedRequiresCurrentShaAndGates violated: {state}")
    return violations


def wave_transition_invariants(prev: WaveState, event: WaveEvent, nxt: WaveState) -> list[str]:
    violations: list[str] = []
    if event is WaveEvent.ASSIGN_SELF_REVIEWER and nxt.reviewer_is_author:
        violations.append(f"Transition Inv_NoSelfReview violated on {event.value}: {prev} -> {nxt}")
    if event is WaveEvent.MUTATE_CODE_NEW_SHA and nxt.reviewed_sha == nxt.head_sha:
        violations.append(f"Transition stale SHA invalidation violated on {event.value}: {prev} -> {nxt}")
    return violations


class PrEvent(str, Enum):
    PUSH_COMMIT = "push_commit"
    REQUEST_COPILOT_REVIEW = "request_copilot_review"
    COPILOT_REVIEW_LANDS_CLEAN = "copilot_review_lands_clean"
    COPILOT_REVIEW_LANDS_WITH_FINDINGS = "copilot_review_lands_with_findings"
    FIX_AND_PUSH_NEW_COMMIT = "fix_and_push_new_commit"
    RESOLVE_THREADS_GRAPHQL = "resolve_threads_graphql"
    CI_PASSES = "ci_passes"
    CI_FAILS = "ci_fails"
    ATTEMPT_PAUSE_MID_LOOP = "attempt_pause_mid_loop"
    ATTEMPT_MERGE = "attempt_merge"


@dataclass(frozen=True)
class PrState:
    phase: str = "open"
    head_oid: int = 1
    copilot_reviewed_oid: int = 0
    unresolved_threads: int = 0
    details_findings: int = 0
    top_level_actionable: int = 0
    ci_green: bool = False
    copilot_requested_for_oid: int = 0
    paused_mid_loop: bool = False
    forbid_pausing_mid_loop: bool = True


def pr_init() -> PrState:
    return PrState()


def pr_enabled_events(state: PrState) -> tuple[PrEvent, ...]:
    if state.phase == "merged":
        return ()
    return (
        PrEvent.PUSH_COMMIT,
        PrEvent.REQUEST_COPILOT_REVIEW,
        PrEvent.COPILOT_REVIEW_LANDS_CLEAN,
        PrEvent.COPILOT_REVIEW_LANDS_WITH_FINDINGS,
        PrEvent.FIX_AND_PUSH_NEW_COMMIT,
        PrEvent.RESOLVE_THREADS_GRAPHQL,
        PrEvent.CI_PASSES,
        PrEvent.CI_FAILS,
        PrEvent.ATTEMPT_PAUSE_MID_LOOP,
        PrEvent.ATTEMPT_MERGE,
    )


def pr_step(state: PrState, event: PrEvent) -> PrState:
    if state.phase == "merged":
        return state
    if event is PrEvent.PUSH_COMMIT:
        next_oid = (state.head_oid % 4) + 1
        return PrState(
            phase="awaiting_copilot",
            head_oid=next_oid,
            copilot_reviewed_oid=0,
            unresolved_threads=state.unresolved_threads,
            details_findings=state.details_findings,
            top_level_actionable=state.top_level_actionable,
            ci_green=False,
            copilot_requested_for_oid=0,
            paused_mid_loop=False,
            forbid_pausing_mid_loop=state.forbid_pausing_mid_loop,
        )
    if event is PrEvent.REQUEST_COPILOT_REVIEW:
        return PrState(
            phase="polling_copilot",
            head_oid=state.head_oid,
            copilot_reviewed_oid=state.copilot_reviewed_oid,
            unresolved_threads=state.unresolved_threads,
            details_findings=state.details_findings,
            top_level_actionable=state.top_level_actionable,
            ci_green=state.ci_green,
            copilot_requested_for_oid=state.head_oid,
            paused_mid_loop=False,
            forbid_pausing_mid_loop=state.forbid_pausing_mid_loop,
        )
    if event is PrEvent.COPILOT_REVIEW_LANDS_CLEAN:
        if state.copilot_requested_for_oid != state.head_oid:
            return state
        return PrState(
            phase="copilot_clean",
            head_oid=state.head_oid,
            copilot_reviewed_oid=state.head_oid,
            unresolved_threads=state.unresolved_threads,
            details_findings=0,
            top_level_actionable=0,
            ci_green=state.ci_green,
            copilot_requested_for_oid=state.copilot_requested_for_oid,
            paused_mid_loop=False,
            forbid_pausing_mid_loop=state.forbid_pausing_mid_loop,
        )
    if event is PrEvent.COPILOT_REVIEW_LANDS_WITH_FINDINGS:
        if state.copilot_requested_for_oid != state.head_oid:
            return state
        return PrState(
            phase="needs_fix",
            head_oid=state.head_oid,
            copilot_reviewed_oid=state.head_oid,
            unresolved_threads=min(state.unresolved_threads + 1, 2),
            details_findings=1,
            top_level_actionable=1,
            ci_green=state.ci_green,
            copilot_requested_for_oid=state.copilot_requested_for_oid,
            paused_mid_loop=False,
            forbid_pausing_mid_loop=state.forbid_pausing_mid_loop,
        )
    if event is PrEvent.FIX_AND_PUSH_NEW_COMMIT:
        next_oid = (state.head_oid % 4) + 1
        return PrState(
            phase="awaiting_copilot",
            head_oid=next_oid,
            copilot_reviewed_oid=0,
            unresolved_threads=state.unresolved_threads,
            details_findings=0,
            top_level_actionable=0,
            ci_green=False,
            copilot_requested_for_oid=0,
            paused_mid_loop=False,
            forbid_pausing_mid_loop=state.forbid_pausing_mid_loop,
        )
    if event is PrEvent.RESOLVE_THREADS_GRAPHQL:
        return PrState(
            phase=state.phase,
            head_oid=state.head_oid,
            copilot_reviewed_oid=state.copilot_reviewed_oid,
            unresolved_threads=0,
            details_findings=state.details_findings,
            top_level_actionable=state.top_level_actionable,
            ci_green=state.ci_green,
            copilot_requested_for_oid=state.copilot_requested_for_oid,
            paused_mid_loop=False,
            forbid_pausing_mid_loop=state.forbid_pausing_mid_loop,
        )
    if event is PrEvent.CI_PASSES:
        return PrState(
            phase=state.phase,
            head_oid=state.head_oid,
            copilot_reviewed_oid=state.copilot_reviewed_oid,
            unresolved_threads=state.unresolved_threads,
            details_findings=state.details_findings,
            top_level_actionable=state.top_level_actionable,
            ci_green=True,
            copilot_requested_for_oid=state.copilot_requested_for_oid,
            paused_mid_loop=False,
            forbid_pausing_mid_loop=state.forbid_pausing_mid_loop,
        )
    if event is PrEvent.CI_FAILS:
        return PrState(
            phase="ci_failed",
            head_oid=state.head_oid,
            copilot_reviewed_oid=state.copilot_reviewed_oid,
            unresolved_threads=state.unresolved_threads,
            details_findings=state.details_findings,
            top_level_actionable=state.top_level_actionable,
            ci_green=False,
            copilot_requested_for_oid=state.copilot_requested_for_oid,
            paused_mid_loop=False,
            forbid_pausing_mid_loop=state.forbid_pausing_mid_loop,
        )
    if event is PrEvent.ATTEMPT_PAUSE_MID_LOOP:
        if state.forbid_pausing_mid_loop:
            return state
        return PrState(
            phase="paused",
            head_oid=state.head_oid,
            copilot_reviewed_oid=state.copilot_reviewed_oid,
            unresolved_threads=state.unresolved_threads,
            details_findings=state.details_findings,
            top_level_actionable=state.top_level_actionable,
            ci_green=state.ci_green,
            copilot_requested_for_oid=state.copilot_requested_for_oid,
            paused_mid_loop=True,
            forbid_pausing_mid_loop=state.forbid_pausing_mid_loop,
        )
    if event is PrEvent.ATTEMPT_MERGE:
        if (
            state.copilot_reviewed_oid == state.head_oid
            and state.unresolved_threads == 0
            and state.details_findings == 0
            and state.top_level_actionable == 0
            and state.ci_green
        ):
            return PrState(
                phase="merged",
                head_oid=state.head_oid,
                copilot_reviewed_oid=state.copilot_reviewed_oid,
                unresolved_threads=0,
                details_findings=0,
                top_level_actionable=0,
                ci_green=True,
                copilot_requested_for_oid=state.copilot_requested_for_oid,
                paused_mid_loop=False,
                forbid_pausing_mid_loop=state.forbid_pausing_mid_loop,
            )
        return state
    return state


def pr_invariants(state: PrState) -> list[str]:
    violations: list[str] = []
    if state.phase == "merged" and not (
        state.copilot_reviewed_oid == state.head_oid
        and state.unresolved_threads == 0
        and state.details_findings == 0
        and state.top_level_actionable == 0
        and state.ci_green
    ):
        violations.append(f"Inv_MergeSafety violated: {state}")
    if state.paused_mid_loop:
        violations.append(f"Inv_ZeroMidLoopPause violated: {state}")
    return violations


def pr_transition_invariants(prev: PrState, event: PrEvent, nxt: PrState) -> list[str]:
    violations: list[str] = []
    if event in {PrEvent.PUSH_COMMIT, PrEvent.FIX_AND_PUSH_NEW_COMMIT}:
        if nxt.head_oid == prev.head_oid or nxt.copilot_reviewed_oid == nxt.head_oid:
            violations.append(
                f"Inv_PushInvalidatesStaleReview violated on {event.value}: {prev} -> {nxt}"
            )
    return violations


@dataclass(frozen=True)
class MachineSpec(Generic[StateT, EventT]):
    name: str
    init: Callable[[], StateT]
    enabled_events: Callable[[StateT], tuple[EventT, ...]]
    step: Callable[[StateT, EventT], StateT]
    invariants: Callable[[StateT], list[str]]
    transition_invariants: Callable[[StateT, EventT, StateT], list[str]]


def _explore_machine(
    spec: MachineSpec[StateT, EventT],
    *,
    max_depth: int,
    random_traces: int,
    seed: int,
) -> tuple[int, int, int, list[str]]:
    violations: list[str] = []
    initial = spec.init()
    for v in spec.invariants(initial):
        violations.append(f"[{spec.name}] {v}")

    visited: set[StateT] = {initial}
    queue: deque[tuple[StateT, int]] = deque([(initial, 0)])
    edges_verified = 0

    while queue:
        current, depth = queue.popleft()
        if depth >= max_depth:
            continue
        for event in spec.enabled_events(current):
            nxt = spec.step(current, event)
            edges_verified += 1
            for v in spec.transition_invariants(current, event, nxt):
                violations.append(f"[{spec.name}] {v}")
            if nxt not in visited:
                visited.add(nxt)
                for v in spec.invariants(nxt):
                    violations.append(f"[{spec.name}] {v}")
                queue.append((nxt, depth + 1))

    rng = random.Random(seed)
    traces_verified = 0
    for _ in range(max(0, random_traces)):
        current = spec.init()
        traces_verified += 1
        for _step in range(max_depth):
            enabled = spec.enabled_events(current)
            if not enabled:
                break
            event = rng.choice(enabled)
            nxt = spec.step(current, event)
            edges_verified += 1
            for v in spec.transition_invariants(current, event, nxt):
                violations.append(f"[{spec.name}] {v}")
            for v in spec.invariants(nxt):
                violations.append(f"[{spec.name}] {v}")
            current = nxt

    return len(visited), edges_verified, traces_verified, violations


def _verify_live_dod_evaluator() -> list[str]:
    violations: list[str] = []
    concrete_cases = [
        "pytest tests/test_gates.py must pass with 0 errors and sf-gates zero-comments must return exit code 0",
        "Returns status=200 and writes output.json with 0 violations",
    ]
    for case in concrete_cases:
        res = evaluate_dod(dod_text=case)
        if res.get("status") != "locked" or res.get("source") == "vague":
            violations.append(f"[dod_lifecycle.live] Expected concrete DoD to lock: {case!r} -> {res}")

    vague_cases = [
        "make it better",
        "clean things up and improve UX",
    ]
    for case in vague_cases:
        res = evaluate_dod(dod_text=case)
        if res.get("status") == "locked" or res.get("source") != "vague":
            violations.append(f"[dod_lifecycle.live] Expected vague DoD to stay unlocked: {case!r} -> {res}")

    readonly_res = evaluate_dod(prompt="inspect repo layout", is_readonly=True)
    if readonly_res.get("status") != "locked":
        violations.append(f"[dod_lifecycle.live] Expected readonly DoD to lock: {readonly_res}")
    return violations


def _verify_mutant_detection(*, max_depth: int) -> bool:
    def broken_pr_step(state: PrState, event: PrEvent) -> PrState:
        if event is PrEvent.ATTEMPT_MERGE:
            return PrState(
                phase="merged",
                head_oid=state.head_oid,
                copilot_reviewed_oid=state.copilot_reviewed_oid,
                unresolved_threads=state.unresolved_threads,
                details_findings=state.details_findings,
                top_level_actionable=state.top_level_actionable,
                ci_green=state.ci_green,
                copilot_requested_for_oid=state.copilot_requested_for_oid,
                paused_mid_loop=False,
                forbid_pausing_mid_loop=state.forbid_pausing_mid_loop,
            )
        return pr_step(state, event)

    mutant_spec = MachineSpec(
        name="pr_copilot_convergence_mutant",
        init=pr_init,
        enabled_events=pr_enabled_events,
        step=broken_pr_step,
        invariants=pr_invariants,
        transition_invariants=pr_transition_invariants,
    )
    _, _, _, mutant_violations = _explore_machine(
        mutant_spec,
        max_depth=min(max_depth, 4),
        random_traces=10,
        seed=7,
    )
    return len(mutant_violations) > 0


def _extract_toml_edges(states: dict[str, Any]) -> tuple[dict[str, list[tuple[str, str]]], list[str]]:
    edges: dict[str, list[tuple[str, str]]] = {name: [] for name in states}
    violations: list[str] = []
    state_names = set(states.keys())

    for state_name, cfg in states.items():
        if not isinstance(cfg, dict):
            continue
        for single_key in ("next", "on_ok", "target", "to"):
            nxt = cfg.get(single_key)
            if isinstance(nxt, str) and nxt.strip():
                if nxt not in state_names:
                    violations.append(
                        f"State {state_name} points {single_key}={nxt!r} to unknown state"
                    )
                else:
                    edges[state_name].append((single_key, nxt))
            elif isinstance(nxt, dict):
                target = nxt.get("target") or nxt.get("to")
                label = str(nxt.get("when") or nxt.get("on") or single_key)
                if isinstance(target, str) and target.strip():
                    if target not in state_names:
                        violations.append(
                            f"State {state_name} points {single_key}={target!r} to unknown state"
                        )
                    else:
                        edges[state_name].append((label, target))

        for mapping_key in ("route", "routes"):
            route = cfg.get(mapping_key)
            if isinstance(route, dict):
                for key, target in route.items():
                    if key == "on":
                        continue
                    if isinstance(target, str) and target.strip():
                        if target not in state_names:
                            violations.append(
                                f"State {state_name} routes {key}={target!r} to unknown state"
                            )
                        else:
                            edges[state_name].append((str(key), target))
                    elif isinstance(target, dict):
                        resolved = target.get("target") or target.get("to")
                        label = str(target.get("when") or key)
                        if isinstance(resolved, str) and resolved.strip():
                            if resolved not in state_names:
                                violations.append(
                                    f"State {state_name} routes {key}={resolved!r} to unknown state"
                                )
                            else:
                                edges[state_name].append((label, resolved))
            elif isinstance(route, list):
                for item in route:
                    if not isinstance(item, dict):
                        continue
                    resolved = item.get("target") or item.get("to")
                    label = str(item.get("when") or item.get("outcome") or item.get("on") or "route")
                    if isinstance(resolved, str) and resolved.strip():
                        if resolved not in state_names:
                            violations.append(
                                f"State {state_name} route target={resolved!r} is unknown state"
                            )
                        else:
                            edges[state_name].append((label, resolved))

        transitions = cfg.get("transitions")
        if isinstance(transitions, list):
            for item in transitions:
                if not isinstance(item, dict):
                    continue
                resolved = item.get("target") or item.get("to")
                label = str(item.get("when") or item.get("outcome") or item.get("on") or "transition")
                if isinstance(resolved, str) and resolved.strip():
                    if resolved not in state_names:
                        violations.append(
                            f"State {state_name} transitions target={resolved!r} to unknown state"
                        )
                    else:
                        edges[state_name].append((label, resolved))
        elif isinstance(transitions, dict):
            for key, target in transitions.items():
                if key == "on":
                    continue
                if isinstance(target, str) and target.strip():
                    if target not in state_names:
                        violations.append(
                            f"State {state_name} transitions {key}={target!r} to unknown state"
                        )
                    else:
                        edges[state_name].append((str(key), target))

    return edges, violations


def _find_bypass_path(
    edges: dict[str, list[tuple[str, str]]],
    start: str,
    targets: set[str],
    forbidden: set[str],
) -> list[str] | None:
    if start in forbidden or start not in edges:
        return None
    queue: deque[tuple[str, list[str]]] = deque([(start, [start])])
    visited: set[str] = {start}
    while queue:
        node, path = queue.popleft()
        if node in targets:
            return path
        for _, nxt in edges.get(node, []):
            if nxt in forbidden or nxt in visited:
                continue
            visited.add(nxt)
            queue.append((nxt, path + [nxt]))
    return None


def _normalize_machine_kind(machine_kind: str) -> str:
    lowered = machine_kind.strip().lower()
    if lowered in {"pr_copilot_convergence", "pr-converge", "pr-copilot-converge"}:
        return "pr_copilot_convergence"
    if lowered in {"bmad_gsd_wave", "bmad-gsd-wave"}:
        return "bmad_gsd_wave"
    return lowered


EXACT_APPROVAL_OUTCOMES = frozenset({"approve"})
EXACT_GATE_PASS_OUTCOMES = frozenset(
    {"pass", "pass_cross_family", "pass_sql", "pass_strict", "pass_ui"}
)
EXACT_REWORK_OR_FAIL_OUTCOMES = frozenset({"rework", "rework_required", "fail", "needs_fix"})
ENUM_TYPE_RE = re.compile(r"^enum\((?P<members>[^)]+)\)$")

PR_EXPECTED_NODE_BINDINGS: dict[str, dict[str, Any]] = {
    "setup-worktree": {"kind": "python", "run_exact": "nodes/pr_ops.py:setup_worktree"},
    "poll-pr": {"kind": "python", "run_exact": "nodes/pr_ops.py:poll_pr"},
    "static-and-comment-gate": {
        "kind": "python",
        "run_exact": "nodes/pr_ops.py:run_local_gates",
        "route_on": "result.status",
        "output_type": "gate_res",
        "verify_gate_semantics": True,
    },
    "prepare-fix": {"kind": "python", "run_exact": "nodes/pr_ops.py:prepare_fix"},
    "merge-pr": {
        "kind": "python",
        "run_exact": "nodes/pr_ops.py:merge_and_cleanup",
        "guard_exact_approve": True,
    },
    "cleanup-failed": {"kind": "python", "run_exact": "nodes/pr_ops.py:cleanup_on_failure"},
}

WAVE_EXPECTED_NODE_BINDINGS: dict[str, dict[str, Any]] = {
    "init-wave": {"kind": "python", "run_exact": "nodes/wave_ops.py:init_wave"},
    "deterministic-gates": {
        "kind": "python",
        "run_exact": "nodes/wave_ops.py:run_deterministic_gates",
        "route_on": "result.status",
        "output_type": "gate_res",
        "verify_gate_semantics": True,
    },
    "finalize-wave": {
        "kind": "python",
        "run_exact": "nodes/wave_ops.py:finalize_wave",
        "guard_exact_approve": True,
    },
    "fail-wave": {"kind": "python", "run_exact": "nodes/wave_ops.py:fail_wave"},
}


def _parse_enum_members(type_expr: Any) -> set[str] | None:
    if not isinstance(type_expr, str):
        return None
    match = ENUM_TYPE_RE.fullmatch(type_expr.strip())
    if not match:
        return None
    return {item.strip() for item in match.group("members").split(",") if item.strip()}


def _resolve_route_enum(
    state_cfg: dict[str, Any],
    types_table: dict[str, Any],
) -> tuple[str | None, set[str] | None]:
    route = state_cfg.get("route")
    if not isinstance(route, dict):
        return None, None
    route_on = route.get("on")
    if not isinstance(route_on, str) or "." not in route_on:
        return (str(route_on) if route_on is not None else None), None
    out_port, field_name = route_on.split(".", 1)
    outputs = state_cfg.get("outputs")
    if not isinstance(outputs, dict):
        return route_on, None
    out_type_name = outputs.get(out_port)
    if not isinstance(out_type_name, str):
        return route_on, None
    type_def = types_table.get(out_type_name)
    if not isinstance(type_def, dict):
        return route_on, None
    return route_on, _parse_enum_members(type_def.get(field_name))


def _resolve_python_binding_ast(
    toml_path: Path,
    run_spec: str,
) -> tuple[ast.FunctionDef | ast.AsyncFunctionDef | None, ast.Module | None, list[str]]:
    if ":" not in run_spec:
        return None, None, [
            f"invalid_node_binding: Python run binding {run_spec!r} missing module:function separator"
        ]
    rel_file, func_name = run_spec.split(":", 1)
    rel_file = rel_file.strip()
    func_name = func_name.strip()
    if not rel_file or not func_name:
        return None, None, [
            f"invalid_node_binding: Python run binding {run_spec!r} has empty file or function name"
        ]
    py_path = (toml_path.parent / rel_file).resolve()
    if not py_path.is_file():
        return None, None, [
            f"invalid_node_binding: Python binding target file does not exist: {rel_file!r} (resolved {py_path})"
        ]
    try:
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    except Exception as exc:
        return None, None, [f"invalid_node_binding: failed to parse Python binding file {py_path}: {exc}"]
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name:
            return node, tree, []
    return None, tree, [f"invalid_node_binding: function {func_name!r} not found in {py_path.name}"]


def _is_clean_contextmanager_decorator_list(fn_node: ast.FunctionDef) -> bool:
    if len(fn_node.decorator_list) != 1:
        return False
    dec = fn_node.decorator_list[0]
    if isinstance(dec, ast.Name) and dec.id == "contextmanager":
        return True
    if (
        isinstance(dec, ast.Attribute)
        and isinstance(dec.value, ast.Name)
        and dec.value.id == "contextlib"
        and dec.attr == "contextmanager"
    ):
        return True
    return False


def _try_never_suppresses_or_overrides_raise(stmt: ast.Try) -> bool:
    if stmt.handlers:
        return False
    for node in ast.walk(ast.Module(body=stmt.finalbody, type_ignores=[])):
        if isinstance(node, (ast.Return, ast.Break, ast.Continue, ast.Yield, ast.YieldFrom)):
            return False
    return True


def _contextmanager_never_catches_around_yield(fn_node: ast.FunctionDef) -> bool:
    yield_count = sum(1 for n in ast.walk(fn_node) if isinstance(n, (ast.Yield, ast.YieldFrom)))
    if yield_count != 1:
        return False
    if any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) for n in fn_node.body):
        return False

    def _walk(stmts: list[ast.stmt]) -> bool:
        for stmt in stmts:
            has_yield = any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(stmt))
            if not has_yield:
                continue
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Yield):
                continue
            if isinstance(stmt, ast.Try):
                if not _try_never_suppresses_or_overrides_raise(stmt):
                    return False
                if any(isinstance(n, (ast.Yield, ast.YieldFrom)) for s in stmt.orelse for n in ast.walk(s)):
                    return False
                if not _walk(stmt.body):
                    return False
                continue
            return False
        return True

    return _walk(fn_node.body)


def _discover_non_suppressing_context_helpers(module_tree: ast.Module | None) -> set[str]:
    if module_tree is None:
        return set()
    counts: dict[str, int] = {}
    candidates: dict[str, ast.FunctionDef] = {}
    for node in module_tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            counts[node.name] = counts.get(node.name, 0) + 1
            if isinstance(node, ast.FunctionDef):
                candidates[node.name] = node
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    counts[t.id] = counts.get(t.id, 0) + 1
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            counts[node.target.id] = counts.get(node.target.id, 0) + 1
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".", 1)[0]
                if bound != "contextmanager":
                    counts[bound] = counts.get(bound, 0) + 1
    safe_names: set[str] = set()
    for name, fn_node in candidates.items():
        if counts.get(name, 0) != 1:
            continue
        if _is_clean_contextmanager_decorator_list(fn_node) and _contextmanager_never_catches_around_yield(fn_node):
            safe_names.add(name)
    return safe_names


def _is_verified_non_suppressing_with(
    stmt: ast.stmt,
    safe_cm_names: set[str],
) -> bool:
    if not isinstance(stmt, ast.With) or not stmt.items:
        return False
    for item in stmt.items:
        ctx = item.context_expr
        if not isinstance(ctx, ast.Call) or not isinstance(ctx.func, ast.Name):
            return False
        if ctx.func.id not in safe_cm_names:
            return False
    return True


def _stmt_always_raises(stmts: list[ast.stmt], safe_cm_names: set[str]) -> bool:
    for stmt in stmts:
        if isinstance(stmt, ast.Raise) and stmt.exc is not None:
            return True
        if isinstance(stmt, (ast.Return, ast.Break, ast.Continue, ast.Raise)):
            return False
        if any(
            isinstance(n, (ast.Return, ast.Break, ast.Continue, ast.Yield, ast.YieldFrom))
            for n in ast.walk(stmt)
        ):
            return False
        if isinstance(stmt, ast.If) and stmt.orelse:
            if _stmt_always_raises(stmt.body, safe_cm_names) and _stmt_always_raises(
                stmt.orelse, safe_cm_names
            ):
                return True
        if _is_verified_non_suppressing_with(stmt, safe_cm_names):
            assert isinstance(stmt, ast.With)
            if _stmt_always_raises(stmt.body, safe_cm_names):
                return True
    return False


def _match_blocking_decision_if(stmt: ast.stmt, safe_cm_names: set[str]) -> set[str] | None:
    if not isinstance(stmt, ast.If):
        return None
    test = stmt.test
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and len(test.comparators) == 1:
        left_expr = ast.unparse(test.left).lower()
        if "decision" not in left_expr:
            return None
        op = test.ops[0]
        comp = test.comparators[0]
        if isinstance(op, ast.NotEq) and isinstance(comp, ast.Constant) and isinstance(comp.value, str):
            if _stmt_always_raises(stmt.body, safe_cm_names):
                return {comp.value}
        if isinstance(op, ast.NotIn) and isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
            vals = {
                elt.value
                for elt in comp.elts
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            }
            if vals and _stmt_always_raises(stmt.body, safe_cm_names):
                return vals
        if isinstance(op, ast.Eq) and isinstance(comp, ast.Constant) and isinstance(comp.value, str):
            if stmt.orelse and _stmt_always_raises(stmt.orelse, safe_cm_names):
                return {comp.value}
        if isinstance(op, ast.In) and isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
            vals = {
                elt.value
                for elt in comp.elts
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            }
            if vals and stmt.orelse and _stmt_always_raises(stmt.orelse, safe_cm_names):
                return vals
    return None


def _verify_all_returns_dominated_by_decision_guard(
    stmts: list[ast.stmt],
    safe_cm_names: set[str],
    active_guard_literals: set[str] | None = None,
) -> tuple[bool, int, set[str], set[str] | None]:
    current_guard = set(active_guard_literals) if active_guard_literals is not None else None
    return_count = 0
    observed_literals: set[str] = set()
    for stmt in stmts:
        if isinstance(stmt, ast.Raise) and stmt.exc is not None:
            break
        matched = _match_blocking_decision_if(stmt, safe_cm_names)
        if matched is not None:
            assert isinstance(stmt, ast.If)
            ok_mb, rc_mb, _, _ = _verify_all_returns_dominated_by_decision_guard(
                stmt.body, safe_cm_names, current_guard
            )
            ok_mo, rc_mo, _, _ = _verify_all_returns_dominated_by_decision_guard(
                stmt.orelse, safe_cm_names, current_guard
            )
            return_count += rc_mb + rc_mo
            if not ok_mb or not ok_mo:
                return False, return_count, observed_literals, current_guard
            observed_literals.update(matched)
            current_guard = set(matched) if current_guard is None else (current_guard & matched)
            continue
        if isinstance(stmt, ast.Return):
            return_count += 1
            if not current_guard or not current_guard.issubset(EXACT_APPROVAL_OUTCOMES):
                return False, return_count, observed_literals, current_guard
            continue
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            if _is_verified_non_suppressing_with(stmt, safe_cm_names):
                ok_w, rc_w, lit_w, exit_guard = _verify_all_returns_dominated_by_decision_guard(
                    stmt.body, safe_cm_names, current_guard
                )
                return_count += rc_w
                observed_literals.update(lit_w)
                if not ok_w:
                    return False, return_count, observed_literals, current_guard
                current_guard = exit_guard
            else:
                ok_w, rc_w, _lit_w, _ = _verify_all_returns_dominated_by_decision_guard(
                    stmt.body, set(), current_guard
                )
                return_count += rc_w
                if not ok_w:
                    return False, return_count, observed_literals, current_guard
            continue
        if isinstance(stmt, ast.Try):
            if _try_never_suppresses_or_overrides_raise(stmt):
                ok_t, rc_t, lit_t, exit_guard = _verify_all_returns_dominated_by_decision_guard(
                    stmt.body, safe_cm_names, current_guard
                )
                return_count += rc_t
                observed_literals.update(lit_t)
                if not ok_t:
                    return False, return_count, observed_literals, current_guard
                if stmt.orelse:
                    ok_e, rc_e, lit_e, exit_guard = _verify_all_returns_dominated_by_decision_guard(
                        stmt.orelse, safe_cm_names, exit_guard
                    )
                    return_count += rc_e
                    observed_literals.update(lit_e)
                    if not ok_e:
                        return False, return_count, observed_literals, current_guard
                if stmt.finalbody:
                    ok_f, rc_f, _lit_f, _ = _verify_all_returns_dominated_by_decision_guard(
                        stmt.finalbody, safe_cm_names, exit_guard
                    )
                    return_count += rc_f
                    if not ok_f:
                        return False, return_count, observed_literals, current_guard
                current_guard = exit_guard
            else:
                ok_t, rc_t, _lit_t, _ = _verify_all_returns_dominated_by_decision_guard(
                    stmt.body, set(), current_guard
                )
                return_count += rc_t
                if not ok_t:
                    return False, return_count, observed_literals, current_guard
                for handler in stmt.handlers:
                    ok_h, rc_h, _lit_h, _ = _verify_all_returns_dominated_by_decision_guard(
                        handler.body, safe_cm_names, current_guard
                    )
                    return_count += rc_h
                    if not ok_h:
                        return False, return_count, observed_literals, current_guard
                if stmt.orelse:
                    ok_e, rc_e, _lit_e, _ = _verify_all_returns_dominated_by_decision_guard(
                        stmt.orelse, safe_cm_names, current_guard
                    )
                    return_count += rc_e
                    if not ok_e:
                        return False, return_count, observed_literals, current_guard
                if stmt.finalbody:
                    ok_f, rc_f, _lit_f, _ = _verify_all_returns_dominated_by_decision_guard(
                        stmt.finalbody, safe_cm_names, current_guard
                    )
                    return_count += rc_f
                    if not ok_f:
                        return False, return_count, observed_literals, current_guard
            continue
        if isinstance(stmt, ast.If):
            ok_b, rc_b, lit_b, exit_b = _verify_all_returns_dominated_by_decision_guard(
                stmt.body, safe_cm_names, current_guard
            )
            ok_o, rc_o, lit_o, exit_o = _verify_all_returns_dominated_by_decision_guard(
                stmt.orelse, safe_cm_names, current_guard
            )
            return_count += rc_b + rc_o
            observed_literals.update(lit_b | lit_o)
            if not ok_b or not ok_o:
                return False, return_count, observed_literals, current_guard
            if stmt.orelse and exit_b is not None and exit_o is not None:
                current_guard = exit_b & exit_o
            continue
        if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
            ok_l, rc_l, _lit_l, _ = _verify_all_returns_dominated_by_decision_guard(
                stmt.body, safe_cm_names, current_guard
            )
            ok_lo, rc_lo, _lit_lo, _ = _verify_all_returns_dominated_by_decision_guard(
                stmt.orelse, safe_cm_names, current_guard
            )
            return_count += rc_l + rc_lo
            if not ok_l or not ok_lo:
                return False, return_count, observed_literals, current_guard
            continue
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if any(isinstance(n, ast.Return) for n in ast.walk(stmt)):
            if not current_guard or not current_guard.issubset(EXACT_APPROVAL_OUTCOMES):
                return False, return_count + 1, observed_literals, current_guard
    return True, return_count, observed_literals, current_guard


def _verify_python_guard_function(
    toml_path: Path,
    run_spec: str,
) -> tuple[set[str], list[str]]:
    target_fn, module_tree, errs = _resolve_python_binding_ast(toml_path, run_spec)
    if errs or target_fn is None:
        return set(), errs

    safe_cm_names = _discover_non_suppressing_context_helpers(module_tree)
    all_dominated, return_count, guard_literals, _ = _verify_all_returns_dominated_by_decision_guard(
        target_fn.body,
        safe_cm_names,
    )
    if (
        not all_dominated
        or return_count < 1
        or not guard_literals
        or not guard_literals.issubset(EXACT_APPROVAL_OUTCOMES)
    ):
        return guard_literals, [
            f"invalid_node_binding: terminal handler {run_spec!r} missing blocking 'approve' decision guard on all return paths (found {sorted(guard_literals)})"
        ]
    return guard_literals, []


def _verify_python_gate_function(
    target_fn: ast.FunctionDef | ast.AsyncFunctionDef,
    run_spec: str,
) -> list[str]:
    has_non_constant_status_return = False
    has_fail_outcome_literal = False
    for node in ast.walk(target_fn):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value in (EXACT_REWORK_OR_FAIL_OUTCOMES | {"exhausted"}):
                has_fail_outcome_literal = True
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict):
            for k_node, v_node in zip(node.value.keys, node.value.values):
                if isinstance(k_node, ast.Constant) and k_node.value == "result" and isinstance(v_node, ast.Dict):
                    for rk, rv in zip(v_node.keys, v_node.values):
                        if isinstance(rk, ast.Constant) and rk.value == "status":
                            if not isinstance(rv, ast.Constant):
                                has_non_constant_status_return = True
    if not has_non_constant_status_return or not has_fail_outcome_literal:
        return [
            f"invalid_node_binding: gate handler {run_spec!r} is an unconditional/no-op stub missing computed fail/pass status routing"
        ]
    return []


def _verify_state_bindings(
    toml_path: Path,
    states: dict[str, Any],
    roles: dict[str, Any],
    types_table: dict[str, Any],
    expected_python: dict[str, dict[str, Any]],
    *,
    prefix: str,
    author_roles: set[str],
    review_prompt_hint: str,
) -> tuple[set[str], set[str], set[str], set[str], list[str]]:
    violations: list[str] = []
    verified_gate_states: set[str] = set()
    verified_review_states: set[str] = set()
    verified_terminal_states: set[str] = set()
    terminal_guard_outcomes: set[str] = set()

    for state_name, cfg in states.items():
        if not isinstance(cfg, dict):
            continue
        kind_val = str(cfg.get("kind") or "").strip()
        if kind_val != "python":
            continue
        run_val = str(cfg.get("run") or "").strip()
        _, _, py_errs = _resolve_python_binding_ast(toml_path, run_val)
        for err in py_errs:
            violations.append(f"{prefix} state {state_name!r}: {err}")

    for state_name, req in expected_python.items():
        cfg = states.get(state_name)
        if not isinstance(cfg, dict):
            continue
        kind_val = str(cfg.get("kind") or "").strip()
        run_val = str(cfg.get("run") or "").strip()
        if kind_val != req["kind"]:
            violations.append(
                f"{prefix} invalid_node_binding: state {state_name!r} must have kind={req['kind']!r}, got {kind_val!r}"
            )
            continue
        expected_exact = req.get("run_exact")
        norm_run_val = run_val.replace("\\", "/")
        if expected_exact and norm_run_val != expected_exact:
            violations.append(
                f"{prefix} invalid_node_binding: state {state_name!r} must bind to exact {expected_exact!r}, got {run_val!r}"
            )
            continue
        py_rel, _ = run_val.split(":", 1)
        resolved_py = (toml_path.parent / py_rel.strip()).resolve()
        try:
            resolved_py.relative_to(toml_path.parent.resolve())
        except ValueError:
            violations.append(
                f"{prefix} invalid_node_binding: state {state_name!r} Python binding escapes machine root: {run_val!r}"
            )
            continue
        target_fn, _, py_errs = _resolve_python_binding_ast(toml_path, run_val)
        if py_errs or target_fn is None:
            continue
        if req.get("verify_gate_semantics"):
            gate_fn_errs = _verify_python_gate_function(target_fn, run_val)
            if gate_fn_errs:
                violations.extend(f"{prefix} {err}" for err in gate_fn_errs)
                continue
        if "route_on" in req:
            route_on, enum_members = _resolve_route_enum(cfg, types_table)
            if route_on != req["route_on"]:
                violations.append(
                    f"{prefix} invalid_node_binding: gate state {state_name!r} must route on {req['route_on']!r}, got {route_on!r}"
                )
                continue
            outputs = cfg.get("outputs")
            out_type = outputs.get("result") if isinstance(outputs, dict) else None
            if out_type != req["output_type"]:
                violations.append(
                    f"{prefix} invalid_node_binding: gate state {state_name!r} must output {req['output_type']!r}, got {out_type!r}"
                )
                continue
            if enum_members is None:
                violations.append(
                    f"{prefix} invalid_node_binding: gate state {state_name!r} missing declared enum for route {route_on!r}"
                )
                continue
            route_cfg = cfg.get("route")
            if isinstance(route_cfg, dict):
                for key in route_cfg:
                    if key != "on" and key not in enum_members:
                        violations.append(
                            f"{prefix} State {state_name!r} routes on undeclared enum outcome {key!r} (allowed: {sorted(enum_members)})"
                        )
            verified_gate_states.add(state_name)
        if req.get("guard_exact_approve"):
            guard_literals, guard_errs = _verify_python_guard_function(toml_path, run_val)
            violations.extend(f"{prefix} {err}" for err in guard_errs)
            terminal_guard_outcomes.update(guard_literals)
            if not guard_errs:
                verified_terminal_states.add(state_name)

    required_approval_outcomes = terminal_guard_outcomes or set(EXACT_APPROVAL_OUTCOMES)

    for state_name, cfg in states.items():
        if not isinstance(cfg, dict):
            continue
        if "review" not in state_name:
            continue
        agent_cfg = cfg.get("agent")
        if not isinstance(agent_cfg, dict):
            violations.append(
                f"{prefix} invalid_node_binding: review state {state_name!r} must declare an [agent] binding"
            )
            continue
        role_name = str(agent_cfg.get("role") or "").strip()
        prompt_path = str(agent_cfg.get("prompt") or "").strip()
        if not role_name or role_name not in roles:
            violations.append(
                f"{prefix} invalid_node_binding: review state {state_name!r} references unknown role {role_name!r}"
            )
            continue
        if role_name in author_roles or "fix" in role_name.lower() or "executor" in role_name.lower():
            violations.append(
                f"{prefix} invalid_node_binding: review state {state_name!r} cannot bind to author/fixer role {role_name!r}"
            )
            continue
        if review_prompt_hint not in prompt_path:
            violations.append(
                f"{prefix} invalid_node_binding: review state {state_name!r} must use read-only review prompt containing {review_prompt_hint!r}, got {prompt_path!r}"
            )
            continue
        outputs = cfg.get("outputs")
        out_type = outputs.get("verdict") if isinstance(outputs, dict) else None
        if out_type != "review_verdict":
            violations.append(
                f"{prefix} invalid_node_binding: review state {state_name!r} must output 'review_verdict', got {out_type!r}"
            )
            continue
        route_on, enum_members = _resolve_route_enum(cfg, types_table)
        if route_on != "verdict.decision":
            violations.append(
                f"{prefix} invalid_node_binding: review state {state_name!r} must route on 'verdict.decision', got {route_on!r}"
            )
            continue
        if enum_members is None:
            violations.append(
                f"{prefix} invalid_node_binding: review state {state_name!r} missing declared enum for route 'verdict.decision'"
            )
            continue
        if not required_approval_outcomes.issubset(enum_members):
            violations.append(
                f"{prefix} invalid_node_binding: review state {state_name!r} enum {sorted(enum_members)} missing terminal guard approval outcome(s) {sorted(required_approval_outcomes)}"
            )
        route_cfg = cfg.get("route")
        if isinstance(route_cfg, dict):
            for key in route_cfg:
                if key != "on" and key not in enum_members:
                    violations.append(
                        f"{prefix} State {state_name!r} routes on undeclared enum outcome {key!r} (allowed: {sorted(enum_members)})"
                    )
        verified_review_states.add(state_name)

    return (
        verified_gate_states,
        verified_review_states,
        verified_terminal_states,
        required_approval_outcomes,
        violations,
    )


def verify_machine_toml_laws(toml_path: Path, machine_kind: str) -> list[str]:
    kind = _normalize_machine_kind(machine_kind)
    prefix = f"[machine_toml:{kind}]"
    violations: list[str] = []

    if not toml_path.is_file():
        return [f"{prefix} Missing required machine TOML: {toml_path}"]

    try:
        data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"{prefix} Invalid TOML: {exc}"]

    states = data.get("states")
    if not isinstance(states, dict) or not states:
        return [f"{prefix} Missing or empty [states] table"]

    roles = data.get("roles") if isinstance(data.get("roles"), dict) else {}
    types_table = data.get("types") if isinstance(data.get("types"), dict) else {}

    state_names = set(states.keys())
    entries = [name for name, cfg in states.items() if isinstance(cfg, dict) and cfg.get("entry") is True]
    if len(entries) != 1:
        violations.append(f"{prefix} Expected exactly 1 entry state, found {entries}")

    edges, edge_violations = _extract_toml_edges(states)
    violations.extend(f"{prefix} {v}" for v in edge_violations)

    for state_name, cfg in states.items():
        if not isinstance(cfg, dict):
            continue
        _, enum_members = _resolve_route_enum(cfg, types_table)
        route_cfg = cfg.get("route")
        if enum_members is not None and isinstance(route_cfg, dict):
            for key in route_cfg:
                if key != "on" and key not in enum_members:
                    msg = f"{prefix} State {state_name!r} routes on undeclared enum outcome {key!r} (allowed: {sorted(enum_members)})"
                    if msg not in violations:
                        violations.append(msg)

    if kind == "pr_copilot_convergence":
        required_states = {
            "setup-worktree",
            "poll-pr",
            "static-and-comment-gate",
            "code-review",
            "prepare-fix",
            "merge-pr",
            "cleanup-failed",
        }
        missing = sorted(required_states - state_names)
        if missing:
            violations.append(f"{prefix} Missing required states: {missing}")

        gate_states, review_states, bound_terminal_states, required_approval_outcomes, binding_violations = _verify_state_bindings(
            toml_path,
            states,
            roles,
            types_table,
            PR_EXPECTED_NODE_BINDINGS,
            prefix=prefix,
            author_roles={"fast_fixer", "fixer"},
            review_prompt_hint="code_review",
        )
        violations.extend(binding_violations)

        terminal_merge_states = bound_terminal_states | {
            s for s in state_names if s in {"merge-pr", "merged"} or "merge" in s
        }
        guarded_origins = set(entries) | {
            s for s in state_names if any(tok in s for tok in ("poll", "fix", "setup", "init", "prepare"))
        }

        if not terminal_merge_states:
            violations.append(f"{prefix} Missing terminal merge state")
        if not gate_states:
            violations.append(f"{prefix} Missing verified gate/audit verification state")
        if not review_states:
            violations.append(f"{prefix} Missing verified pre-merge review state")

        for origin in sorted(guarded_origins):
            bypass_gate = _find_bypass_path(edges, origin, terminal_merge_states, gate_states)
            if bypass_gate is not None:
                violations.append(
                    f"{prefix} Route bypasses gate/audit state before merge: {' -> '.join(bypass_gate)}"
                )
            bypass_review = _find_bypass_path(edges, origin, terminal_merge_states, review_states)
            if bypass_review is not None:
                violations.append(
                    f"{prefix} Route bypasses pre-merge review state before merge: {' -> '.join(bypass_review)}"
                )

        for src, targets in edges.items():
            for label, dst in targets:
                norm_label = label.strip().lower()
                if src in gate_states and dst in review_states:
                    if norm_label not in EXACT_GATE_PASS_OUTCOMES:
                        violations.append(
                            f"{prefix} Gate transition {src!r} -> {dst!r} must use exact pass outcome (got {label!r})"
                        )
                if dst not in terminal_merge_states:
                    continue
                if src not in review_states:
                    violations.append(
                        f"{prefix} Non-review state {src!r} routes directly to merge state {dst!r} via {label!r}"
                    )
                if label.strip() not in required_approval_outcomes or norm_label not in EXACT_APPROVAL_OUTCOMES:
                    violations.append(
                        f"{prefix} Transition {src!r} -> {dst!r} must use exact approval outcome {sorted(required_approval_outcomes)} (got {label!r})"
                    )

    elif kind == "bmad_gsd_wave":
        required_states = {
            "init-wave",
            "implement-wave",
            "deterministic-gates",
            "independent-code-review",
            "finalize-wave",
            "fail-wave",
        }
        missing = sorted(required_states - state_names)
        if missing:
            violations.append(f"{prefix} Missing required states: {missing}")

        gate_states, review_states, bound_terminal_states, required_approval_outcomes, binding_violations = _verify_state_bindings(
            toml_path,
            states,
            roles,
            types_table,
            WAVE_EXPECTED_NODE_BINDINGS,
            prefix=prefix,
            author_roles={"fast_executor", "executor"},
            review_prompt_hint="code_review",
        )
        violations.extend(binding_violations)

        terminal_success_states = bound_terminal_states | {
            s for s in state_names if s in {"finalize-wave", "done", "complete", "approved"}
        }
        guarded_origins = set(entries) | {
            s
            for s in state_names
            if any(tok in s for tok in ("init", "implement", "execute", "rework"))
        }

        if not terminal_success_states:
            violations.append(f"{prefix} Missing terminal success state")
        if not gate_states:
            violations.append(f"{prefix} Missing verified deterministic gate state")
        if not review_states:
            violations.append(f"{prefix} Missing verified read-only review state")

        for origin in sorted(guarded_origins):
            bypass_gate = _find_bypass_path(edges, origin, terminal_success_states, gate_states)
            if bypass_gate is not None:
                violations.append(
                    f"{prefix} Route bypasses gate state before terminal success: {' -> '.join(bypass_gate)}"
                )
            bypass_review = _find_bypass_path(edges, origin, terminal_success_states, review_states)
            if bypass_review is not None:
                violations.append(
                    f"{prefix} Route bypasses review state before terminal success: {' -> '.join(bypass_review)}"
                )

        for src, targets in edges.items():
            for label, dst in targets:
                norm_label = label.strip().lower()
                if src in gate_states and dst in review_states:
                    if norm_label not in EXACT_GATE_PASS_OUTCOMES:
                        violations.append(
                            f"{prefix} Gate transition {src!r} -> {dst!r} must use exact pass outcome (got {label!r})"
                        )
                if dst in terminal_success_states:
                    if src not in review_states:
                        violations.append(
                            f"{prefix} Non-review state {src!r} routes directly to terminal success {dst!r} via {label!r}"
                        )
                    if label.strip() not in required_approval_outcomes or norm_label not in EXACT_APPROVAL_OUTCOMES:
                        violations.append(
                            f"{prefix} Transition {src!r} -> {dst!r} must use exact approval outcome {sorted(required_approval_outcomes)} (got {label!r})"
                        )

        rework_targets: set[str] = set()
        for src, targets in edges.items():
            for label, dst in targets:
                if label.strip().lower() in EXACT_REWORK_OR_FAIL_OUTCOMES:
                    if dst not in {"fail-wave", "cleanup-failed"}:
                        rework_targets.add(dst)
        for rw_state in sorted(rework_targets):
            cfg = states.get(rw_state)
            max_entries = cfg.get("max_entries") if isinstance(cfg, dict) else None
            if not isinstance(max_entries, int) or isinstance(max_entries, bool) or max_entries <= 0:
                violations.append(
                    f"{prefix} Rework target state {rw_state!r} must declare positive integer max_entries"
                )
        run_cfg = data.get("run")
        max_transitions = run_cfg.get("max_transitions") if isinstance(run_cfg, dict) else None
        if not isinstance(max_transitions, int) or isinstance(max_transitions, bool) or max_transitions <= 0:
            violations.append(f"{prefix} [run].max_transitions must be a positive integer to bound rework")

    else:
        violations.append(f"{prefix} Unsupported machine kind: {machine_kind}")

    return violations


MACHINE_TOML_CANDIDATES: dict[str, tuple[str, ...]] = {
    "bmad_gsd_wave": ("bmad-gsd-wave",),
    "pr_copilot_convergence": ("pr-converge", "pr-copilot-converge"),
}


def _resolve_machine_toml_path(machines_dir: Path, machine_kind: str) -> Path:
    candidates = MACHINE_TOML_CANDIDATES[machine_kind]
    for folder_name in candidates:
        candidate_path = machines_dir / folder_name / "machine.toml"
        if candidate_path.is_file():
            return candidate_path
    return machines_dir / candidates[0] / "machine.toml"


def _verify_live_machine_tomls(
    machines_dir: Path,
    selected_machines: list[str] | None = None,
) -> list[str]:
    violations: list[str] = []
    targets = (
        [m for m in selected_machines if m in MACHINE_TOML_CANDIDATES]
        if selected_machines is not None
        else list(MACHINE_TOML_CANDIDATES.keys())
    )
    for machine_kind in targets:
        toml_path = _resolve_machine_toml_path(machines_dir, machine_kind)
        violations.extend(verify_machine_toml_laws(toml_path, machine_kind))
    return violations


MACHINE_REGISTRY: dict[str, MachineSpec[Any, Any]] = {
    "dod_lifecycle": MachineSpec(
        name="dod_lifecycle",
        init=dod_init,
        enabled_events=dod_enabled_events,
        step=dod_step,
        invariants=dod_invariants,
        transition_invariants=dod_transition_invariants,
    ),
    "bmad_gsd_wave": MachineSpec(
        name="bmad_gsd_wave",
        init=wave_init,
        enabled_events=wave_enabled_events,
        step=wave_step,
        invariants=wave_invariants,
        transition_invariants=wave_transition_invariants,
    ),
    "pr_copilot_convergence": MachineSpec(
        name="pr_copilot_convergence",
        init=pr_init,
        enabled_events=pr_enabled_events,
        step=pr_step,
        invariants=pr_invariants,
        transition_invariants=pr_transition_invariants,
    ),
}


COVERED_MACHINE_RELPATHS: tuple[str, ...] = (
    "pr-converge/machine.toml",
    "pr-converge/nodes/pr_ops.py",
    "bmad-gsd-wave/machine.toml",
    "bmad-gsd-wave/nodes/wave_ops.py",
)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _resolve_git_head_sha(search_dir: Path) -> str | None:
    if not search_dir.is_dir():
        return None
    git_bin = resolve_tool_bin("git")
    rc, out, _ = run_cmd([git_bin, "rev-parse", "HEAD"], cwd=search_dir)
    if rc == 0 and out.strip():
        return out.strip()
    return None


def compute_machine_coverage_manifest(machines_dir: Path | None = None) -> dict[str, Any]:
    resolved_dir = (
        Path(machines_dir).expanduser()
        if machines_dir is not None
        else (resolve_harness_home() / "machines")
    )
    files: dict[str, str] = {}
    missing_files: list[str] = []
    for relpath in COVERED_MACHINE_RELPATHS:
        candidate = resolved_dir / relpath
        if candidate.is_file():
            files[relpath] = _sha256_file(candidate)
        else:
            missing_files.append(relpath)
    return {
        "schema_version": 1,
        "machines_dir": str(resolved_dir),
        "sync_commit": _resolve_git_head_sha(resolved_dir),
        "files": files,
        "missing_files": missing_files,
    }


def _verify_sync_manifest_drift(
    manifest_path: Path,
    current_manifest: dict[str, Any],
) -> list[str]:
    violations: list[str] = []
    if not manifest_path.is_file():
        return [f"formal_model_drift: sync manifest not found at {manifest_path}"]
    try:
        recorded = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"formal_model_drift: unable to parse sync manifest {manifest_path}: {exc}"]

    recorded_files = recorded.get("files")
    if not isinstance(recorded_files, dict):
        return [f"formal_model_drift: invalid sync manifest files mapping in {manifest_path}"]

    current_files = current_manifest.get("files") or {}
    all_keys = sorted(set(recorded_files.keys()) | set(current_files.keys()))
    for relpath in all_keys:
        rec_hash = recorded_files.get(relpath)
        cur_hash = current_files.get(relpath)
        if rec_hash != cur_hash:
            violations.append(
                f"formal_model_drift: {relpath} digest mismatch (recorded={rec_hash!r}, live={cur_hash!r})"
            )

    rec_commit = recorded.get("sync_commit")
    cur_commit = current_manifest.get("sync_commit")
    if rec_commit is not None and cur_commit != rec_commit:
        violations.append(
            f"formal_model_drift: sync_commit drifted (recorded={rec_commit!r}, live={cur_commit!r})"
        )
    return violations


def run_state_laws(
    *,
    machines: list[str] | None = None,
    max_depth: int = 14,
    random_traces: int = 250,
    seed: int = 42,
    machines_dir: str | Path | None = None,
    verify_sync_manifest: str | Path | None = None,
    write_sync_manifest: str | Path | None = None,
) -> dict[str, Any]:
    selected = list(MACHINE_REGISTRY.keys()) if not machines else list(machines)
    unknown = [m for m in selected if m not in MACHINE_REGISTRY]
    if unknown:
        return {
            "ok": False,
            "machines_verified": [],
            "reachable_states_explored": 0,
            "transitions_verified": 0,
            "random_traces_verified": 0,
            "mutant_detection_verified": False,
            "violations": [f"Unknown state machine(s): {unknown}"],
        }

    total_states = 0
    total_edges = 0
    total_traces = 0
    violations: list[str] = []

    for idx, name in enumerate(selected):
        spec = MACHINE_REGISTRY[name]
        states_n, edges_n, traces_n, m_violations = _explore_machine(
            spec,
            max_depth=max_depth,
            random_traces=random_traces,
            seed=seed + idx,
        )
        total_states += states_n
        total_edges += edges_n
        total_traces += traces_n
        violations.extend(m_violations)

    if "dod_lifecycle" in selected:
        violations.extend(_verify_live_dod_evaluator())

    resolved_machines_dir = (
        Path(machines_dir).expanduser()
        if machines_dir is not None
        else (resolve_harness_home() / "machines")
    )
    violations.extend(_verify_live_machine_tomls(resolved_machines_dir, selected_machines=selected))

    coverage_manifest = compute_machine_coverage_manifest(resolved_machines_dir)
    same_manifest_path = False
    if write_sync_manifest is not None and verify_sync_manifest is not None:
        write_resolved = Path(write_sync_manifest).expanduser().resolve()
        verify_resolved = Path(verify_sync_manifest).expanduser().resolve()
        if write_resolved == verify_resolved:
            same_manifest_path = True
            violations.append(
                "cannot simultaneously write and verify the same sync manifest path"
            )

    if not same_manifest_path:
        if verify_sync_manifest is not None:
            violations.extend(
                _verify_sync_manifest_drift(
                    Path(verify_sync_manifest).expanduser(),
                    coverage_manifest,
                )
            )
        elif machines_dir is None and write_sync_manifest is None:
            default_sync_manifest = resolved_machines_dir / "state_laws_sync.json"
            violations.extend(
                _verify_sync_manifest_drift(
                    default_sync_manifest,
                    coverage_manifest,
                )
            )
        if write_sync_manifest is not None:
            out_manifest_path = Path(write_sync_manifest).expanduser()
            out_manifest_path.parent.mkdir(parents=True, exist_ok=True)
            out_manifest_path.write_text(
                json.dumps(coverage_manifest, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )

    mutant_detected = _verify_mutant_detection(max_depth=max_depth)
    if not mutant_detected:
        violations.append("Mutant self-check failed: model checker did not detect broken merge guard")

    return {
        "ok": len(violations) == 0,
        "machines_verified": selected,
        "reachable_states_explored": total_states,
        "transitions_verified": total_edges,
        "random_traces_verified": total_traces,
        "mutant_detection_verified": mutant_detected,
        "coverage_manifest": coverage_manifest,
        "violations": violations,
    }
