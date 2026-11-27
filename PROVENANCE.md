# Source provenance

Source revision used by the distributed E1–E5 experimental campaign: `d357b416236e25b6e9ac90c20385ac928cb8bb05`.

This repository extracts the independently executable mathematical and SQLite reference components from that revision. It does not reproduce the distributed infrastructure or the E1–E5 execution environment. The functional source files are unchanged; the package exports and packaging metadata are restricted to the selected components. The route-planner test module has only a documentation-string adjustment, removing an administrative document revision. All test assertions remain unchanged.

| Source path | Original Git blob SHA | Transfer status |
| --- | --- | --- |
| `src/fleet_allocation/reference.py` | `ff514a324c5a30b8a6b5d92fba039b026fa44acb` | Unchanged |
| `src/fleet_allocation/eligibility.py` | `3f1802fe1dab5017026fe1a8b894f688c71ba726` | Unchanged |
| `src/fleet_allocation/feasibility.py` | `852bb0b696ac2541e7d6a911d0373e17afc07473` | Unchanged |
| `src/fleet_allocation/features.py` | `9d4d66eff980236394297a675e2cbf0722375cfb` | Unchanged |
| `src/fleet_allocation/pipeline.py` | `47fd115465624f64d2434277a5aa79a8c1a05165` | Unchanged |
| `src/fleet_allocation/green_policy.py` | `0ff1d2d75794b27a7038508aad9e90b57b66d603` | Unchanged |
| `src/fleet_allocation/route_planner.py` | `1adc620f4a9b51608c11a85b8ec7b2eaf6059cfb` | Unchanged |
| `src/fleet_allocation/transactions.py` | `81df542a547b7815f2d4d4f24b280247aad65892` | Unchanged |
| `tests/test_reference.py` | `07cf6755d79afb96c69708b4defc4c4feb9755b0` | Unchanged |
| `tests/test_math_pipeline.py` | `97b00fb506042c263113993427fa6ef594470721` | Unchanged |
| `tests/test_green_policy.py` | `9cf4a5aab977730c96019b36cff1101f4f17dcb7` | Unchanged |
| `tests/test_route_planner.py` | `19ac2a93715f9d73a632297892ddbf65e8e05a7a` | Docstring only |
| `tests/test_transactions.py` | `84868df4fb62b9e51e67c2f607752005bafb75f6` | Unchanged |
| `src/fleet_allocation/__init__.py` | `4c0e2194e7299e5a29b8e2d0c6e10acae1c30d00` | Package exports restricted |
| `pyproject.toml` | `71417ee2eaa6b608b90543e66eca7e8c190f4a95` | Standalone package metadata |

The Git blob identifiers permit comparison against the validated source tree. The distributed campaign evidence remains associated with its original source revision. The new repository has its own Git history.
