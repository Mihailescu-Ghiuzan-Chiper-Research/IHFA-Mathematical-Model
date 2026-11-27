"""Evidence-building pipeline feeding the Baseline Allocation Mechanism.

The geospatial pool is bounded *before* route and feature computation.
External checks C-01, C-02, C-03, C-06 and C-09 must be supplied by
competent upstream services; they are not guessed from incomplete inputs.
C-10 remains a reservation-time transactional check outside this module.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from types import MappingProxyType
from typing import Iterable, Mapping

from .eligibility import ExternalEvidence, evaluate_external
from .feasibility import (EVProfile, RouteStop, check_capacity,
                          check_ev_energy, check_time_windows)
from .features import (ComputedFeatures, FeatureParameters, FreshnessInputs,
                       FreshnessLimits, RawFeatureInputs, check_freshness,
                       compute_features)
from .reference import (CandidateEvidence, ELIMINATION_REASONS, Elimination,
                        EvaluationResult, FreshnessPolicy, InputDataError,
                        Ruleset, _decimal, evaluate)

EXTERNAL_CHECKS = ("C-01", "C-02", "C-03", "C-06", "C-09")


@dataclass(frozen=True)
class ProposedRoute:
    capacities: Mapping[str, object]
    initial_load: Mapping[str, object]
    departure_utc_s: object
    stops: tuple[RouteStop, ...]
    ev_profile: EVProfile | None
    external_non_ev_energy_feasible: bool | None


@dataclass(frozen=True)
class RawCandidate:
    candidate_id: str
    pickup_distance_m: object
    external_checks: Mapping[str, bool] | ExternalEvidence
    route: ProposedRoute
    observations: FreshnessInputs
    feature_inputs: RawFeatureInputs


@dataclass(frozen=True)
class PipelineResult:
    evaluation: EvaluationResult
    computed_features: Mapping[str, ComputedFeatures]
    invalid_inputs: Mapping[str, str]
    config_id: str


def _evaluate_raw_impl(
    candidates: Iterable[RawCandidate],
    ruleset: Ruleset,
    params: FeatureParameters,
    freshness_limits: FreshnessLimits,
) -> PipelineResult:
    """Evaluate raw candidates under explicit versions, policies and parameters.

    Input errors are recorded as candidate eliminations, not silently replaced
    with numerical defaults. An invalid pool distance or duplicate identifier
    prevents the evaluation itself from being defined.
    """
    records = list(candidates)
    ids = [candidate.candidate_id for candidate in records]
    if not all(isinstance(cid, str) and cid.strip() for cid in ids):
        raise InputDataError("each candidate requires a canonical ID")
    if len(set(ids)) != len(ids):
        raise InputDataError("candidate IDs must be distinct")
    distances = []
    for candidate in records:
        distance = _decimal(candidate.pickup_distance_m, "pickup_distance_m")
        if distance < 0:
            raise InputDataError("pickup distance must be nonnegative")
        distances.append((distance, candidate.candidate_id, candidate))
    selected = sorted(distances, key=lambda item: (item[0], item[1]))[:ruleset.max_pool_size]
    evidence = []
    computed: dict[str, ComputedFeatures] = {}
    invalid: dict[str, str] = {}
    eliminated_invalid: list[Elimination] = []
    for distance, cid, item in selected:
        try:
            if isinstance(item.external_checks, ExternalEvidence):
                verified_external = evaluate_external(item.external_checks)
            else:
                verified_external = item.external_checks
                if set(verified_external) != set(EXTERNAL_CHECKS) or any(
                    type(val) is not bool for val in verified_external.values()
                ):
                    raise InputDataError("exactly five explicit external Boolean checks are required")
            route = item.route
            cap = check_capacity(route.capacities, route.initial_load, route.stops)
            timing = check_time_windows(route.departure_utc_s, route.stops)
            if route.ev_profile is not None:
                if route.external_non_ev_energy_feasible is not None:
                    raise InputDataError("non-EV energy verdict is incompatible with EV profile")
                energy_ok = check_ev_energy(route.ev_profile, route.stops, timing.visits).feasible
            else:
                if type(route.external_non_ev_energy_feasible) is not bool:
                    raise InputDataError("non-electric energy feasibility requires an explicit external verdict")
                energy_ok = route.external_non_ev_energy_feasible
            fresh = check_freshness(item.observations, freshness_limits)
            checks = {**verified_external, "C-04": cap.feasible,
                      "C-05": timing.feasible, "C-07": fresh.feasible,
                      "C-08": energy_ok}
            elig = all(value or (key == "C-07" and ruleset.freshness_policy == FreshnessPolicy.SOFT)
                       for key, value in checks.items())
            features: Mapping[str, Decimal] = {}
            if elig:
                if cap.load_ratio is None:
                    raise InputDataError("feasible capacity result lacks occupancy ratio")
                raw = replace(item.feature_inputs, load_ratio=cap.load_ratio,
                              position_age_s=fresh.position_age_s,
                              availability_age_s=fresh.availability_age_s)
                result = compute_features(raw, params)
                features = result.normalized
                computed[cid] = result
            raw_metrics = item.feature_inputs
            evidence.append(CandidateEvidence(
                cid, distance, raw_metrics.eta_pickup_s,
                raw_metrics.sla_slack_s, raw_metrics.stability.recent_replans,
                checks, True, features,
            ))
        except InputDataError as exc:
            invalid[cid] = str(exc)
            eliminated_invalid.append(Elimination(cid, "DATA", "INPUT_INVALID"))
    baseline = evaluate(evidence, ruleset)
    # Preserve all bounded-pool IDs, including candidates rejected for bad data.
    elimination_map = {e.candidate_id: e for e in (*baseline.eliminated, *eliminated_invalid)}
    ordered_eliminations = tuple(elimination_map[cid] for _, cid, _ in selected if cid in elimination_map)
    result = EvaluationResult(ruleset.version, tuple(cid for _, cid, _ in selected),
                              baseline.ranked, ordered_eliminations)
    return PipelineResult(result, MappingProxyType(computed), MappingProxyType(invalid), params.config_id)


def evaluate_raw(
    candidates: Iterable[RawCandidate],
    ruleset: Ruleset,
    params: FeatureParameters,
    freshness_limits: FreshnessLimits,
) -> PipelineResult:
    """Run the full calculation under the declared numeric precision policy."""
    with localcontext() as ctx:
        ctx.prec = params.decimal_precision
        return _evaluate_raw_impl(candidates, ruleset, params, freshness_limits)
