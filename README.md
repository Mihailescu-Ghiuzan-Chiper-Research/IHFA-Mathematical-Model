# IHFA — Mathematical Model

Reference implementation of the mathematical model of Interoperable Heterogeneous Fleet Allocation (IHFA).

## Scope

The repository provides an independently executable decision kernel for heterogeneous-fleet allocation: eligibility predicates C-01–C-09, route feasibility, normalized scoring, deterministic candidate ordering, route insertion, and the epsilon-constraint sustainability policy. It also includes the SQLite reference implementation of the C-10 reservation and confirmation invariants.

The SQLite reference harness is not a distributed PostgreSQL/RabbitMQ deployment. The distributed experimental implementation and E1–E5 campaign belong to IHFA-Testbed.

## Implementation

The package is under `src/fleet_allocation/`.

| Module | Role |
| --- | --- |
| reference.py | Bounded candidate selection, hard and soft constraints, normalized weighted score, deterministic ranking |
| eligibility.py | Structured external eligibility predicates |
| feasibility.py | Segment capacity, time windows, EV energy feasibility |
| features.py | Freshness and normalized feature calculation |
| pipeline.py | Integration of the mathematical evaluation stages |
| route_planner.py | Deterministic feasible route insertion |
| green_policy.py | Epsilon-constraint sustainability policy |
| transactions.py | SQLite reference state machine for atomic reservations and confirmation |

## Independent verification

Requires Python 3.10 or newer; the model and reference tests use the Python standard library. Install the local package and run the five test modules:

```sh
python -m pip install -e .
python -W error -m unittest discover -s tests -v
```

The selected suite contains 92 test methods, covering the mathematical decision kernel, feasibility, eligibility, ranking, sustainability, route planning, and local transactional invariants.

## Provenance and reproducibility

The eight implementation modules were selected without functional changes from source revision `d357b416236e25b6e9ac90c20385ac928cb8bb05`, the revision used for the validated distributed E1–E5 campaign. Package initialization and packaging metadata are adapted to the independent model. The selected tests retain their executable assertions. `PROVENANCE.md` records the original source blob identities and the scope of the adaptation.

The mathematical reference suite verifies software contracts and invariants. It is distinct from the statistical analysis of the distributed experiments.
