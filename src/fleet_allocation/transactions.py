"""Transactional SQLite research harness for C-10, offers and confirmation.

All state transitions use one BEGIN IMMEDIATE transaction, and outbox/audit
writes commit with domain changes. This is an executable reference harness,
not the production PostgreSQL integration nor a distributed partner commit.
Caller timestamps must come from a trusted server clock in production.
"""

from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
import sqlite3
from typing import Iterator, Mapping
from uuid import uuid4

from .reference import EvaluationResult, InputDataError


@dataclass(frozen=True)
class ResourceOption:
    candidate_id: str
    resource_id: str
    fleet_id: str
    interval_start_s: int
    interval_end_s: int
    expected_resource_version: int


@dataclass(frozen=True)
class Transition:
    status: str
    offer_id: str | None = None
    candidate_id: str | None = None
    next_offer_id: str | None = None
    reason: str | None = None


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version >= 0),
    status TEXT NOT NULL CHECK(status IN ('validated','offered','allocated','cancelled','failed'))
);
CREATE TABLE IF NOT EXISTS resources (
    resource_id TEXT PRIMARY KEY, fleet_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version >= 0),
    status TEXT NOT NULL CHECK(status IN ('available','unavailable','maintenance'))
);
CREATE TABLE IF NOT EXISTS evaluations (
    evaluation_id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(order_id),
    tenant_id TEXT NOT NULL, order_version INTEGER NOT NULL,
    ruleset_version TEXT NOT NULL, snapshot_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('active','confirmed','exhausted','aborted')),
    next_rank INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL, response_timeout_s INTEGER NOT NULL,
    latest_offer_deadline_s INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_evaluation ON evaluations(order_id)
    WHERE state='active';
CREATE TABLE IF NOT EXISTS candidates (
    evaluation_id TEXT NOT NULL REFERENCES evaluations(evaluation_id),
    rank INTEGER NOT NULL, candidate_id TEXT NOT NULL,
    resource_id TEXT NOT NULL, fleet_id TEXT NOT NULL,
    interval_start_s INTEGER NOT NULL, interval_end_s INTEGER NOT NULL,
    resource_version INTEGER NOT NULL, outcome TEXT,
    PRIMARY KEY(evaluation_id, rank), UNIQUE(evaluation_id, candidate_id)
);
CREATE TABLE IF NOT EXISTS offers (
    offer_id TEXT PRIMARY KEY, evaluation_id TEXT NOT NULL REFERENCES evaluations(evaluation_id),
    rank INTEGER NOT NULL, reservation_id TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL CHECK(state IN ('open','accepted','rejected','expired','closed')),
    expires_at_s INTEGER NOT NULL, response_at_s INTEGER,
    FOREIGN KEY(evaluation_id, rank) REFERENCES candidates(evaluation_id, rank)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_open_offer_per_eval ON offers(evaluation_id)
    WHERE state='open';
CREATE TABLE IF NOT EXISTS reservations (
    reservation_id TEXT PRIMARY KEY, offer_id TEXT NOT NULL UNIQUE REFERENCES offers(offer_id),
    order_id TEXT NOT NULL REFERENCES orders(order_id),
    resource_id TEXT NOT NULL REFERENCES resources(resource_id),
    start_s INTEGER NOT NULL, end_s INTEGER NOT NULL, expires_at_s INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('held','active','released')),
    CHECK(start_s < end_s)
);
CREATE INDEX IF NOT EXISTS ix_reservation_conflicts ON reservations(resource_id,start_s,end_s);
CREATE TABLE IF NOT EXISTS allocations (
    allocation_id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(order_id),
    resource_id TEXT NOT NULL REFERENCES resources(resource_id),
    evaluation_id TEXT NOT NULL REFERENCES evaluations(evaluation_id),
    offer_id TEXT NOT NULL UNIQUE REFERENCES offers(offer_id),
    state TEXT NOT NULL CHECK(state IN ('active','released')),
    confirmed_at_s INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_allocation_per_order ON allocations(order_id)
    WHERE state='active';
CREATE TABLE IF NOT EXISTS responses (
    offer_id TEXT NOT NULL REFERENCES offers(offer_id), response_id TEXT NOT NULL,
    accepted INTEGER NOT NULL CHECK(accepted IN (0,1)), result TEXT NOT NULL,
    PRIMARY KEY(offer_id,response_id)
);
CREATE TABLE IF NOT EXISTS audit (
    event_id TEXT PRIMARY KEY, order_id TEXT NOT NULL,
    event_type TEXT NOT NULL, payload TEXT NOT NULL, occurred_at_s INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
    event_id TEXT PRIMARY KEY REFERENCES audit(event_id),
    event_type TEXT NOT NULL, payload TEXT NOT NULL, occurred_at_s INTEGER NOT NULL,
    published_at_s INTEGER
);
"""


def _text(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InputDataError(f"{name} must be a nonempty string")
    return value


def _integer(value: int, name: str, *, positive: bool = False) -> int:
    if type(value) is not int or value < (1 if positive else 0):
        raise InputDataError(f"{name} must be {'positive' if positive else 'nonnegative'} integer")
    return value


class AllocationStore:
    """File-backed, transactional allocation harness; no external network I/O."""

    def __init__(self, database_path: str):
        self.database_path = _text(database_path, 'database_path')
        if database_path == ':memory:':
            raise InputDataError('use a file-backed database for connection-level concurrency')
        with closing(self._connect()) as conn:
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('PRAGMA busy_timeout=10000')
        return conn

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _event(conn: sqlite3.Connection, order_id: str, kind: str,
               payload: Mapping[str, object], now_s: int, *, publish: bool = True) -> None:
        event_id = str(uuid4())
        body = json.dumps(dict(payload), sort_keys=True, separators=(',', ':'))
        conn.execute('INSERT INTO audit VALUES (?,?,?,?,?)', (event_id, order_id, kind, body, now_s))
        if publish:
            conn.execute('INSERT INTO outbox(event_id,event_type,payload,occurred_at_s) VALUES (?,?,?,?)',
                         (event_id, kind, body, now_s))

    def _lock_start_order(self, conn, order_id: str, tenant_id: str) -> None:
        """Backend hook for order-level transactional serialization."""

    def _lock_offer_order(self, conn, offer_id: str) -> None:
        """Backend hook to synchronize all transitions of an offer's order."""

    def _lock_candidate_resources(self, conn, resource_ids) -> None:
        """Backend hook to acquire resource locks before dispatch in stable order."""

    def _prepare_resource(self, conn, resource_id: str, now_s: int) -> None:
        """Backend hook for resource locking and expired-hold cleanup."""

    def _lock_confirmation_resource(self, conn, resource_id: str) -> None:
        """Backend hook for authoritative resource revalidation."""

    def register_order(self, order_id: str, tenant_id: str, version: int = 0) -> None:
        _text(order_id, 'order_id'); _text(tenant_id, 'tenant_id'); _integer(version, 'version')
        with self._tx() as conn:
            conn.execute("INSERT INTO orders VALUES (?,?,?,'validated')", (order_id, tenant_id, version))

    def register_resource(self, resource_id: str, fleet_id: str, version: int = 0) -> None:
        _text(resource_id, 'resource_id'); _text(fleet_id, 'fleet_id'); _integer(version, 'version')
        with self._tx() as conn:
            conn.execute("INSERT INTO resources VALUES (?,?,?,'available')", (resource_id, fleet_id, version))

    def update_resource(self, resource_id: str, expected_version: int, status: str) -> bool:
        if status not in ('available', 'unavailable', 'maintenance'):
            raise InputDataError('unclassified resource status')
        with self._tx() as conn:
            changed = conn.execute('UPDATE resources SET status=?,version=version+1 '
                                   'WHERE resource_id=? AND version=?',
                                   (status, resource_id, expected_version)).rowcount
            return changed == 1

    def update_order(self, order_id: str, expected_version: int,
                     status: str, now_s: int) -> bool:
        """Represent an authoritative cancellation/version change under the same lock."""
        if status != 'cancelled':
            raise InputDataError('only cancellation transition is exposed by this harness')
        _integer(now_s, 'now_s')
        with self._tx() as conn:
            changed = conn.execute("UPDATE orders SET status='cancelled',version=version+1 "
                                   "WHERE order_id=? AND version=? AND status IN ('validated','offered')",
                                   (order_id, expected_version)).rowcount
            if changed:
                conn.execute("UPDATE reservations SET state='released' WHERE order_id=? AND state='held'", (order_id,))
                conn.execute("UPDATE offers SET state='closed' WHERE offer_id IN "
                             "(SELECT offer_id FROM reservations WHERE order_id=?) AND state='open'", (order_id,))
                conn.execute("UPDATE evaluations SET state='aborted' WHERE order_id=? AND state='active'", (order_id,))
                self._event(conn, order_id, 'order.cancelled', {'order_id': order_id}, now_s)
            return bool(changed)

    def start(self, evaluation_id: str, order_id: str, tenant_id: str,
              expected_order_version: int, ranked: EvaluationResult,
              options: Mapping[str, ResourceOption], now_s: int,
              response_timeout_s: int, max_attempts: int,
              latest_offer_deadline_s: int, snapshot_id: str) -> Transition:
        """Persist ranking and launch one offer; no wait for partner in transaction."""
        for name,value in [('evaluation_id',evaluation_id),('order_id',order_id),
                           ('tenant_id',tenant_id),('snapshot_id',snapshot_id)]:
            _text(value, name)
        for name,value in [('expected_order_version',expected_order_version),('now_s',now_s),
                           ('latest_offer_deadline_s',latest_offer_deadline_s)]:
            _integer(value, name)
        _integer(response_timeout_s, 'response_timeout_s', positive=True)
        _integer(max_attempts, 'max_attempts', positive=True)
        _text(ranked.ruleset_version, 'ruleset_version')
        if len(set(c.candidate_id for c in ranked.ranked)) != len(ranked.ranked):
            raise InputDataError('ranked candidate IDs must be unique')
        if set(options) != {c.candidate_id for c in ranked.ranked}:
            raise InputDataError('one resource option required per ranked candidate')
        for cid, opt in options.items():
            if not isinstance(opt, ResourceOption) or opt.candidate_id != cid:
                raise InputDataError('candidate to option mismatch')
            _text(opt.resource_id, 'resource_id'); _text(opt.fleet_id, 'fleet_id')
            _integer(opt.interval_start_s, 'interval_start_s')
            _integer(opt.interval_end_s, 'interval_end_s')
            _integer(opt.expected_resource_version, 'expected_resource_version')
            if opt.interval_start_s >= opt.interval_end_s:
                raise InputDataError('resource service interval must be nonempty')
        with self._tx() as conn:
            self._lock_start_order(conn, order_id, tenant_id)
            order = conn.execute('SELECT * FROM orders WHERE order_id=? AND tenant_id=?',
                                 (order_id, tenant_id)).fetchone()
            if order is None or order['version'] != expected_order_version or order['status'] != 'validated':
                return Transition('VERSION_CONFLICT', reason='ORDER_NOT_VALIDATED_OR_STALE')
            self._lock_candidate_resources(conn, (opt.resource_id for opt in options.values()))
            conn.execute('INSERT INTO evaluations(evaluation_id,order_id,tenant_id,order_version,'
                         'ruleset_version,snapshot_id,state,max_attempts,response_timeout_s,latest_offer_deadline_s) '
                         "VALUES (?,?,?,?,?,?,'active',?,?,?)",
                         (evaluation_id, order_id, tenant_id, expected_order_version,
                          ranked.ruleset_version, snapshot_id, max_attempts, response_timeout_s,
                          latest_offer_deadline_s))
            for rank, candidate in enumerate(ranked.ranked):
                opt = options[candidate.candidate_id]
                conn.execute('INSERT INTO candidates(evaluation_id,rank,candidate_id,resource_id,'
                             'fleet_id,interval_start_s,interval_end_s,resource_version) '
                             'VALUES (?,?,?,?,?,?,?,?)',
                             (evaluation_id, rank, opt.candidate_id, opt.resource_id, opt.fleet_id,
                              opt.interval_start_s, opt.interval_end_s, opt.expected_resource_version))
            return self._dispatch(conn, evaluation_id, now_s)

    def _dispatch(self, conn: sqlite3.Connection, evaluation_id: str, now_s: int) -> Transition:
        evaluation = conn.execute('SELECT * FROM evaluations WHERE evaluation_id=?',
                                  (evaluation_id,)).fetchone()
        if evaluation is None or evaluation['state'] != 'active':
            return Transition('NOT_ACTIVE')
        existing = conn.execute("SELECT offer_id FROM offers WHERE evaluation_id=? AND state='open'",
                                (evaluation_id,)).fetchone()
        if existing:
            return Transition('OFFER_PENDING', offer_id=existing['offer_id'])
        order = conn.execute('SELECT * FROM orders WHERE order_id=?',
                             (evaluation['order_id'],)).fetchone()
        if (order['version'] != evaluation['order_version']
            or order['status'] not in ('validated','offered')):
            conn.execute("UPDATE evaluations SET state='aborted' WHERE evaluation_id=?", (evaluation_id,))
            self._event(conn, evaluation['order_id'], 'evaluation.aborted',
                        {'evaluation_id': evaluation_id, 'reason': 'VERSION_CONFLICT'}, now_s)
            return Transition('VERSION_CONFLICT')
        while evaluation['attempts'] < evaluation['max_attempts']:
            candidate = conn.execute('SELECT * FROM candidates WHERE evaluation_id=? AND rank=?',
                                     (evaluation_id, evaluation['next_rank'])).fetchone()
            if candidate is None:
                break
            conn.execute('UPDATE evaluations SET next_rank=next_rank+1,attempts=attempts+1 '
                         'WHERE evaluation_id=?', (evaluation_id,))
            self._prepare_resource(conn, candidate['resource_id'], now_s)
            resource = conn.execute('SELECT * FROM resources WHERE resource_id=?',
                                    (candidate['resource_id'],)).fetchone()
            conflict = (resource is None or resource['status'] != 'available'
                        or resource['version'] != candidate['resource_version']
                        or resource['fleet_id'] != candidate['fleet_id'])
            if not conflict:
                held = conn.execute('SELECT 1 FROM reservations WHERE resource_id=? '
                                    'AND start_s<? AND end_s>? '
                                    "AND (state='active' OR (state='held' AND expires_at_s>?)) LIMIT 1",
                                    (candidate['resource_id'], candidate['interval_end_s'],
                                     candidate['interval_start_s'], now_s)).fetchone()
                conflict = held is not None
            if conflict:
                conn.execute("UPDATE candidates SET outcome='C-10:RESERVATION_CONFLICT' "
                             'WHERE evaluation_id=? AND rank=?', (evaluation_id,candidate['rank']))
                self._event(conn, evaluation['order_id'], 'candidate.conflict',
                            {'candidate_id':candidate['candidate_id'], 'check':'C-10'}, now_s, publish=False)
                evaluation = conn.execute('SELECT * FROM evaluations WHERE evaluation_id=?',
                                          (evaluation_id,)).fetchone()
                continue
            expires = now_s + evaluation['response_timeout_s']
            if expires > evaluation['latest_offer_deadline_s']:
                conn.execute("UPDATE candidates SET outcome='SLA_RESPONSE_DEADLINE' "
                             'WHERE evaluation_id=? AND rank=?', (evaluation_id,candidate['rank']))
                evaluation = conn.execute('SELECT * FROM evaluations WHERE evaluation_id=?',
                                          (evaluation_id,)).fetchone()
                continue
            if order['status'] == 'validated':
                updated = conn.execute("UPDATE orders SET status='offered',version=version+1 "
                                       "WHERE order_id=? AND version=? AND status='validated'",
                                       (order['order_id'], order['version'])).rowcount
                if updated != 1:
                    raise RuntimeError('order version lost within locked transaction')
                conn.execute('UPDATE evaluations SET order_version=order_version+1 '
                             'WHERE evaluation_id=?', (evaluation_id,))
                order = conn.execute('SELECT * FROM orders WHERE order_id=?',
                                     (evaluation['order_id'],)).fetchone()
            offer_id, reservation_id = str(uuid4()), str(uuid4())
            conn.execute("INSERT INTO offers VALUES (?,?,?,?,'open',?,NULL)",
                         (offer_id,evaluation_id,candidate['rank'],reservation_id,expires))
            conn.execute("INSERT INTO reservations VALUES (?,?,?,?,?,?,?, 'held')",
                         (reservation_id,offer_id,evaluation['order_id'],candidate['resource_id'],
                          candidate['interval_start_s'],candidate['interval_end_s'],expires))
            self._event(conn, evaluation['order_id'], 'allocation.offer.created',
                        {'offer_id':offer_id,'candidate_id':candidate['candidate_id'],
                         'evaluation_id':evaluation_id,'expires_at_s':expires},now_s)
            return Transition('OFFERED', offer_id, candidate['candidate_id'])
        conn.execute("UPDATE evaluations SET state='exhausted' WHERE evaluation_id=?", (evaluation_id,))
        conn.execute("UPDATE orders SET status='failed',version=version+1 WHERE order_id=? "
                     "AND status IN ('validated','offered')", (evaluation['order_id'],))
        self._event(conn,evaluation['order_id'],'evaluation.exhausted',
                    {'evaluation_id':evaluation_id},now_s)
        return Transition('EXHAUSTED')

    def _close(self, conn: sqlite3.Connection, offer: sqlite3.Row,
               state: str, now_s: int) -> Transition:
        conn.execute('UPDATE offers SET state=?,response_at_s=? WHERE offer_id=? AND state=?',
                     (state,now_s,offer['offer_id'],'open'))
        conn.execute("UPDATE reservations SET state='released' WHERE reservation_id=? AND state='held'",
                     (offer['reservation_id'],))
        evaluation = conn.execute('SELECT order_id FROM evaluations WHERE evaluation_id=?',
                                  (offer['evaluation_id'],)).fetchone()
        self._event(conn,evaluation['order_id'],f'allocation.offer.{state}',
                    {'offer_id':offer['offer_id']},now_s)
        next_result = self._dispatch(conn,offer['evaluation_id'],now_s)
        return Transition(state.upper(),offer_id=offer['offer_id'],
                          next_offer_id=next_result.offer_id if next_result.status == 'OFFERED' else None)

    def respond(self, offer_id: str, response_id: str,
                accepted: bool, now_s: int) -> Transition:
        _text(offer_id,'offer_id');_text(response_id,'response_id');_integer(now_s,'now_s')
        if type(accepted) is not bool:
            raise InputDataError('accepted must be Boolean')
        with self._tx() as conn:
            self._lock_offer_order(conn, offer_id)
            prior=conn.execute('SELECT * FROM responses WHERE offer_id=? AND response_id=?',
                               (offer_id,response_id)).fetchone()
            if prior:
                if prior['accepted'] != int(accepted):
                    return Transition('INTEGRITY_CONFLICT',offer_id=offer_id)
                return Transition('DUPLICATE',offer_id=offer_id,reason=prior['result'])
            offer=conn.execute('SELECT * FROM offers WHERE offer_id=?',(offer_id,)).fetchone()
            if offer is None:
                return Transition('UNKNOWN_OFFER')
            evaluation=conn.execute('SELECT * FROM evaluations WHERE evaluation_id=?',
                                    (offer['evaluation_id'],)).fetchone()
            if offer['state'] != 'open':
                status = 'LATE_ACCEPTANCE' if accepted else 'LATE_RESPONSE'
                result = Transition(status,offer_id=offer_id)
            elif now_s >= offer['expires_at_s']:
                self._close(conn,offer,'expired',now_s)
                status = 'LATE_ACCEPTANCE' if accepted else 'LATE_RESPONSE'
                result = Transition(status,offer_id=offer_id)
            elif not accepted:
                result = self._close(conn,offer,'rejected',now_s)
            else:
                result = self._confirm(conn,offer,evaluation,now_s)
            conn.execute('INSERT INTO responses VALUES (?,?,?,?)',
                         (offer_id,response_id,int(accepted),result.status))
            if result.status.startswith('LATE_'):
                self._event(conn,evaluation['order_id'],'allocation.offer.late_response',
                            {'offer_id':offer_id,'response_id':response_id,
                             'accepted':accepted},now_s,publish=False)
            return result

    def _confirm(self, conn: sqlite3.Connection, offer: sqlite3.Row,
                 evaluation: sqlite3.Row, now_s: int) -> Transition:
        reservation=conn.execute('SELECT * FROM reservations WHERE reservation_id=?',
                                 (offer['reservation_id'],)).fetchone()
        candidate=conn.execute('SELECT * FROM candidates WHERE evaluation_id=? AND rank=?',
                               (offer['evaluation_id'],offer['rank'])).fetchone()
        order=conn.execute('SELECT * FROM orders WHERE order_id=?',(evaluation['order_id'],)).fetchone()
        self._lock_confirmation_resource(conn, candidate['resource_id'])
        resource=conn.execute('SELECT * FROM resources WHERE resource_id=?',
                              (candidate['resource_id'],)).fetchone()
        valid=(evaluation['state']=='active' and order['status']=='offered'
               and order['version']==evaluation['order_version']
               and reservation is not None and reservation['state']=='held'
               and reservation['expires_at_s']>now_s and reservation['offer_id']==offer['offer_id']
               and resource is not None and resource['status']=='available'
               and resource['version']==candidate['resource_version']
               and resource['fleet_id']==candidate['fleet_id']
               and conn.execute("SELECT 1 FROM allocations WHERE order_id=? AND state='active'",
                                (evaluation['order_id'],)).fetchone() is None)
        if not valid:
            closure = self._close(conn,offer,'closed',now_s)
            self._event(conn,evaluation['order_id'],'allocation.confirmation_failed',
                        {'offer_id':offer['offer_id'],'reason':'PRECONDITION_FAILED'},now_s,publish=False)
            return Transition('CONFIRMATION_FAILED',offer_id=offer['offer_id'],
                              next_offer_id=closure.next_offer_id,reason='PRECONDITION_FAILED')
        updated=conn.execute("UPDATE orders SET status='allocated',version=version+1 "
                             "WHERE order_id=? AND status='offered' AND version=?",
                             (order['order_id'],evaluation['order_version'])).rowcount
        if updated != 1:
            raise RuntimeError('order version failed within locked transaction')
        conn.execute("UPDATE offers SET state='accepted',response_at_s=? WHERE offer_id=? AND state='open'",
                     (now_s,offer['offer_id']))
        conn.execute("UPDATE reservations SET state='active' WHERE reservation_id=? AND state='held'",
                     (reservation['reservation_id'],))
        allocation_id = str(uuid4())
        conn.execute("INSERT INTO allocations VALUES (?,?,?,?,?,'active',?)",
                     (allocation_id,order['order_id'],candidate['resource_id'],
                      evaluation['evaluation_id'],offer['offer_id'],now_s))
        conn.execute("UPDATE evaluations SET state='confirmed' WHERE evaluation_id=?",
                     (evaluation['evaluation_id'],))
        self._event(conn,order['order_id'],'allocation.confirmed.v1',
                    {'allocation_id':allocation_id,'offer_id':offer['offer_id'],
                     'resource_id':candidate['resource_id'],
                     'evaluation_id':evaluation['evaluation_id']},now_s)
        return Transition('CONFIRMED',offer['offer_id'],candidate['candidate_id'])

    def expire(self, offer_id: str, now_s: int) -> Transition:
        _text(offer_id,'offer_id');_integer(now_s,'now_s')
        with self._tx() as conn:
            self._lock_offer_order(conn, offer_id)
            offer=conn.execute('SELECT * FROM offers WHERE offer_id=?',(offer_id,)).fetchone()
            if offer is None:
                return Transition('UNKNOWN_OFFER')
            if offer['state'] != 'open':
                return Transition('ALREADY_CLOSED',offer_id=offer_id)
            if now_s < offer['expires_at_s']:
                return Transition('NOT_EXPIRED',offer_id=offer_id)
            return self._close(conn,offer,'expired',now_s)

    def expire_due(self, now_s: int) -> tuple[Transition, ...]:
        """Durably process due timeouts, including after process restart."""
        _integer(now_s,'now_s')
        with self._tx() as conn:
            due = conn.execute("SELECT * FROM offers WHERE state='open' AND expires_at_s<=? "
                               'ORDER BY expires_at_s,offer_id', (now_s,)).fetchall()
            return tuple(self._close(conn,offer,'expired',now_s) for offer in due)

    def inspect(self, table: str) -> list[dict[str, object]]:
        """Read-only test harness introspection; table name is strictly allowlisted."""
        if table not in {'orders','resources','evaluations','candidates','offers',
                         'reservations','allocations','responses','audit','outbox'}:
            raise InputDataError('unknown table')
        with closing(self._connect()) as conn:
            return [dict(row) for row in conn.execute(f'SELECT * FROM {table} ORDER BY rowid')]
