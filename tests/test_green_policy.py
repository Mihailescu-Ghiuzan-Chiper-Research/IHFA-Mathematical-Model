import unittest
from decimal import Decimal

from fleet_allocation.green_policy import compare_sustainability
from fleet_allocation.reference import (CRITERIA, CandidateEvidence, FreshnessPolicy,
                                        InputDataError, Ruleset, evaluate)


def setup_comparison():
    rules = Ruleset("R-E2", {k: "0.125" for k in CRITERIA},
                    "0.1", FreshnessPolicy.STRICT, 10)
    def candidate(cid, ops, green):
        features = {k: ops for k in CRITERIA}
        features["green"] = green
        return CandidateEvidence(cid, 100, 10, 20, 0,
                                 {f"C-{i:02d}": True for i in range(1, 10)},
                                 True, features)
    evaluation = evaluate([candidate("A", "0.9", "0.9"),
                           candidate("B", "0.8", "1")], rules)
    return evaluation, rules


class EpsilonConstraintTests(unittest.TestCase):
    def test_zero_epsilon_preserves_best_operational_quality(self):
        ev, rules = setup_comparison()
        result = compare_sustainability(ev, rules, {"A": "10", "B": "1"}, epsilon="0")
        self.assertEqual(result.baseline.candidate_id, "A")
        self.assertEqual(result.epsilon_choice.candidate_id, "A")
        self.assertEqual(result.eligible_within_epsilon, ("A",))

    def test_epsilon_allows_cleaner_candidate_but_not_unbounded_loss(self):
        ev, rules = setup_comparison()
        result = compare_sustainability(ev, rules, {"A": "10", "B": "1"}, epsilon="0.1")
        self.assertEqual(result.baseline.candidate_id, "A")
        self.assertEqual(result.epsilon_choice.candidate_id, "B")
        self.assertEqual(result.epsilon_choice.operational_utility, Decimal("0.8"))
        self.assertEqual(result.eligible_within_epsilon, ("A", "B"))

    def test_strict_comparable_emission_evidence(self):
        ev, rules = setup_comparison()
        with self.assertRaises(InputDataError):
            compare_sustainability(ev, rules, {"A": "10"}, epsilon="0.1")
        with self.assertRaises(InputDataError):
            compare_sustainability(ev, rules, {"A": "NaN", "B": "1"}, epsilon="0.1")

    def test_epsilon_outside_normalized_range_rejected(self):
        ev, rules = setup_comparison()
        with self.assertRaises(InputDataError):
            compare_sustainability(ev, rules, {"A": "10", "B": "1"}, epsilon="-0.01")

    def test_changed_ruleset_version_rejected(self):
        ev, rules = setup_comparison()
        changed = Ruleset("other", {k: "0.125" for k in CRITERIA},
                          "0.1", FreshnessPolicy.STRICT, 10)
        with self.assertRaises(InputDataError):
            compare_sustainability(ev, changed, {"A": "10", "B": "1"}, epsilon="0.1")

    def test_emission_negative_marginal_value_valid(self):
        ev, rules = setup_comparison()
        res = compare_sustainability(ev, rules, {"A": "10", "B": "-1"}, epsilon="1")
        self.assertEqual(res.epsilon_choice.candidate_id, "B")


if __name__ == "__main__":
    unittest.main()
