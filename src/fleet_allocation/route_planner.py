"""Finite, deterministic pickup/delivery route insertion (V4 sections 12.1-12.11).

This is a local route planner, not an allocation confirmation. External
eligibility C-01/02/03/06/07/09 and C-10 remain the responsibility of the
existing allocation pipeline and transaction layer. Travel/energy evidence is
explicit and versioned; no geospatial or charging data is inferred.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from itertools import combinations_with_replacement, permutations
import json
from typing import Mapping, Iterator

from .feasibility import (ChargingPlan, EVProfile, RouteStop, StopTiming,
                          check_capacity, check_ev_energy, check_time_windows)
from .reference import InputDataError, _decimal


@dataclass(frozen=True)
class PlannedStop:
    stop_id: str
    service_duration_s: object
    window_start_utc_s: object
    window_end_utc_s: object
    deadline_semantics: str
    load_change: Mapping[str, object]
    charging: ChargingPlan | None = None


@dataclass(frozen=True)
class ArcEvidence:
    """Fixed-snapshot travel evidence, with keys (origin_id, destination_id)."""

    version: str
    travel_s: Mapping[tuple[str, str], object]
    consumption_kwh: Mapping[tuple[str, str], object] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.version, str) or not self.version.strip():
            raise InputDataError("travel evidence version is required")
        if not self.travel_s:
            raise InputDataError("travel time matrix is required")


@dataclass(frozen=True)
class InsertionProblem:
    snapshot_id: str
    ruleset_version: str
    origin_id: str
    departure_utc_s: object
    old_stops: tuple[PlannedStop, ...]
    pickup: PlannedStop
    delivery: PlannedStop
    capacities: Mapping[str, object]
    initial_load: Mapping[str, object]
    arcs: ArcEvidence
    ev_profile: EVProfile | None = None
    non_ev_energy_feasible: bool | None = None
    admissible_chargers: tuple[PlannedStop, ...] = ()
    max_new_charges: int = 0
    locked_old_prefix: int = 0
    max_evaluations: int = 20000


@dataclass(frozen=True)
class SelectedRoute:
    stop_ids: tuple[str, ...]
    canonical_id: str
    visits: tuple[StopTiming, ...]
    route_stops: tuple[RouteStop, ...]
    load_ratio: Decimal
    remaining_energy_kwh: tuple[Decimal, ...] | None
    max_old_delay_s: Decimal
    duration_s: Decimal
    objective: tuple[Decimal, Decimal, str]
    travel_version: str


@dataclass(frozen=True)
class InsertionResult:
    status: str
    selected: SelectedRoute | None
    evaluated: int
    feasible: int
    exhaustive: bool
    rejections: Mapping[str, int]
    snapshot_id: str
    ruleset_version: str


def _validate(problem: InsertionProblem) -> None:
    for name in ("snapshot_id", "ruleset_version", "origin_id"):
        value = getattr(problem, name)
        if not isinstance(value, str) or not value.strip():
            raise InputDataError(f"{name} is required")
    if not isinstance(problem.arcs, ArcEvidence):
        raise InputDataError("explicit versioned travel evidence is required")
    _decimal(problem.departure_utc_s, "departure_utc_s")
    for name in ("locked_old_prefix", "max_new_charges", "max_evaluations"):
        val = getattr(problem, name)
        if type(val) is not int or val < (1 if name == "max_evaluations" else 0):
            raise InputDataError(f"{name} must be a nonnegative integer (positive budget)")
    if problem.locked_old_prefix > len(problem.old_stops):
        raise InputDataError("locked prefix exceeds old route")
    if problem.max_new_charges > len(problem.admissible_chargers):
        raise InputDataError("max_new_charges exceeds distinct admissible chargers")
    identifiers = [problem.origin_id] + [
        x.stop_id for x in (*problem.old_stops, problem.pickup, problem.delivery,
                            *problem.admissible_chargers)
    ]
    if any(not isinstance(x, str) or not x.strip() for x in identifiers):
        raise InputDataError("all stop and origin IDs must be nonempty")
    if len(set(identifiers)) != len(identifiers):
        raise InputDataError("stop and origin IDs must be distinct")
    if problem.pickup.charging or problem.delivery.charging:
        raise InputDataError("pickup/delivery may not be charging stations")
    for stop in problem.admissible_chargers:
        if stop.charging is None:
            raise InputDataError("admissible charging stops require validated charger evidence")
    if problem.ev_profile is not None:
        if problem.arcs.consumption_kwh is None or problem.non_ev_energy_feasible is not None:
            raise InputDataError("EV planning requires segment energy evidence only")
    else:
        if type(problem.non_ev_energy_feasible) is not bool:
            raise InputDataError("non-EV energy feasibility requires an explicit verdict")
        if problem.max_new_charges or any(x.charging for x in problem.old_stops):
            raise InputDataError("charging stops are incompatible with non-EV planning")
    dims = set(problem.capacities)
    if not dims or set(problem.initial_load) != dims:
        raise InputDataError("explicit capacity and initial-load dimensions required")
    if set(problem.pickup.load_change) != dims or set(problem.delivery.load_change) != dims:
        raise InputDataError("pickup/delivery must declare each capacity dimension")
    for dim in dims:
        q = _decimal(problem.pickup.load_change[dim], f"pickup.{dim}")
        back = _decimal(problem.delivery.load_change[dim], f"delivery.{dim}")
        if q < 0 or back != -q:
            raise InputDataError("pickup/delivery load changes must be nonnegative and balanced")


def _route_stops(sequence: tuple[PlannedStop, ...],
                 problem: InsertionProblem) -> tuple[RouteStop, ...]:
    converted: list[RouteStop] = []
    prev = problem.origin_id
    for stop in sequence:
        key = (prev, stop.stop_id)
        if key not in problem.arcs.travel_s:
            raise InputDataError(f"missing travel evidence: {prev} -> {stop.stop_id}")
        travel = _decimal(problem.arcs.travel_s[key], f"travel_s[{prev},{stop.stop_id}]")
        if travel < 0:
            raise InputDataError("travel duration must be nonnegative")
        energy = None
        if problem.ev_profile is not None:
            if key not in problem.arcs.consumption_kwh:
                raise InputDataError(f"missing energy evidence: {prev} -> {stop.stop_id}")
            energy = _decimal(problem.arcs.consumption_kwh[key], f"energy[{prev},{stop.stop_id}]")
            if energy < 0:
                raise InputDataError("leg consumption must be nonnegative")
        duration = _decimal(stop.service_duration_s, "service_duration_s")
        if duration < 0:
            raise InputDataError("service duration must be nonnegative")
        if stop.charging is not None:
            duration += _decimal(stop.charging.charging_duration_s, "charging_duration_s")
        converted.append(RouteStop(stop.stop_id, travel, duration,
                                    stop.window_start_utc_s, stop.window_end_utc_s,
                                    stop.deadline_semantics, stop.load_change,
                                    energy, stop.charging))
        prev = stop.stop_id
    return tuple(converted)


def _check(sequence: tuple[PlannedStop, ...], problem: InsertionProblem):
    stops = _route_stops(sequence, problem)
    cap = check_capacity(problem.capacities, problem.initial_load, stops)
    timing = check_time_windows(problem.departure_utc_s, stops)
    energy = (check_ev_energy(problem.ev_profile, stops, timing.visits)
              if problem.ev_profile is not None else None)
    reasons = []
    if not cap.feasible:
        reasons.append("C-04")
    if not timing.feasible:
        reasons.append("C-05")
    if energy is not None and not energy.feasible:
        reasons.append("C-08")
    if problem.ev_profile is None and not problem.non_ev_energy_feasible:
        reasons.append("C-08")
    return cap, timing, energy, tuple(reasons)


def _sequences(problem: InsertionProblem) -> Iterator[tuple[PlannedStop, ...]]:
    old = problem.old_stops
    # Exactly C(n+2,2) pickup/delivery insertions; relative old-stop order fixed.
    for i in range(problem.locked_old_prefix, len(old) + 1):
        for j in range(i + 1, len(old) + 2):
            base = list(old)
            base.insert(i, problem.pickup)
            base.insert(j, problem.delivery)
            base = tuple(base)
            yield base
            # Additional chargers are finite, distinct and exclusively authorized.
            # Slots are before any stop, never after the terminal delivery route.
            for count in range(1, problem.max_new_charges + 1):
                for chargers in permutations(problem.admissible_chargers, count):
                    for slots in combinations_with_replacement(
                        range(problem.locked_old_prefix, len(base)), count
                    ):
                        sequence = list(base)
                        for offset, (slot, charger) in enumerate(zip(slots, chargers)):
                            sequence.insert(slot + offset, charger)
                        yield tuple(sequence)


def plan_insertion(problem: InsertionProblem) -> InsertionResult:
    """Search the declared finite domain and distinguish exhaustive/bounded status.

    The optimality claim, when exhaustive, is solely for the enumerated
    fixed-old-order insertion/charging domain with supplied static arc data.
    A bounded run returns the best feasible plan *found*, not a certificate.
    """
    _validate(problem)
    # The pre-committed route must itself be feasible to define old-stop delays.
    old_cap, old_time, old_energy, old_reasons = _check(problem.old_stops, problem)
    if old_reasons:
        raise InputDataError("pre-committed route is infeasible: " + ",".join(old_reasons))
    old_arrivals = {x.stop_id: x.arrival_utc_s for x in old_time.visits}
    seen: set[str] = set()
    selected: SelectedRoute | None = None
    rejected: dict[str, int] = {"C-04": 0, "C-05": 0, "C-08": 0}
    count = 0
    feasible = 0
    exhaustive = True
    for sequence in _sequences(problem):
        ids = tuple(stop.stop_id for stop in sequence)
        key = json.dumps(ids, ensure_ascii=True, separators=(",", ":"))
        if key in seen:
            continue
        seen.add(key)
        if count >= problem.max_evaluations:
            exhaustive = False
            break
        count += 1
        cap, time, energy, violations = _check(sequence, problem)
        if violations:
            for reason in violations:
                rejected[reason] += 1
            continue
        feasible += 1
        delays = [time.visits[i].arrival_utc_s - old_arrivals[v.stop_id]
                  for i, v in enumerate(sequence) if v.stop_id in old_arrivals]
        max_delay = max([Decimal(0), *delays])
        duration = (time.visits[-1].departure_utc_s - _decimal(problem.departure_utc_s, "departure"))
        obj = (max_delay, duration, key)
        if selected is None or obj < selected.objective:
            selected = SelectedRoute(ids, key, time.visits, _route_stops(sequence, problem), cap.load_ratio,
                                     energy.remaining_energy_kwh if energy else None,
                                     max_delay, duration, obj, problem.arcs.version)
    status = ("OPTIMAL_IN_DOMAIN" if exhaustive else "FEASIBLE_BOUNDED") if selected else (
        "NO_FEASIBLE_INSERTION" if exhaustive else "NO_SOLUTION_WITHIN_BUDGET")
    return InsertionResult(status, selected, count, feasible, exhaustive,
                           rejected, problem.snapshot_id, problem.ruleset_version)
