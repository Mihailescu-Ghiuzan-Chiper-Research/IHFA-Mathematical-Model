"""Deterministic route-planner regression tests."""
import unittest
from decimal import Decimal

from fleet_allocation.feasibility import ChargingPlan, EVProfile
from fleet_allocation.reference import InputDataError
from fleet_allocation.route_planner import (ArcEvidence, InsertionProblem, PlannedStop,
                                            plan_insertion)


def stop(sid, delta="0", *, late="10000", charge=None):
    return PlannedStop(sid, 0, 0, late, "start_by", {"kg": delta}, charge)


def matrix(ids, energy="1"):
    a = {("O", dest): 1 for dest in ids}
    a.update({(source, dest): 1 for source in ids for dest in ids if source != dest})
    e = {k: energy for k in a}
    return ArcEvidence("synthetic-map-1", a, e)


def problem(*, old=None, pickup=None, delivery=None, cap="10", ev=None,
            charges=(), max_charges=0, budget=100, locked=0):
    if old is None:
        old = (stop("A"), stop("B"))
    if pickup is None:
        pickup = stop("P", "3")
    if delivery is None:
        delivery = stop("D", "-3")
    all_ids = [x.stop_id for x in (*old, pickup, delivery, *charges)]
    return InsertionProblem("snapshot-1", "rules-1", "O", 0, old, pickup, delivery,
                            {"kg": cap}, {"kg": 0}, matrix(all_ids),
                            ev_profile=ev,
                            non_ev_energy_feasible=None if ev else True,
                            admissible_chargers=charges, max_new_charges=max_charges,
                            locked_old_prefix=locked, max_evaluations=budget)


class RoutePlannerTests(unittest.TestCase):
    def test_exhaustive_order_and_old_stop_delay_priority(self):
        result = plan_insertion(problem())
        self.assertEqual(result.status, "OPTIMAL_IN_DOMAIN")
        self.assertTrue(result.exhaustive)
        self.assertEqual(result.evaluated, 6)
        self.assertEqual(result.feasible, 6)
        self.assertEqual(result.selected.stop_ids, ("A", "B", "P", "D"))
        self.assertEqual(result.selected.max_old_delay_s, Decimal(0))
        self.assertEqual(result.selected.duration_s, Decimal(4))

    def test_locked_prefix_keeps_committed_stops_first(self):
        result = plan_insertion(problem(locked=2))
        self.assertEqual(result.evaluated, 1)
        self.assertEqual(result.selected.stop_ids, ("A", "B", "P", "D"))

    def test_all_insertions_violate_pickup_window(self):
        result = plan_insertion(problem(pickup=stop("P", "3", late="0")))
        self.assertEqual(result.status, "NO_FEASIBLE_INSERTION")
        self.assertIsNone(result.selected)
        self.assertEqual(result.rejections["C-05"], 6)

    def test_all_insertions_violate_capacity(self):
        result = plan_insertion(problem(cap="2"))
        self.assertEqual(result.status, "NO_FEASIBLE_INSERTION")
        self.assertEqual(result.rejections["C-04"], 6)

    def test_search_limit_not_misreported_as_optimum(self):
        result = plan_insertion(problem(budget=1))
        self.assertEqual(result.evaluated, 1)
        self.assertFalse(result.exhaustive)
        self.assertEqual(result.status, "FEASIBLE_BOUNDED")

    def test_charger_is_reached_before_energy_added(self):
        battery = EVProfile("4", "2", "0.5")
        charge = ChargingPlan("2", "2", "3600", True, True, 0, 10000)
        result = plan_insertion(problem(old=(), ev=battery,
                                        charges=(stop("C", charge=charge),),
                                        max_charges=1))
        self.assertEqual(result.status, "OPTIMAL_IN_DOMAIN")
        self.assertEqual(result.selected.stop_ids, ("C", "P", "D"))
        self.assertTrue(all(x >= Decimal("0.5") for x in
                            result.selected.remaining_energy_kwh))
        self.assertGreater(result.rejections["C-08"], 0)

    def test_no_unobserved_travel_data_is_imputed(self):
        p = problem()
        bad = InsertionProblem(p.snapshot_id, p.ruleset_version, p.origin_id,
                               p.departure_utc_s, p.old_stops, p.pickup,
                               p.delivery, p.capacities, p.initial_load,
                               ArcEvidence("incomplete", {("O", "A"): 1}),
                               non_ev_energy_feasible=True)
        with self.assertRaises(InputDataError):
            plan_insertion(bad)

    def test_unbalanced_pickup_delivery_fails_closed(self):
        with self.assertRaises(InputDataError):
            plan_insertion(problem(delivery=stop("D", "-2")))


if __name__ == "__main__":
    unittest.main()
