"""Eight reproducible scoring features for heterogeneous-fleet allocation.

All calibration constants are explicit, versioned inputs, not inferred
measurements or publication results. The normalized vector is compatible with
the Baseline Allocation Mechanism's weighted scoring function.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, localcontext
from types import MappingProxyType
from typing import Mapping

from .reference import CRITERIA, InputDataError, _decimal


def _num(value: object, name: str, *, positive: bool = False) -> Decimal:
    number = _decimal(value, name)
    if number < 0 or (positive and number == 0):
        raise InputDataError(f"{name} must be {'positive' if positive else 'nonnegative'}")
    return number


def _unit(value: Decimal) -> Decimal:
    return max(Decimal(0), min(Decimal(1), value))


def _count(value: int, field: str) -> int:
    if type(value) is not int or value < 0:
        raise InputDataError(f"{field} must be a nonnegative integer")
    return value


@dataclass(frozen=True)
class FreshnessInputs:
    decision_utc_s: object
    position_occurred_utc_s: object
    availability_occurred_utc_s: object


@dataclass(frozen=True)
class FreshnessLimits:
    max_position_age_s: object
    max_availability_age_s: object
    max_clock_skew_s: object


@dataclass(frozen=True)
class FreshnessCheck:
    feasible: bool
    position_age_s: Decimal
    availability_age_s: Decimal
    clock_skew_tolerated: bool


def check_freshness(stamps: FreshnessInputs, limits: FreshnessLimits) -> FreshnessCheck:
    """C-07: age at decision time, not the transport reception delay."""
    now = _decimal(stamps.decision_utc_s, "decision_utc_s")
    position = _decimal(stamps.position_occurred_utc_s, "position_occurred_utc_s")
    availability = _decimal(stamps.availability_occurred_utc_s, "availability_occurred_utc_s")
    skew = _num(limits.max_clock_skew_s, "max_clock_skew_s")
    max_pos = _num(limits.max_position_age_s, "max_position_age_s")
    max_avail = _num(limits.max_availability_age_s, "max_availability_age_s")
    if position - now > skew or availability - now > skew:
        raise InputDataError("observation timestamp exceeds declared clock-skew allowance")
    age_pos = max(Decimal(0), now - position)
    age_avail = max(Decimal(0), now - availability)
    return FreshnessCheck(age_pos <= max_pos and age_avail <= max_avail,
                          age_pos, age_avail, position > now or availability > now)


@dataclass(frozen=True)
class ReliabilityObservations:
    accepted_offers: int
    terminal_offers: int  # accepted + declined + expired, no duplicates
    completed_jobs: int
    evaluable_jobs: int  # excludes active and non-attributable cancellations
    incident_severity_sum: object


@dataclass(frozen=True)
class StabilityObservations:
    committed_old_stop_count: int
    max_added_delay_s: object
    inverted_old_stop_pairs: int
    recent_replans: int


@dataclass(frozen=True)
class FeatureParameters:
    """Parameters calibrated externally and frozen for each experiment."""

    config_id: str
    service_profile: str
    currency: str
    eta_max_s: object
    sla_margin_s: object
    freshness_tau_s: object
    cost_min: object
    cost_max: object
    reference_emissions_kg_co2e: object
    min_terminal_offers: int
    min_evaluable_jobs: int
    incident_reference_per_job: object
    reliability_weights: tuple[object, object, object]
    delay_horizon_s: object
    replan_reference_count: object
    stability_weights: tuple[object, object, object]
    decimal_precision: int

    def __post_init__(self) -> None:
        if not all(isinstance(x, str) and x.strip() for x in
                   (self.config_id, self.service_profile, self.currency)):
            raise InputDataError("config_id, service_profile and currency must be nonempty")
        for key in ("eta_max_s", "sla_margin_s", "freshness_tau_s",
                    "reference_emissions_kg_co2e", "incident_reference_per_job",
                    "delay_horizon_s", "replan_reference_count"):
            _num(getattr(self, key), key, positive=True)
        low = _num(self.cost_min, "cost_min")
        high = _num(self.cost_max, "cost_max")
        if low >= high:
            raise InputDataError("cost_max must exceed cost_min")
        if _count(self.min_terminal_offers, "min_terminal_offers") == 0 or _count(self.min_evaluable_jobs, "min_evaluable_jobs") == 0:
            raise InputDataError("minimum reliability sample sizes must be positive")
        if (type(self.decimal_precision) is not int or not 12 <= self.decimal_precision <= 100):
            raise InputDataError("decimal_precision must be an integer from 12 to 100")
        if len(self.reliability_weights) != 3 or len(self.stability_weights) != 3:
            raise InputDataError("reliability and stability use three internal weights")
        rel = tuple(_num(x, "reliability_weight") for x in self.reliability_weights)
        stab = tuple(_num(x, "stability_weight") for x in self.stability_weights)
        if rel[0] + rel[1] != Decimal(1) or rel[2] > 1:
            raise InputDataError("acceptance/completion weights must sum to one; incident weight <= 1")
        if sum(stab) != Decimal(1):
            raise InputDataError("stability weights must sum to one")
        object.__setattr__(self, "reliability_weights", rel)
        object.__setattr__(self, "stability_weights", stab)


@dataclass(frozen=True)
class RawFeatureInputs:
    eta_pickup_s: object
    load_ratio: object
    sla_slack_s: object
    reliability: ReliabilityObservations
    cost_total: object
    cost_currency: str
    service_profile: str
    route_emissions_after_kg_co2e: object
    route_emissions_before_kg_co2e: object
    position_age_s: object
    availability_age_s: object
    stability: StabilityObservations


@dataclass(frozen=True)
class ComputedFeatures:
    normalized: Mapping[str, Decimal]
    raw: Mapping[str, Decimal]
    flags: tuple[str, ...]
    config_id: str


def compute_features(raw: RawFeatureInputs, params: FeatureParameters) -> ComputedFeatures:
    """Compute all eight scores; reject missing, incompatible or invalid inputs."""
    if raw.cost_currency != params.currency or raw.service_profile != params.service_profile:
        raise InputDataError("cost currency or service profile is not comparable")
    rel = raw.reliability
    for key in ("accepted_offers", "terminal_offers", "completed_jobs", "evaluable_jobs"):
        _count(getattr(rel, key), key)
    if rel.accepted_offers > rel.terminal_offers or rel.completed_jobs > rel.evaluable_jobs:
        raise InputDataError("reliability numerators cannot exceed denominators")
    st = raw.stability
    n = _count(st.committed_old_stop_count, "committed_old_stop_count")
    pairs = n * (n - 1) // 2
    inversions = _count(st.inverted_old_stop_pairs, "inverted_old_stop_pairs")
    replans = _count(st.recent_replans, "recent_replans")
    if inversions > pairs:
        raise InputDataError("old-stop inversions exceed pair count")
    delay = _num(st.max_added_delay_s, "max_added_delay_s")
    if n == 0 and delay != 0:
        raise InputDataError("cannot delay a non-existent committed stop")

    with localcontext() as ctx:
        ctx.prec = params.decimal_precision
        eta = _num(raw.eta_pickup_s, "eta_pickup_s")
        load = _num(raw.load_ratio, "load_ratio")
        slack = _decimal(raw.sla_slack_s, "sla_slack_s")
        cost = _num(raw.cost_total, "cost_total")
        after = _num(raw.route_emissions_after_kg_co2e, "route_emissions_after_kg_co2e")
        before = _num(raw.route_emissions_before_kg_co2e, "route_emissions_before_kg_co2e")
        age_pos = _num(raw.position_age_s, "position_age_s")
        age_avail = _num(raw.availability_age_s, "availability_age_s")
        severity = _num(rel.incident_severity_sum, "incident_severity_sum")

        flags = []
        if rel.terminal_offers < params.min_terminal_offers or rel.evaluable_jobs < params.min_evaluable_jobs:
            reliability = Decimal("0.5")  # documented neutral score, not an estimated rate
            flags.append("INSUFFICIENT_RELIABILITY_SAMPLE")
        else:
            acceptance = Decimal(rel.accepted_offers) / rel.terminal_offers
            completion = Decimal(rel.completed_jobs) / rel.evaluable_jobs
            incident_rate = severity / rel.evaluable_jobs
            incident = _unit(incident_rate / _num(params.incident_reference_per_job, "incident_reference_per_job", positive=True))
            a, c, i = params.reliability_weights
            reliability = _unit(acceptance * a + completion * c - incident * i)

        cost_min = _num(params.cost_min, "cost_min")
        cost_max = _num(params.cost_max, "cost_max")
        baseline_emissions = _num(params.reference_emissions_kg_co2e,
                                  "reference_emissions_kg_co2e", positive=True)
        marginal_emissions = after - before
        avoided_emissions = baseline_emissions - marginal_emissions
        old_pairs_ratio = Decimal(inversions) / pairs if pairs else Decimal(0)
        a, b, c = params.stability_weights
        disruption = (a * _unit(delay / _num(params.delay_horizon_s, "delay_horizon_s", positive=True))
                      + b * old_pairs_ratio
                      + c * _unit(Decimal(replans) / _num(params.replan_reference_count, "replan_reference_count", positive=True)))
        features = {
            "proximity": _unit(Decimal(1) - eta / _num(params.eta_max_s, "eta_max_s", positive=True)),
            "load": Decimal(1) - _unit(load),
            "sla": _unit(slack / _num(params.sla_margin_s, "sla_margin_s", positive=True)),
            "reliability": reliability,
            "cost": Decimal(1) - _unit((cost - cost_min) / (cost_max - cost_min)),
            "green": _unit(avoided_emissions / baseline_emissions),
            "fresh": (-max(age_pos, age_avail) / _num(params.freshness_tau_s, "freshness_tau_s", positive=True)).exp(),
            "stability": Decimal(1) - _unit(disruption),
        }
        if set(features) != set(CRITERIA):
            raise AssertionError("eight criteria were not computed")
        raw_measures = {
            "eta_pickup_s": eta, "load_ratio": load, "sla_slack_s": slack,
            "cost_total": cost, "marginal_emissions_kg_co2e": marginal_emissions,
            "reference_emissions_kg_co2e": baseline_emissions,
            "position_age_s": age_pos, "availability_age_s": age_avail,
            "incident_severity_sum": severity, "disruption_ratio": disruption,
        }
    return ComputedFeatures(MappingProxyType(features), MappingProxyType(raw_measures),
                            tuple(flags), params.config_id)
