"""Route feasibility primitives for the Baseline Allocation Mechanism.

Checks C-04 (capacity), C-05 (time windows), and C-08 (EV energy)
operate on a *proposed, ordered route*, without claiming to solve route
insertion or optimization. Travel times and energy use are input evidence,
not estimated here. All quantities have explicit units.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping, Sequence

from .reference import InputDataError, _decimal


def _nonnegative(value: object, name: str) -> Decimal:
    x = _decimal(value, name)
    if x < 0:
        raise InputDataError(f"{name} must be nonnegative")
    return x


@dataclass(frozen=True)
class ChargingPlan:
    """An externally feasible charging stop; no charger is invented by the solver."""

    energy_added_kwh: object
    effective_power_kw: object
    charging_duration_s: object
    connector_compatible: bool
    station_available: bool
    access_from_utc_s: object
    access_until_utc_s: object


@dataclass(frozen=True)
class RouteStop:
    stop_id: str
    travel_time_from_previous_s: object
    service_duration_s: object
    window_start_utc_s: object
    window_end_utc_s: object
    deadline_semantics: str  # "start_by" or "finish_by"
    load_change: Mapping[str, object]
    leg_consumption_kwh: object | None = None
    charging: ChargingPlan | None = None


@dataclass(frozen=True)
class EVProfile:
    usable_capacity_kwh: object
    initial_energy_kwh: object
    required_reserve_kwh: object


@dataclass(frozen=True)
class CapacityCheck:
    feasible: bool
    load_ratio: Decimal | None
    reason: str | None
    load_after_stop: tuple[Mapping[str, Decimal], ...]


@dataclass(frozen=True)
class StopTiming:
    stop_id: str
    arrival_utc_s: Decimal
    service_start_utc_s: Decimal
    departure_utc_s: Decimal


@dataclass(frozen=True)
class TimeCheck:
    feasible: bool
    reason: str | None
    visits: tuple[StopTiming, ...]
    violated_stops: tuple[str, ...]


@dataclass(frozen=True)
class EnergyCheck:
    feasible: bool
    reason: str | None
    remaining_energy_kwh: tuple[Decimal, ...]
    violated_stops: tuple[str, ...]


def _validate_stops(stops: Sequence[RouteStop]) -> None:
    identifiers = [s.stop_id for s in stops]
    if not all(isinstance(key, str) and key.strip() for key in identifiers):
        raise InputDataError("every stop needs a nonempty canonical identifier")
    if len(set(identifiers)) != len(identifiers):
        raise InputDataError("route stop identifiers must be unique")


def check_capacity(
    capacities: Mapping[str, object],
    initial_load: Mapping[str, object],
    stops: Sequence[RouteStop],
) -> CapacityCheck:
    """C-04: evaluate every capacity dimension after every ordered stop.

    Initial load includes existing reservations exactly once. A zero-capacity
    relevant dimension is infeasible, not an infinite or imputed capacity.
    The route's load_ratio is the maximum occupancy of all segments.
    """
    _validate_stops(stops)
    if not capacities:
        raise InputDataError("explicit nonempty relevant capacity dimensions required")
    dims = set(capacities)
    if set(initial_load) != dims:
        raise InputDataError("initial_load must specify every relevant capacity dimension")
    cap = {d: _nonnegative(capacities[d], f"capacity.{d}") for d in sorted(dims)}
    load = {d: _nonnegative(initial_load[d], f"initial_load.{d}") for d in sorted(dims)}
    if any(value == 0 for value in cap.values()):
        return CapacityCheck(False, None, "INSUFFICIENT_CAPACITY", ())
    max_ratio = max(load[d] / cap[d] for d in cap)
    failed = any(load[d] > cap[d] for d in cap)
    segments: list[Mapping[str, Decimal]] = []
    for stop in stops:
        if not set(stop.load_change).issubset(dims):
            raise InputDataError(f"{stop.stop_id}: undeclared capacity dimension")
        for d, delta in stop.load_change.items():
            load[d] += _decimal(delta, f"{stop.stop_id}.load_change.{d}")
        if any(load[d] < 0 or load[d] > cap[d] for d in cap):
            failed = True
        max_ratio = max(max_ratio, *(load[d] / cap[d] for d in cap))
        segments.append(dict(load))
    return CapacityCheck(not failed, max_ratio, "INSUFFICIENT_CAPACITY" if failed else None, tuple(segments))


def check_time_windows(start_utc_s: object, stops: Sequence[RouteStop]) -> TimeCheck:
    """C-05: propagate arrivals, waiting and departure times across stops."""
    _validate_stops(stops)
    now = _decimal(start_utc_s, "start_utc_s")
    visits: list[StopTiming] = []
    failures: list[str] = []
    for stop in stops:
        travel = _nonnegative(stop.travel_time_from_previous_s, f"{stop.stop_id}.travel_time_s")
        duration = _nonnegative(stop.service_duration_s, f"{stop.stop_id}.service_duration_s")
        early = _decimal(stop.window_start_utc_s, f"{stop.stop_id}.window_start")
        late = _decimal(stop.window_end_utc_s, f"{stop.stop_id}.window_end")
        if early > late:
            raise InputDataError(f"{stop.stop_id}: inverted service window")
        if stop.deadline_semantics not in ("start_by", "finish_by"):
            raise InputDataError(f"{stop.stop_id}: declare start_by or finish_by")
        arrival = now + travel
        service_start = max(arrival, early)
        departure = service_start + duration
        due = service_start if stop.deadline_semantics == "start_by" else departure
        if due > late:
            failures.append(stop.stop_id)
        visits.append(StopTiming(stop.stop_id, arrival, service_start, departure))
        now = departure
    return TimeCheck(not failures, "TIME_WINDOW_INFEASIBLE" if failures else None,
                     tuple(visits), tuple(failures))


def check_ev_energy(
    profile: EVProfile,
    stops: Sequence[RouteStop],
    visits: Sequence[StopTiming],
) -> EnergyCheck:
    """C-08: verify battery trajectory, charger access and charge limits.

    A stop's leg consumption is spent *before* charging at that stop. The
    effective charger power is supplied by upstream vehicle/charger modeling.
    """
    _validate_stops(stops)
    if len(stops) != len(visits) or any(s.stop_id != v.stop_id for s, v in zip(stops, visits)):
        raise InputDataError("energy computation requires aligned stop timings")
    capacity = _nonnegative(profile.usable_capacity_kwh, "usable_capacity_kwh")
    remaining = _nonnegative(profile.initial_energy_kwh, "initial_energy_kwh")
    reserve = _nonnegative(profile.required_reserve_kwh, "required_reserve_kwh")
    if capacity <= 0 or reserve > capacity or remaining > capacity:
        raise InputDataError("inconsistent EV battery profile")
    failures: list[str] = []
    trace: list[Decimal] = []
    if remaining < reserve:
        failures.append("origin")
    for stop, visit in zip(stops, visits):
        if stop.leg_consumption_kwh is None:
            raise InputDataError(f"{stop.stop_id}: missing segment consumption")
        use = _nonnegative(stop.leg_consumption_kwh, f"{stop.stop_id}.leg_consumption_kwh")
        remaining -= use
        if remaining < reserve:
            failures.append(stop.stop_id)
        if stop.charging is not None:
            charge = stop.charging
            if type(charge.connector_compatible) is not bool or type(charge.station_available) is not bool:
                raise InputDataError(f"{stop.stop_id}: charger availability/compatibility must be Boolean")
            amount = _nonnegative(charge.energy_added_kwh, f"{stop.stop_id}.charge_kwh")
            power = _nonnegative(charge.effective_power_kw, f"{stop.stop_id}.effective_power_kw")
            seconds = _nonnegative(charge.charging_duration_s, f"{stop.stop_id}.charge_duration_s")
            access_start = _decimal(charge.access_from_utc_s, f"{stop.stop_id}.charger_start")
            access_end = _decimal(charge.access_until_utc_s, f"{stop.stop_id}.charger_end")
            if access_start > access_end:
                raise InputDataError(f"{stop.stop_id}: invalid charger access window")
            service_duration = _nonnegative(stop.service_duration_s, f"{stop.stop_id}.service_duration_s")
            if (not charge.connector_compatible or not charge.station_available
                or seconds > service_duration
                or visit.service_start_utc_s < access_start
                or visit.service_start_utc_s + seconds > access_end
                or amount > power * seconds / Decimal(3600)
                or remaining + amount > capacity):
                failures.append(stop.stop_id)
            else:
                remaining += amount
        trace.append(remaining)
    return EnergyCheck(not failures, "ENERGY_INFEASIBLE" if failures else None,
                       tuple(trace), tuple(failures))
