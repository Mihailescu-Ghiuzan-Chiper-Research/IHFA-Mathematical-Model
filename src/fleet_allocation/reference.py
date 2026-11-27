"""Deterministic ranking kernel for a heterogeneous-fleet allocation baseline.

The inputs are geospatially prefiltered candidate observations. This module
implements the pure decision stage; reservation (C-10), offers and transactional
confirmation belong to a separately implemented stateful service.

Research basis: the documented Baseline Allocation Mechanism and its
Mathematical Formulation. Internal working-document revisions do not
identify separate scientific models.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from enum import Enum
from typing import Iterable, Mapping
from types import MappingProxyType


CRITERIA = (
    "proximity", "load", "sla", "reliability", "cost",
    "green", "fresh", "stability",
)
HARD_CHECKS = tuple(f"C-{i:02d}" for i in range(1, 10))
ELIMINATION_REASONS = {
    "C-01": "ORGANIZATION_NOT_AUTHORIZED",
    "C-02": "SERVICE_PROFILE_MISMATCH",
    "C-03": "OUTSIDE_SERVICE_ZONE",
    "C-04": "INSUFFICIENT_CAPACITY",
    "C-05": "TIME_WINDOW_INFEASIBLE",
    "C-06": "RESOURCE_UNAVAILABLE",
    "C-07": "STALE_DATA",
    "C-08": "ENERGY_INFEASIBLE",
    "C-09": "QUALIFICATION_MISSING",
}


class InputDataError(ValueError):
    """Incomplete, invalid or non-comparable evidence; do not infer a value."""


class FreshnessPolicy(str, Enum):
    STRICT = "strict"
    SOFT = "soft"


def _decimal(value: object, field: str) -> Decimal:
    if isinstance(value, bool):
        raise InputDataError(f"{field} must be numeric, not boolean")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as error:
        raise InputDataError(f"{field} must be numeric") from error
    if not number.is_finite():
        raise InputDataError(f"{field} must be finite")
    return number


@dataclass(frozen=True)
class Ruleset:
    version: str
    weights: Mapping[str, object]
    delta_operational: object
    freshness_policy: FreshnessPolicy
    max_pool_size: int

    def __post_init__(self) -> None:
        if not isinstance(self.version, str) or not self.version.strip():
            raise InputDataError("ruleset version is required")
        if not isinstance(self.max_pool_size, int) or isinstance(self.max_pool_size, bool) or self.max_pool_size < 1:
            raise InputDataError("max_pool_size must be a positive integer")
        if set(self.weights) != set(CRITERIA):
            raise InputDataError("exactly eight named criterion weights are required")
        weights = {key: _decimal(self.weights[key], f"weights.{key}") for key in CRITERIA}
        if any(weight < 0 for weight in weights.values()):
            raise InputDataError("weights must be nonnegative")
        if sum(weights.values()) != Decimal(1):
            raise InputDataError("weights must sum to one")
        delta = _decimal(self.delta_operational, "delta_operational")
        if not Decimal(0) < delta <= Decimal(1):
            raise InputDataError("delta_operational must be in (0, 1]")
        try:
            policy = FreshnessPolicy(self.freshness_policy)
        except ValueError as error:
            raise InputDataError("freshness_policy must be strict or soft") from error
        object.__setattr__(self, "weights", MappingProxyType(weights))
        object.__setattr__(self, "delta_operational", delta)
        object.__setattr__(self, "freshness_policy", policy)


@dataclass(frozen=True)
class CandidateEvidence:
    """Evidence emitted by the candidate pool, feasibility and feature services.

    checks contains C-01...C-09: C-10 is evaluated atomically on reservation.
    Features are already normalized and all refer to the same ruleset/snapshot.
    """

    candidate_id: str
    pickup_distance_m: object
    eta_pickup_s: object
    sla_slack_s: object
    replan_count: int
    checks: Mapping[str, bool]
    data_valid: bool
    features: Mapping[str, object]


@dataclass(frozen=True)
class ScoredCandidate:
    candidate_id: str
    features: Mapping[str, Decimal]
    score: Decimal
    band: int
    eta_pickup_s: Decimal
    sla_slack_s: Decimal
    replan_count: int
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class Elimination:
    candidate_id: str
    check: str
    reason: str


@dataclass(frozen=True)
class EvaluationResult:
    ruleset_version: str
    considered: tuple[str, ...]
    ranked: tuple[ScoredCandidate, ...]
    eliminated: tuple[Elimination, ...]


def _validate_prefilter(candidate: CandidateEvidence) -> Decimal:
    if not isinstance(candidate.candidate_id, str) or not candidate.candidate_id.strip():
        raise InputDataError("candidate_id is required")
    if set(candidate.checks) != set(HARD_CHECKS):
        raise InputDataError(f"{candidate.candidate_id}: all C-01..C-09 checks are required")
    if any(type(value) is not bool for value in candidate.checks.values()):
        raise InputDataError(f"{candidate.candidate_id}: check results must be booleans")
    if type(candidate.data_valid) is not bool:
        raise InputDataError(f"{candidate.candidate_id}: data_valid must be boolean")
    distance = _decimal(candidate.pickup_distance_m, "pickup_distance_m")
    if distance < 0:
        raise InputDataError(f"{candidate.candidate_id}: negative distance")
    return distance


def _validate_rank_inputs(candidate: CandidateEvidence) -> tuple[Decimal, Decimal]:
    if set(candidate.features) != set(CRITERIA):
        raise InputDataError(f"{candidate.candidate_id}: eight normalized features are required")
    if not isinstance(candidate.replan_count, int) or isinstance(candidate.replan_count, bool) or candidate.replan_count < 0:
        raise InputDataError(f"{candidate.candidate_id}: replan_count must be nonnegative integer")
    eta = _decimal(candidate.eta_pickup_s, "eta_pickup_s")
    slack = _decimal(candidate.sla_slack_s, "sla_slack_s")
    if eta < 0:
        raise InputDataError(f"{candidate.candidate_id}: negative ETA")
    return eta, slack


def evaluate(candidates: Iterable[CandidateEvidence], ruleset: Ruleset) -> EvaluationResult:
    """Evaluate a bounded pool with documented filters, score and stable order.

    Input candidates must already pass source-specific location, tenancy and
    telemetry prefiltering. Their distance determines the bounded candidate pool.
    Invalid/incomplete evidence raises InputDataError rather than imputing values.
    """
    records = list(candidates)
    ids = [item.candidate_id for item in records]
    if len(ids) != len(set(ids)):
        raise InputDataError("candidate IDs must be unique")
    validated = [(item, _validate_prefilter(item)) for item in records]
    pool = sorted(validated, key=lambda row: (row[1], row[0].candidate_id))[:ruleset.max_pool_size]
    ranked: list[ScoredCandidate] = []
    eliminated: list[Elimination] = []
    for candidate, _ in pool:
        if not candidate.data_valid:
            eliminated.append(Elimination(candidate.candidate_id, "DATA", "INPUT_INVALID"))
            continue
        failure = next((code for code in HARD_CHECKS if not candidate.checks[code] and
                        not (code == "C-07" and ruleset.freshness_policy == FreshnessPolicy.SOFT)), None)
        if failure:
            eliminated.append(Elimination(candidate.candidate_id, failure, ELIMINATION_REASONS[failure]))
            continue
        eta, slack = _validate_rank_inputs(candidate)
        features = {key: _decimal(candidate.features[key], f"{candidate.candidate_id}.{key}")
                    for key in CRITERIA}
        if any(not Decimal(0) <= value <= Decimal(1) for value in features.values()):
            raise InputDataError(f"{candidate.candidate_id}: features must be in [0, 1]")
        warnings: tuple[str, ...] = ()
        if not candidate.checks["C-07"]:
            if features["fresh"] == Decimal(1):
                raise InputDataError(f"{candidate.candidate_id}: stale observations must have reduced freshness")
            warnings = ("STALE_DATA",)
        score = sum((ruleset.weights[key] * features[key] for key in CRITERIA), Decimal(0))
        band = int((score / ruleset.delta_operational).to_integral_value(rounding=ROUND_FLOOR))
        ranked.append(ScoredCandidate(candidate.candidate_id, MappingProxyType(features), score, band,
                                      eta, slack, candidate.replan_count, warnings))
    ranked.sort(key=lambda item: (
        -item.band, -item.features["green"], item.eta_pickup_s,
        -item.sla_slack_s, item.replan_count, item.candidate_id,
    ))
    return EvaluationResult(ruleset.version, tuple(item[0].candidate_id for item in pool),
                            tuple(ranked), tuple(eliminated))
