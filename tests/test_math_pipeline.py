"""Executable contracts for route feasibility, scoring and raw-data integration."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal, localcontext
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fleet_allocation.eligibility import (  # noqa: E402
    ComplianceEvidence, ExternalEvidence, GeographyEvidence, OperationalEvidence,
    OrganizationEvidence, ServiceEvidence, evaluate_external,
)
from fleet_allocation.feasibility import (  # noqa: E402
    ChargingPlan, EVProfile, RouteStop, check_capacity, check_ev_energy, check_time_windows,
)
from fleet_allocation.features import (  # noqa: E402
    FeatureParameters, FreshnessInputs, FreshnessLimits,
    RawFeatureInputs, ReliabilityObservations, StabilityObservations,
    check_freshness, compute_features,
)
from fleet_allocation.pipeline import (  # noqa: E402
    ProposedRoute, RawCandidate, evaluate_raw,
)
from fleet_allocation.reference import (  # noqa: E402
    CRITERIA, FreshnessPolicy, InputDataError, Ruleset,
)


def stop(key, *, travel=10, service=5, earliest=0, latest=1000,
         semantics="finish_by", change=None, energy="1", charge=None):
    return RouteStop(key, travel, service, earliest, latest, semantics,
                     change if change is not None else {}, energy, charge)


def params():
    # Explicit synthetic fixtures, not empirical calibration results.
    return FeatureParameters(
        "fixture-config-2026", "standard", "EUR", "100", "50", "20",
        "20", "120", "10", 2, 2, "0.5",
        ("0.4", "0.6", "0.2"), "100", "2",
        ("0.5", "0.25", "0.25"), 28,
    )


def sample_features():
    return RawFeatureInputs(
        "20", None, "25", ReliabilityObservations(3, 4, 2, 2, "0.5"),
        "70", "EUR", "standard", "10", "6", None, None,
        StabilityObservations(3, "20", 1, 1),
    )


def rules(**changes):
    values = dict(version="fixture-policy-2026", weights={key: "0.125" for key in CRITERIA},
                  delta_operational="0.1", freshness_policy=FreshnessPolicy.STRICT,
                  max_pool_size=10)
    values.update(changes)
    return Ruleset(**values)


def raw_candidate(key="r1", *, checks=None, cap=None, route=None, obs=None, feature=None, dist=50):
    if route is None:
        route = ProposedRoute(
            cap if cap is not None else {"kg": "100"}, {"kg": "0"}, "100",
            (stop("pickup", change={"kg": "10"}), stop("delivery", change={"kg": "-10"})),
            EVProfile("10", "5", "1"), None,
        )
    return RawCandidate(
        key, dist,
        checks if checks is not None else {key: True for key in ("C-01", "C-02", "C-03", "C-06", "C-09")},
        route, obs if obs is not None else FreshnessInputs("100", "90", "95"),
        feature if feature is not None else sample_features(),
    )


class CapacityTests(unittest.TestCase):
    def test_capacity_on_each_segment_and_normalized_peak(self):
        route = (stop("pickup", change={"kg": "20", "m3": "2"}),
                 stop("delivery", change={"kg": "-20", "m3": "-2"}))
        res = check_capacity({"kg": 50, "m3": 4}, {"kg": 10, "m3": 1}, route)
        self.assertTrue(res.feasible)
        self.assertEqual(res.load_ratio, Decimal("0.75"))
        self.assertEqual(res.load_after_stop[0]["kg"], Decimal(30))
        self.assertEqual(res.load_after_stop[1]["kg"], Decimal(10))

    def test_overload_in_intermediate_segment_not_hidden_by_final_unload(self):
        route = (stop("pickup", change={"kg": 80}),
                 stop("delivery", change={"kg": -80}))
        res = check_capacity({"kg": 50}, {"kg": 0}, route)
        self.assertFalse(res.feasible)
        self.assertEqual(res.reason, "INSUFFICIENT_CAPACITY")
        self.assertEqual(res.load_ratio, Decimal("1.6"))

    def test_zero_relevant_capacity_is_infeasible(self):
        res = check_capacity({"kg": 0}, {"kg": 0}, [stop("x")])
        self.assertFalse(res.feasible)
        self.assertIsNone(res.load_ratio)

    def test_negative_load_and_undeclared_dimension_not_accepted(self):
        bad = check_capacity({"kg": 10}, {"kg": 0}, [stop("x", change={"kg": -1})])
        self.assertFalse(bad.feasible)
        with self.assertRaises(InputDataError):
            check_capacity({"kg": 10}, {"kg": 0}, [stop("x", change={"m3": 1})])


class TimeTests(unittest.TestCase):
    def test_waiting_is_included_in_departure(self):
        route = (stop("a", travel=5, earliest=110, latest=125, service=10),
                 stop("b", travel=10, earliest=0, latest=150, service=2))
        result = check_time_windows(100, route)
        self.assertTrue(result.feasible)
        self.assertEqual(result.visits[0].arrival_utc_s, Decimal(105))
        self.assertEqual(result.visits[0].departure_utc_s, Decimal(120))
        self.assertEqual(result.visits[1].arrival_utc_s, Decimal(130))

    def test_start_vs_finish_deadline_semantics(self):
        a = stop("a", earliest=100, latest=115, service=10)
        self.assertFalse(check_time_windows(100, [a]).feasible)
        self.assertTrue(check_time_windows(100, [replace(a, deadline_semantics="start_by")]).feasible)

    def test_late_old_stop_is_detected(self):
        result = check_time_windows(100, (stop("new", travel=10),
                                          stop("committed", travel=10, latest=120)))
        self.assertFalse(result.feasible)
        self.assertEqual(result.violated_stops, ("committed",))

    def test_invalid_deadline_semantics_rejected(self):
        with self.assertRaises(InputDataError):
            check_time_windows(100, [stop("x", semantics="unspecified")])


class EnergyTests(unittest.TestCase):
    def test_charging_enables_later_segment(self):
        charge = ChargingPlan("4", "10", "1800", True, True, "100", "2000")
        route = (stop("charger", energy=3, service=1800, charge=charge),
                 stop("delivery", energy=6))
        times = check_time_windows(100, route)
        result = check_ev_energy(EVProfile(10, 8, 2), route, times.visits)
        self.assertTrue(result.feasible)
        self.assertEqual(result.remaining_energy_kwh, (Decimal(9), Decimal(3)))

    def test_no_energy_to_reach_charger_cannot_be_repaired_after_arrival(self):
        charge = ChargingPlan(4, 10, 1800, True, True, 100, 2000)
        route = (stop("charger", energy=7, service=1800, charge=charge),)
        result = check_ev_energy(EVProfile(10, 8, 2), route,
                                 check_time_windows(100, route).visits)
        self.assertFalse(result.feasible)
        self.assertEqual(result.violated_stops, ("charger",))

    def test_power_and_capacity_constraints(self):
        charge = ChargingPlan(6, 10, 1800, True, True, 100, 2000)  # max 5 kWh
        route = (stop("charger", energy=1, service=1800, charge=charge),)
        result = check_ev_energy(EVProfile(10, 8, 2), route,
                                 check_time_windows(100, route).visits)
        self.assertFalse(result.feasible)
        overcap = replace(route[0], charging=replace(charge, energy_added_kwh=4))
        result2 = check_ev_energy(EVProfile(10, 8, 2), [overcap],
                                  check_time_windows(100, [overcap]).visits)
        self.assertFalse(result2.feasible)

    def test_connector_and_station_access(self):
        charge = ChargingPlan(2, 10, 1800, False, True, 100, 2000)
        route = (stop("charger", energy=1, service=1800, charge=charge),)
        result = check_ev_energy(EVProfile(10, 8, 2), route,
                                 check_time_windows(100, route).visits)
        self.assertFalse(result.feasible)

    def test_unknown_consumption_rejected(self):
        route = (stop("delivery", energy=None),)
        with self.assertRaises(InputDataError):
            check_ev_energy(EVProfile(10, 8, 2), route,
                            check_time_windows(100, route).visits)


class FeaturesTests(unittest.TestCase):
    def test_freshness_uses_both_observations(self):
        r = check_freshness(FreshnessInputs(100, 80, 90), FreshnessLimits(25, 15, 2))
        self.assertTrue(r.feasible)
        self.assertEqual((r.position_age_s, r.availability_age_s), (20, 10))
        self.assertFalse(check_freshness(FreshnessInputs(100, 79, 90),
                                         FreshnessLimits(20, 15, 2)).feasible)

    def test_future_timestamp_skew_guard(self):
        with self.assertRaises(InputDataError):
            check_freshness(FreshnessInputs(100, 104, 100), FreshnessLimits(25, 15, 2))
        tolerated = check_freshness(FreshnessInputs(100, 101, 100), FreshnessLimits(25, 15, 2))
        self.assertTrue(tolerated.clock_skew_tolerated)
        self.assertEqual(tolerated.position_age_s, 0)

    def test_normalized_scores_and_raw_trace(self):
        x = compute_features(replace(sample_features(), load_ratio="0.6",
                                     position_age_s="20", availability_age_s="10"), params())
        self.assertEqual(set(x.normalized), set(CRITERIA))
        expected = {"proximity": "0.8", "load": "0.4", "sla": "0.5",
                    "reliability": "0.8", "cost": "0.5", "green": "0.6"}
        for key, value in expected.items():
            self.assertEqual(x.normalized[key], Decimal(value), key)
        self.assertTrue(Decimal("0.36") < x.normalized["fresh"] < Decimal("0.37"))
        self.assertTrue(Decimal("0.69") < x.normalized["stability"] < Decimal("0.70"))
        self.assertEqual(x.raw["marginal_emissions_kg_co2e"], 4)

    def test_insufficient_reliability_is_neutral_and_flagged(self):
        r = replace(sample_features(), load_ratio="0.2", position_age_s=1,
                    availability_age_s=2,
                    reliability=ReliabilityObservations(0, 0, 0, 0, 0))
        x = compute_features(r, params())
        self.assertEqual(x.normalized["reliability"], Decimal("0.5"))
        self.assertIn("INSUFFICIENT_RELIABILITY_SAMPLE", x.flags)

    def test_no_currency_or_profile_fallback(self):
        x = replace(sample_features(), load_ratio=0, position_age_s=0,
                    availability_age_s=0, cost_currency="USD")
        with self.assertRaises(InputDataError):
            compute_features(x, params())

    def test_config_denominators_and_weights_are_validated(self):
        with self.assertRaises(InputDataError):
            replace(params(), reference_emissions_kg_co2e=0)
        with self.assertRaises(InputDataError):
            replace(params(), stability_weights=("0.3", "0.3", "0.3"))
        with self.assertRaises(InputDataError):
            replace(params(), decimal_precision=0)

    def test_old_stops_control_inversion_denominator(self):
        x = replace(sample_features(), load_ratio=0, position_age_s=0,
                    availability_age_s=0,
                    stability=StabilityObservations(1, 0, 1, 0))
        with self.assertRaises(InputDataError):
            compute_features(x, params())

    def test_green_uses_comparable_emissions_not_energy_denominator(self):
        x = replace(sample_features(), load_ratio=0, position_age_s=0,
                    availability_age_s=0, route_emissions_after_kg_co2e=15,
                    route_emissions_before_kg_co2e=2)
        result = compute_features(x, params())
        self.assertEqual(result.normalized["green"], 0)


class PipelineTests(unittest.TestCase):
    def run_candidate(self, item, policy=None, limits=None):
        return evaluate_raw([item], policy or rules(), params(), limits or FreshnessLimits(30, 30, 2))

    def test_input_data_computed_and_ranked(self):
        result = self.run_candidate(raw_candidate())
        self.assertEqual(len(result.evaluation.ranked), 1)
        self.assertEqual(result.evaluation.ranked[0].candidate_id, "r1")
        self.assertEqual(result.computed_features["r1"].normalized["load"], Decimal("0.9"))
        self.assertEqual(result.evaluation.ruleset_version, "fixture-policy-2026")

    def test_reject_capacity_violation(self):
        item = raw_candidate(cap={"kg": "5"})
        result = self.run_candidate(item)
        self.assertEqual(result.evaluation.eliminated[0].reason, "INSUFFICIENT_CAPACITY")
        self.assertFalse(result.computed_features)

    def test_reject_time_violation(self):
        base = raw_candidate()
        route = replace(base.route, stops=(stop("pickup", latest=100), stop("delivery")))
        result = self.run_candidate(replace(base, route=route))
        self.assertEqual(result.evaluation.eliminated[0].reason, "TIME_WINDOW_INFEASIBLE")

    def test_reject_ev_energy_violation(self):
        base = raw_candidate()
        route = replace(base.route, ev_profile=EVProfile(10, 1, 1))
        result = self.run_candidate(replace(base, route=route))
        self.assertEqual(result.evaluation.eliminated[0].reason, "ENERGY_INFEASIBLE")

    def test_external_checks_are_not_guessed(self):
        base = raw_candidate()
        checks = dict(base.external_checks)
        checks["C-01"] = False
        result = self.run_candidate(replace(base, external_checks=checks))
        self.assertEqual(result.evaluation.eliminated[0].reason, "ORGANIZATION_NOT_AUTHORIZED")

    def test_strict_and_soft_freshness_policies(self):
        item = raw_candidate(obs=FreshnessInputs(100, 0, 0))
        self.assertEqual(self.run_candidate(item).evaluation.eliminated[0].reason, "STALE_DATA")
        soft = self.run_candidate(item, rules(freshness_policy=FreshnessPolicy.SOFT))
        self.assertEqual(soft.evaluation.ranked[0].warnings, ("STALE_DATA",))

    def test_invalid_input_is_eliminated_without_poisoning_other_candidate(self):
        broken = raw_candidate("bad", obs=FreshnessInputs(100, 104, 100))
        okay = raw_candidate("good")
        result = evaluate_raw([broken, okay], rules(), params(), FreshnessLimits(30, 30, 2))
        self.assertEqual([x.candidate_id for x in result.evaluation.ranked], ["good"])
        self.assertEqual(result.evaluation.eliminated[0].reason, "INPUT_INVALID")
        self.assertIn("bad", result.invalid_inputs)
        self.assertEqual(set(result.evaluation.considered), {"bad", "good"})

    def test_pool_limit_precedes_any_feature_or_route_calculation(self):
        invalid_far = raw_candidate("far", dist=1000,
                                    obs=FreshnessInputs(100, 10000, 10000))
        near = raw_candidate("near", dist=5)
        result = evaluate_raw([invalid_far, near], rules(max_pool_size=1), params(),
                              FreshnessLimits(30, 30, 2))
        self.assertEqual(result.evaluation.considered, ("near",))
        self.assertFalse(result.invalid_inputs)

    def test_non_ev_needs_explicit_energy_verdict(self):
        item = raw_candidate()
        route = replace(item.route, ev_profile=None, external_non_ev_energy_feasible=None)
        result = self.run_candidate(replace(item, route=route))
        self.assertEqual(result.evaluation.eliminated[0].reason, "INPUT_INVALID")

    def test_numeric_context_does_not_change_ranking(self):
        items = [raw_candidate("a"), raw_candidate("b")]
        with localcontext() as ctx:
            ctx.prec = 12
            small = evaluate_raw(items, rules(), params(), FreshnessLimits(30, 30, 2))
        with localcontext() as ctx:
            ctx.prec = 44
            large = evaluate_raw(items, rules(), params(), FreshnessLimits(30, 30, 2))
        self.assertEqual(small.evaluation, large.evaluation)
        self.assertEqual(small.computed_features, large.computed_features)

    def test_deterministic_across_input_order(self):
        a, b = raw_candidate("a"), raw_candidate("b")
        result1 = evaluate_raw([a, b], rules(), params(), FreshnessLimits(30, 30, 2))
        result2 = evaluate_raw([b, a], rules(), params(), FreshnessLimits(30, 30, 2))
        self.assertEqual(result1.evaluation, result2.evaluation)


def structured_external():
    return ExternalEvidence(
        OrganizationEvidence(True, True, True),
        ServiceEvidence("standard", frozenset({"standard"}), frozenset({"standard"}),
                        frozenset({"cold_chain"}), frozenset({"cold_chain"}), True),
        GeographyEvidence(True, True, False),
        OperationalEvidence("available", True, "available", False, False, False),
        ComplianceEvidence(frozenset({"licence"}), frozenset({"licence"}),
                           frozenset({"inspection"}), frozenset({"inspection"}), True),
    )


class StructuredEligibilityTests(unittest.TestCase):
    def test_all_five_checks_from_structured_evidence(self):
        result = evaluate_external(structured_external())
        self.assertEqual(set(result), {"C-01", "C-02", "C-03", "C-06", "C-09"})
        self.assertTrue(all(result.values()))

    def test_inactive_agreement_fails_c01(self):
        x = structured_external()
        outcome = evaluate_external(replace(x, organization=replace(x.organization,
                                                     integration_agreement_active=False)))
        self.assertFalse(outcome["C-01"])
        self.assertTrue(outcome["C-02"])

    def test_vehicle_service_capability_fails_c02(self):
        x = structured_external()
        y = replace(x, service=replace(x.service, available_handling=frozenset()))
        self.assertFalse(evaluate_external(y)["C-02"])

    def test_authorized_cross_zone_is_explicit(self):
        x = structured_external()
        no = replace(x, geography=GeographyEvidence(True, False, False))
        yes = replace(x, geography=GeographyEvidence(True, False, True))
        self.assertFalse(evaluate_external(no)["C-03"])
        self.assertTrue(evaluate_external(yes)["C-03"])

    def test_busy_or_blocked_vehicle_fails_c06(self):
        x = structured_external()
        busy = replace(x, operation=replace(x.operation, vehicle_status="in_route"))
        blocked = replace(x, operation=replace(x.operation, blocked_by_incident=True))
        self.assertFalse(evaluate_external(busy)["C-06"])
        self.assertFalse(evaluate_external(blocked)["C-06"])

    def test_unverified_qualification_fails_c09(self):
        x = structured_external()
        y = replace(x, compliance=replace(x.compliance,
                                         agent_qualifications_verified=frozenset()))
        self.assertFalse(evaluate_external(y)["C-09"])

    def test_unclassified_status_is_input_invalid(self):
        x = structured_external()
        y = replace(x, operation=replace(x.operation, vehicle_status="external_new_status"))
        with self.assertRaises(InputDataError):
            evaluate_external(y)

    def test_structured_predicates_integrate_into_ranking(self):
        item = replace(raw_candidate(), external_checks=structured_external())
        good = evaluate_raw([item], rules(), params(), FreshnessLimits(30, 30, 2))
        self.assertEqual(len(good.evaluation.ranked), 1)
        x = structured_external()
        denied = replace(item, external_checks=replace(
            x, organization=replace(x.organization, source_organization_authorized=False)))
        bad = evaluate_raw([denied], rules(), params(), FreshnessLimits(30, 30, 2))
        self.assertEqual(bad.evaluation.eliminated[0].reason, "ORGANIZATION_NOT_AUTHORIZED")


if __name__ == "__main__":
    unittest.main()
