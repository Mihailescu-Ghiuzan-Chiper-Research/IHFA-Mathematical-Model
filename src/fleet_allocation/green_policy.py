"""E2 sustainability comparison against the unchanged band-based baseline.

The epsilon-constraint arm uses operational utility derived exclusively from
the seven non-green normalized features and chooses the lowest *marginal*
operational emissions in kg CO2e within an explicit utility-loss allowance.
Both arms receive the same eligible ranked candidates and physical estimates.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping

from .reference import EvaluationResult, InputDataError, Ruleset, ScoredCandidate, _decimal, CRITERIA


@dataclass(frozen=True)
class SustainabilityChoice:
    candidate_id: str
    operational_utility: Decimal
    marginal_emissions_kg_co2e: Decimal


@dataclass(frozen=True)
class SustainabilityComparison:
    baseline: SustainabilityChoice | None
    epsilon_choice: SustainabilityChoice | None
    epsilon: Decimal
    best_operational_utility: Decimal | None
    eligible_within_epsilon: tuple[str, ...]
    ruleset_version: str


def _operational_utility(candidate: ScoredCandidate, ruleset: Ruleset) -> Decimal:
    # Normalize by the non-green weight sum. The baseline itself retains
    # the green weight and its original banded comparator unchanged.
    denominator = Decimal(1) - ruleset.weights["green"]
    if denominator <= 0:
        raise InputDataError("E2 requires positive aggregate non-green weight")
    return sum((ruleset.weights[name] * candidate.features[name]
                for name in CRITERIA if name != "green"), Decimal(0)) / denominator


def compare_sustainability(
    evaluation: EvaluationResult,
    ruleset: Ruleset,
    marginal_emissions_kg_co2e: Mapping[str, object],
    *,
    epsilon: object,
) -> SustainabilityComparison:
    """Compare BAM with the proposed bounded-operational-loss selection.

    'epsilon' is an absolute difference on normalized operational utility;
    it is not a band width or a percentage of the BAM composite score.
    Feasibility and authorization are assumed to have been checked upstream.
    """
    if evaluation.ruleset_version != ruleset.version:
        raise InputDataError("evaluation and ruleset versions must match")
    limit = _decimal(epsilon, "epsilon")
    if not Decimal(0) <= limit <= Decimal(1):
        raise InputDataError("epsilon must lie in [0,1]")
    ranked = evaluation.ranked
    if not ranked:
        return SustainabilityComparison(None, None, limit, None, (), ruleset.version)
    _operational_utility(ranked[0], ruleset)  # fails if weights are all green
    expected = {x.candidate_id for x in ranked}
    if set(marginal_emissions_kg_co2e) != expected:
        raise InputDataError("one explicit physical marginal-emissions value per eligible candidate required")
    records = []
    for candidate in ranked:
        operational = _operational_utility(candidate, ruleset)
        emission = _decimal(marginal_emissions_kg_co2e[candidate.candidate_id],
                            f"{candidate.candidate_id}.marginal_emissions")
        records.append(SustainabilityChoice(candidate.candidate_id, operational, emission))
    by_id = {x.candidate_id: x for x in records}
    best_operational = max(x.operational_utility for x in records)
    allowed = [x for x in records if x.operational_utility >= best_operational - limit]
    if not allowed:
        raise AssertionError("operational best must always be eligible")
    # Minimize emissions first, maximize operational quality second, then ID.
    proposed = min(allowed, key=lambda x: (x.marginal_emissions_kg_co2e,
                                          -x.operational_utility, x.candidate_id))
    baseline = by_id[ranked[0].candidate_id]
    return SustainabilityComparison(baseline, proposed, limit, best_operational,
                                    tuple(sorted(x.candidate_id for x in allowed)),
                                    ruleset.version)
