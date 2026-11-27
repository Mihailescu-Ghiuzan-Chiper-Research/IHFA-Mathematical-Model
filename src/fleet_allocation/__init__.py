"""Research implementation of allocation mechanisms for heterogeneous fleets."""

from .reference import (
    CRITERIA, HARD_CHECKS, CandidateEvidence, Elimination, EvaluationResult,
    FreshnessPolicy, InputDataError, Ruleset, ScoredCandidate, evaluate,
)
from .eligibility import (
    ComplianceEvidence, ExternalEvidence, GeographyEvidence, OperationalEvidence,
    OrganizationEvidence, ServiceEvidence, evaluate_external,
)
from .feasibility import (
    CapacityCheck, ChargingPlan, EVProfile, EnergyCheck, RouteStop, StopTiming,
    TimeCheck, check_capacity, check_ev_energy, check_time_windows,
)
from .features import (
    ComputedFeatures, FeatureParameters, FreshnessCheck, FreshnessInputs,
    FreshnessLimits, RawFeatureInputs, ReliabilityObservations, StabilityObservations,
    check_freshness, compute_features,
)
from .pipeline import PipelineResult, ProposedRoute, RawCandidate, evaluate_raw
from .transactions import AllocationStore, ResourceOption, Transition

__all__ = [
    "CRITERIA", "HARD_CHECKS", "CandidateEvidence", "Elimination", "EvaluationResult",
    "FreshnessPolicy", "InputDataError", "Ruleset", "ScoredCandidate", "evaluate",
    "ComplianceEvidence", "ExternalEvidence", "GeographyEvidence", "OperationalEvidence",
    "OrganizationEvidence", "ServiceEvidence", "evaluate_external",
    "CapacityCheck", "ChargingPlan", "EVProfile", "EnergyCheck", "RouteStop", "StopTiming",
    "TimeCheck", "check_capacity", "check_ev_energy", "check_time_windows",
    "ComputedFeatures", "FeatureParameters", "FreshnessCheck", "FreshnessInputs",
    "FreshnessLimits", "RawFeatureInputs", "ReliabilityObservations", "StabilityObservations",
    "check_freshness", "compute_features", "PipelineResult", "ProposedRoute", "RawCandidate",
    "evaluate_raw", "AllocationStore", "ResourceOption", "Transition",
]
