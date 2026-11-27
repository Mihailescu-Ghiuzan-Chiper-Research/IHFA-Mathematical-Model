"""Executable transaction invariants for the allocation reference harness."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from fleet_allocation.reference import (CandidateEvidence, CRITERIA, EvaluationResult,
                                        FreshnessPolicy, InputDataError, Ruleset, evaluate)
from fleet_allocation.transactions import AllocationStore, ResourceOption


def ranked(*ids):
    weights = {k: '0.125' for k in CRITERIA}
    rules = Ruleset('fixture-ruleset', weights, '0.1', FreshnessPolicy.STRICT, 10)
    rows = []
    for n, cid in enumerate(ids):
        features = {k: '0.6' for k in CRITERIA}
        features['proximity'] = str(Decimal('0.9') - Decimal(n) * Decimal('0.1'))
        rows.append(CandidateEvidence(cid, str(n), 10 + n, 15, 0,
                                      {f'C-{i:02d}': True for i in range(1,10)},
                                      True, features))
    return evaluate(rows,rules)


class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.store = AllocationStore(str(Path(self.temp.name) / 'alloc.db'))
        self.store.register_order('order-A', 'tenant-A')
        self.store.register_resource('R1','fleet-1')
        self.store.register_resource('R2','fleet-2')

    def tearDown(self):
        self.temp.cleanup()

    def start(self, ids=('a',), *, order='order-A', tenant='tenant-A',
              evaluation='eval-A', resources=None, versions=None,
              intervals=None, now=100, timeout=20, deadline=300,
              max_attempts=5, expected_order_version=0):
        resources = resources or {cid: 'R1' for cid in ids}
        versions = versions or {}
        intervals = intervals or {}
        options = {cid: ResourceOption(cid,resources[cid],
                   'fleet-1' if resources[cid]=='R1' else 'fleet-2',
                   *(intervals.get(cid,(200,280))), versions.get(cid,0)) for cid in ids}
        return self.store.start(evaluation, order, tenant, expected_order_version,
                                ranked(*ids), options, now, timeout, max_attempts,
                                deadline, 'synthetic-snapshot')

    def test_start_creates_offer_and_hold_with_persistent_outbox(self):
        result=self.start()
        self.assertEqual(result.status,'OFFERED')
        self.assertEqual(self.store.inspect('orders')[0]['status'],'offered')
        self.assertEqual(self.store.inspect('orders')[0]['version'],1)
        self.assertEqual(self.store.inspect('reservations')[0]['state'],'held')
        self.assertEqual(self.store.inspect('offers')[0]['expires_at_s'],120)
        self.assertEqual([x['event_type'] for x in self.store.inspect('outbox')],
                         ['allocation.offer.created'])

    def test_accept_confirms_everything_atomically(self):
        offered=self.start()
        done=self.store.respond(offered.offer_id,'response-1',True,110)
        self.assertEqual(done.status,'CONFIRMED')
        self.assertEqual(self.store.inspect('orders')[0]['status'],'allocated')
        self.assertEqual(self.store.inspect('orders')[0]['version'],2)
        self.assertEqual(self.store.inspect('offers')[0]['state'],'accepted')
        self.assertEqual(self.store.inspect('reservations')[0]['state'],'active')
        self.assertEqual(len(self.store.inspect('allocations')),1)
        self.assertEqual(self.store.inspect('evaluations')[0]['state'],'confirmed')
        outbox=self.store.inspect('outbox')
        self.assertEqual([o['event_type'] for o in outbox],
                         ['allocation.offer.created','allocation.confirmed.v1'])
        audit_ids={a['event_id'] for a in self.store.inspect('audit')}
        self.assertEqual(audit_ids,{o['event_id'] for o in outbox})

    def test_rejection_releases_first_hold_and_dispatches_next(self):
        first=self.start(('a','b'),resources={'a':'R1','b':'R2'})
        outcome=self.store.respond(first.offer_id,'reject-1',False,110)
        self.assertEqual(outcome.status,'REJECTED')
        self.assertIsNotNone(outcome.next_offer_id)
        self.assertNotEqual(outcome.next_offer_id,first.offer_id)
        self.assertEqual([o['state'] for o in self.store.inspect('offers')],
                         ['rejected','open'])
        self.assertEqual([r['state'] for r in self.store.inspect('reservations')],
                         ['released','held'])
        final=self.store.respond(outcome.next_offer_id,'accept-2',True,115)
        self.assertEqual(final.status,'CONFIRMED')
        self.assertEqual(self.store.inspect('allocations')[0]['resource_id'],'R2')

    def test_expiry_exact_deadline_advances_and_late_accept_rejected(self):
        first=self.start(('a','b'),resources={'a':'R1','b':'R2'})
        self.assertEqual(self.store.expire(first.offer_id,119).status,'NOT_EXPIRED')
        expired=self.store.expire(first.offer_id,120)
        self.assertEqual(expired.status,'EXPIRED')
        self.assertIsNotNone(expired.next_offer_id)
        self.assertEqual(self.store.respond(first.offer_id,'late',True,121).status,
                         'LATE_ACCEPTANCE')
        self.assertEqual(len(self.store.inspect('allocations')),0)
        self.assertEqual(self.store.respond(expired.next_offer_id,'valid',True,125).status,
                         'CONFIRMED')

    def test_expired_response_never_renews_a_hold(self):
        first=self.start(('a','b'),resources={'a':'R1','b':'R2'})
        result=self.store.respond(first.offer_id,'late-accept',True,120)
        self.assertEqual(result.status,'LATE_ACCEPTANCE')
        self.assertEqual(self.store.inspect('offers')[0]['state'],'expired')
        self.assertEqual(self.store.inspect('reservations')[0]['state'],'released')
        self.assertEqual(len(self.store.inspect('offers')),2)

    def test_duplicate_response_is_idempotent(self):
        first=self.start()
        initial=self.store.respond(first.offer_id,'message',True,110)
        self.assertEqual(initial.status,'CONFIRMED')
        before=[self.store.inspect(t) for t in ('allocations','outbox','audit')]
        duplicate=self.store.respond(first.offer_id,'message',True,111)
        self.assertEqual(duplicate.status,'DUPLICATE')
        self.assertEqual(duplicate.reason,'CONFIRMED')
        self.assertEqual(before,[self.store.inspect(t) for t in ('allocations','outbox','audit')])

    def test_same_message_id_opposite_payload_is_integrity_conflict(self):
        first=self.start()
        self.store.respond(first.offer_id,'message',False,110)
        bad=self.store.respond(first.offer_id,'message',True,111)
        self.assertEqual(bad.status,'INTEGRITY_CONFLICT')
        self.assertEqual(len(self.store.inspect('allocations')),0)
        self.assertEqual(len(self.store.inspect('responses')),1)

    def test_c10_rejects_overlapping_intervals_across_tenants(self):
        self.store.register_order('order-B','tenant-B')
        first=self.start()
        second=self.start(order='order-B',tenant='tenant-B',evaluation='eval-B')
        self.assertEqual(first.status,'OFFERED')
        self.assertEqual(second.status,'EXHAUSTED')
        self.assertEqual(len(self.store.inspect('offers')),1)
        conflict=self.store.inspect('candidates')[-1]
        self.assertEqual(conflict['outcome'],'C-10:RESERVATION_CONFLICT')

    def test_adjacent_time_intervals_do_not_overlap(self):
        self.store.register_order('order-B','tenant-B')
        first=self.start(intervals={'a':(200,280)})
        second=self.start(order='order-B',tenant='tenant-B',evaluation='eval-B',
                          intervals={'a':(280,320)})
        self.assertEqual(first.status,'OFFERED')
        self.assertEqual(second.status,'OFFERED')
        self.assertEqual(self.store.respond(first.offer_id,'accept-1',True,110).status,
                         'CONFIRMED')
        self.assertEqual(self.store.respond(second.offer_id,'accept-2',True,111).status,
                         'CONFIRMED')
        self.assertEqual(len(self.store.inspect('allocations')),2)

    def test_conflicted_first_candidate_is_skipped_for_second(self):
        self.store.register_order('order-B','tenant-B')
        self.start()
        offer=self.start(ids=('a','b'),order='order-B',tenant='tenant-B',
                         evaluation='eval-B',resources={'a':'R1','b':'R2'})
        self.assertEqual(offer.status,'OFFERED')
        self.assertEqual(offer.candidate_id,'b')
        self.assertEqual(self.store.inspect('evaluations')[-1]['attempts'],2)

    def test_resource_version_change_prevents_confirm(self):
        first=self.start()
        self.assertTrue(self.store.update_resource('R1',0,'unavailable'))
        response=self.store.respond(first.offer_id,'accept',True,110)
        self.assertEqual(response.status,'CONFIRMATION_FAILED')
        self.assertEqual(response.reason,'PRECONDITION_FAILED')
        self.assertEqual(self.store.inspect('reservations')[0]['state'],'released')
        self.assertEqual(self.store.inspect('allocations'),[])
        self.assertEqual(self.store.inspect('orders')[0]['status'],'failed')

    def test_stale_resource_version_is_c10_conflict(self):
        self.store.update_resource('R1',0,'available')
        result=self.start(versions={'a':0})
        self.assertEqual(result.status,'EXHAUSTED')
        self.assertEqual(self.store.inspect('candidates')[0]['outcome'],
                         'C-10:RESERVATION_CONFLICT')

    def test_cancel_releases_hold_and_aborts_evaluation(self):
        first=self.start()
        self.assertTrue(self.store.update_order('order-A',1,'cancelled',110))
        self.assertEqual(self.store.inspect('reservations')[0]['state'],'released')
        self.assertEqual(self.store.inspect('evaluations')[0]['state'],'aborted')
        self.assertEqual(self.store.respond(first.offer_id,'late',True,111).status,
                         'LATE_ACCEPTANCE')
        self.assertEqual(self.store.inspect('allocations'),[])

    def test_wrong_tenant_does_not_create_evaluation(self):
        result=self.start(tenant='tenant-B')
        self.assertEqual(result.status,'VERSION_CONFLICT')
        self.assertEqual(self.store.inspect('evaluations'),[])

    def test_order_version_conflict_on_start(self):
        result=self.start(expected_order_version=1)
        self.assertEqual(result.status,'VERSION_CONFLICT')
        self.assertEqual(self.store.inspect('offers'),[])

    def test_max_attempts_limits_offer_count(self):
        result=self.start(('a','b'),max_attempts=1,resources={'a':'R1','b':'R2'})
        self.assertEqual(result.status,'OFFERED')
        self.assertEqual(self.store.respond(result.offer_id,'no',False,110).status,
                         'REJECTED')
        self.assertEqual(len(self.store.inspect('offers')),1)
        self.assertEqual(self.store.inspect('evaluations')[0]['state'],'exhausted')

    def test_deadline_does_not_allow_offer_timeout_beyond_sla(self):
        result=self.start(deadline=119,timeout=20)
        self.assertEqual(result.status,'EXHAUSTED')
        self.assertEqual(self.store.inspect('offers'),[])

    def test_expired_held_reservation_no_longer_blocks_resource(self):
        self.store.register_order('order-B','tenant-B')
        first=self.start()
        second=self.start(order='order-B',tenant='tenant-B',evaluation='eval-B',now=120)
        self.assertEqual(second.status,'OFFERED')
        self.assertEqual(self.store.respond(first.offer_id,'late',True,121).status,
                         'LATE_ACCEPTANCE')
        self.assertEqual(self.store.respond(second.offer_id,'ok',True,125).status,
                         'CONFIRMED')

    def test_multiple_connections_cannot_reserve_same_interval(self):
        self.store.register_order('order-B','tenant-B')
        barrier=Barrier(2)
        def attempt(order,tenant,evaluation):
            barrier.wait()
            return self.start(order=order,tenant=tenant,evaluation=evaluation).status
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(attempt,'order-A','tenant-A','eval-A'),
                     pool.submit(attempt,'order-B','tenant-B','eval-B')]
            outcomes=[f.result(timeout=10) for f in futures]
        self.assertCountEqual(outcomes,['OFFERED','EXHAUSTED'])
        self.assertEqual(len(self.store.inspect('reservations')),1)

    def test_concurrent_acceptances_confirm_at_most_once(self):
        first=self.start()
        barrier=Barrier(2)
        def respond(response_id):
            barrier.wait()
            return self.store.respond(first.offer_id,response_id,True,110).status
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(respond,'a'),pool.submit(respond,'b')]
            outcomes=[f.result(timeout=10) for f in futures]
        self.assertCountEqual(outcomes,['CONFIRMED','LATE_ACCEPTANCE'])
        self.assertEqual(len(self.store.inspect('allocations')),1)
        self.assertEqual(sum(1 for x in self.store.inspect('outbox')
                             if x['event_type']=='allocation.confirmed.v1'),1)

    def test_rollback_keeps_order_offer_reservation_and_outbox_consistent(self):
        offer=self.start()
        conn=sqlite3.connect(self.store.database_path)
        conn.execute("CREATE TRIGGER break_confirm BEFORE INSERT ON allocations BEGIN "
                     "SELECT RAISE(ABORT,'forced failure'); END;")
        conn.commit(); conn.close()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.respond(offer.offer_id,'reply',True,110)
        self.assertEqual(self.store.inspect('orders')[0]['status'],'offered')
        self.assertEqual(self.store.inspect('offers')[0]['state'],'open')
        self.assertEqual(self.store.inspect('reservations')[0]['state'],'held')
        self.assertEqual(self.store.inspect('responses'),[])
        self.assertEqual(len(self.store.inspect('outbox')),1)
        self.assertEqual(self.store.inspect('allocations'),[])

    def test_due_timeouts_recovered_after_process_restart(self):
        first=self.start(('a','b'),resources={'a':'R1','b':'R2'})
        restarted=AllocationStore(self.store.database_path)
        transitions=restarted.expire_due(120)
        self.assertEqual(len(transitions),1)
        self.assertEqual(transitions[0].status,'EXPIRED')
        self.assertIsNotNone(transitions[0].next_offer_id)
        self.assertEqual(restarted.expire_due(120),())
        self.assertEqual(restarted.respond(first.offer_id,'late-after-restart',True,121).status,
                         'LATE_ACCEPTANCE')

    def test_failed_confirm_retries_next_candidate_if_valid(self):
        first=self.start(('a','b'),resources={'a':'R1','b':'R2'})
        self.store.update_resource('R1',0,'unavailable')
        result=self.store.respond(first.offer_id,'accepted',True,110)
        self.assertEqual(result.status,'CONFIRMATION_FAILED')
        self.assertIsNotNone(result.next_offer_id)
        self.assertEqual(self.store.respond(result.next_offer_id,'next',True,115).status,
                         'CONFIRMED')
        self.assertEqual(self.store.inspect('allocations')[0]['resource_id'],'R2')

    def test_invalid_interval_rejected_without_partial_writes(self):
        with self.assertRaises(InputDataError):
            self.start(intervals={'a':(250,200)})
        self.assertEqual(self.store.inspect('evaluations'),[])
        self.assertEqual(self.store.inspect('offers'),[])

    def test_missing_candidate_options_rejected(self):
        with self.assertRaises(InputDataError):
            self.store.start('eval','order-A','tenant-A',0,ranked('a','b'),
                             {'a': ResourceOption('a','R1','fleet-1',200,280,0)},
                             100,20,5,300,'snapshot')
        self.assertEqual(self.store.inspect('evaluations'),[])


if __name__=='__main__':
    unittest.main()
