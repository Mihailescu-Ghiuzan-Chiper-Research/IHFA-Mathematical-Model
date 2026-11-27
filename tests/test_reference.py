"""Contract and boundary tests for the baseline allocation decision kernel."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fleet_allocation import (  # noqa: E402
    CRITERIA, HARD_CHECKS, CandidateEvidence, FreshnessPolicy,
    InputDataError, Ruleset, evaluate,
)


def rules(**changes):
    params = dict(version="reference-ruleset-example", weights={key: Decimal("0.125") for key in CRITERIA},
                  delta_operational="0.1", freshness_policy=FreshnessPolicy.STRICT,
                  max_pool_size=10)
    params.update(changes)
    return Ruleset(**params)


def candidate(cid, *, distance="100", green="0.4", eta="50", slack="20", replans=0, checks=None, features=None):
    scores = {key: "0.6" for key in CRITERIA}
    scores["green"] = green
    if features:
        scores.update(features)
    return CandidateEvidence(cid, distance, eta, slack, replans,
                             checks or {key: True for key in HARD_CHECKS}, True, scores)


class ReferenceTests(unittest.TestCase):
    def test_score_is_weighted_sum_with_fixed_ruleset(self):
        result = evaluate([candidate("A", features={key: "1" for key in CRITERIA})], rules())
        self.assertEqual(result.ranked[0].score, Decimal(1))
        self.assertEqual(result.ranked[0].band, 10)
        self.assertEqual(result.ruleset_version, "reference-ruleset-example")

    def test_hard_constraints_preserve_reason_codes(self):
        checks = {key: True for key in HARD_CHECKS}
        checks["C-04"] = False
        result = evaluate([candidate("overloaded", checks=checks)], rules())
        self.assertEqual(result.ranked, ())
        self.assertEqual((result.eliminated[0].check, result.eliminated[0].reason),
                         ("C-04", "INSUFFICIENT_CAPACITY"))

    def test_soft_staleness_keeps_valid_candidate_with_penalty(self):
        checks = {key: True for key in HARD_CHECKS}
        checks["C-07"] = False
        old = candidate("stale", checks=checks, features={"fresh": "0.2"})
        self.assertEqual(evaluate([old], rules()).eliminated[0].reason, "STALE_DATA")
        outcome = evaluate([old], rules(freshness_policy=FreshnessPolicy.SOFT))
        self.assertEqual(outcome.ranked[0].warnings, ("STALE_DATA",))

    def test_eliminated_candidate_requires_no_feature_vector(self):
        checks = {key: True for key in HARD_CHECKS}
        checks["C-01"] = False
        no_features = replace(candidate("unauthorized", checks=checks), features={})
        outcome = evaluate([no_features], rules())
        self.assertEqual(outcome.eliminated[0].reason, "ORGANIZATION_NOT_AUTHORIZED")

    def test_soft_stale_requires_reduced_freshness(self):
        checks = {key: True for key in HARD_CHECKS}
        checks["C-07"] = False
        with self.assertRaises(InputDataError):
            evaluate([candidate("stale", checks=checks, features={"fresh": "1"})],
                     rules(freshness_policy=FreshnessPolicy.SOFT))

    def test_invalid_semantics_are_not_softened(self):
        invalid = replace(candidate("bad"), data_valid=False)
        result = evaluate([invalid], rules(freshness_policy=FreshnessPolicy.SOFT))
        self.assertEqual(result.eliminated[0].reason, "INPUT_INVALID")

    def test_pool_is_geospatially_ranked_then_bounded(self):
        result = evaluate([candidate("far", distance=200), candidate("near", distance=10)],
                          rules(max_pool_size=1))
        self.assertEqual(result.considered, ("near",))

    def test_band_priority_is_not_simple_total_score_priority(self):
        # Scores in the same band: higher green wins even if the total is lower.
        a = candidate("A", green="0.1", features={"proximity": "0.9"})
        b = candidate("B", green="0.9", features={"proximity": "0.1"})
        result = evaluate([a, b], rules(delta_operational="0.2"))
        self.assertEqual(result.ranked[0].candidate_id, "B")
        self.assertEqual(result.ranked[0].band, result.ranked[1].band)

    def test_total_order_uses_eta_slack_replans_then_id(self):
        items = [candidate("z", eta=10, slack=30, replans=2),
                 candidate("a", eta=10, slack=30, replans=2),
                 candidate("c", eta=10, slack=20),
                 candidate("b", eta=5, slack=20)]
        ranked = evaluate(items, rules()).ranked
        self.assertEqual([row.candidate_id for row in ranked], ["b", "a", "z", "c"])

    def test_deterministic_under_input_permutation(self):
        items = [candidate("z"), candidate("b"), candidate("a")]
        a = evaluate(items, rules())
        b = evaluate(list(reversed(items)), rules())
        self.assertEqual(a, b)

    def test_reject_unknown_features_and_checks(self):
        with self.assertRaises(InputDataError):
            evaluate([replace(candidate("x"), checks={"C-01": True})], rules())
        with self.assertRaises(InputDataError):
            evaluate([candidate("x", features={"green": "2"})], rules())

    def test_reject_invalid_weights_delta_and_duplicates(self):
        with self.assertRaises(InputDataError):
            rules(weights={key: 0 for key in CRITERIA})
        with self.assertRaises(InputDataError):
            rules(delta_operational=0)
        with self.assertRaises(InputDataError):
            evaluate([candidate("x"), candidate("x")], rules())

    def test_fractional_delta_band_boundaries(self):
        a = candidate("a", features={key: "0.599" for key in CRITERIA})
        b = candidate("b", features={key: "0.600" for key in CRITERIA})
        ranked = evaluate([a, b], rules()).ranked
        self.assertEqual([(x.candidate_id, x.band) for x in ranked], [("b", 6), ("a", 5)])


if __name__ == "__main__":
    unittest.main()
