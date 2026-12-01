# Tickets

Derived from `SPEC.md`, `AGENTS.md`, the public interfaces under `src/`, and
`tests/test_contract.py` before any code was edited. One person did the work, so
each ticket has the same two roles: the human owner (review and acceptance) and
the agent (implementation). Tickets were merged one reviewed commit at a time and
each focused check was run before the next ticket started.

Protected files (`SPEC.md`, `tests/test_contract.py`, `checks/readiness.py`) are
not owned by any ticket. No ticket adds a dependency.

## Merge order

```text
T0 → T1 → T2 ┐
          T3 ├→ T5 → T6 → T7
          T4 ┘
```

T2, T3, and T4 touch different files and are independent of each other. T5 needs
T1 because the contract test for caching uses the real `AsyncTTLCache`.

## Tickets

| # | Goal | Owned files | Focused check | Spec / acceptance criteria | Depends on | Commit(s) |
| --- | --- | --- | --- | --- | --- | --- |
| T0 | Record interpretations the code will depend on | `DECISIONS.md` | `uv run pytest -q` (baseline: 5 passed, 10 failing on `NotImplementedError`) | prerequisite | none | `136cd87` |
| T1 | Async TTL/LRU cache with insertion-time expiry | `src/dependency_intelligence/cache.py`, `tests/test_cache_unit.py` | `uv run pytest -m cache` | SPEC 6; AC-05 (expiry, eviction) | T0 | `ac88d01` |
| T2 | PyPI metadata adapter | `src/dependency_intelligence/sources/pypi.py`, `tests/test_pypi_source.py` | `uv run pytest -m sources` | SPEC 4.1; AC-02 | T0 | `af16380` |
| T3 | OSV adapter with transitive alias merging | `src/dependency_intelligence/sources/osv.py`, `tests/test_osv_source.py` | `uv run pytest -m sources` | SPEC 4.2; AC-02 | T0 | `84fa304` |
| T4 | deps.dev adapter with overlapping endpoint calls | `src/dependency_intelligence/sources/deps_dev.py`, `tests/test_deps_dev_source.py` | `uv run pytest -m sources` | SPEC 4.3; AC-02, AC-03 (deps.dev overlap) | T0 | `c99df80` |
| T5 | Scanner orchestration: concurrency, order, single-flight, caching, failures, cancellation | `src/dependency_intelligence/service.py`, `src/dependency_intelligence/singleflight.py` (see below), `tests/test_scanner_unit.py`, `tests/test_singleflight_unit.py` | `uv run pytest -m orchestration` | SPEC 5, 6, 7; AC-03, AC-04, AC-05, AC-06, AC-07, AC-08 | T1 (cache); T2 to T4 only for integration | `e4fee29`, `699c267` |
| T6 | End-to-end acceptance tests with real adapters against the fake upstreams | `tests/test_acceptance.py` | `uv run pytest -m transport`, then `uv run pytest` | AC-01, AC-05 to AC-09 | T1 to T5 | `bff7f1c` |
| T7 | Live evidence, quality gate, specification trace, acceptance decision | `EVIDENCE.md`, `DECISIONS.md` | `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy src tests checks`, `uv run pytest` | AC-10 | T0 to T6 | `d96140e`, `fdc1b6d` |

## Requirement coverage

| Specification area | Ticket |
| --- | --- |
| SPEC 3 inputs (HTTP and manifest validation) | supplied; verified by T6 |
| SPEC 4.1 PyPI | T2 |
| SPEC 4.2 OSV | T3 |
| SPEC 4.3 deps.dev | T4 |
| SPEC 5 concurrency and cancellation | T4 (deps.dev), T5 |
| SPEC 6 cache policy | T1, T5 |
| SPEC 7 failure behavior and HTTP status mapping | T5; API mapping supplied and verified by T6 |
| SPEC 8 stable output | supplied reporting; verified by T6 |
| AC-10 engineering quality | T7 |

## Ownership notes

- **No overlapping production files.** Each production file is owned by exactly one
  ticket. `DECISIONS.md` is edited only by the integrator (T0, T7) and by decision
  commits made immediately before the ticket that depends on them.
- **One supplied file changed.** `singleflight.py` was not in the original ticket
  split. Verification during T5 showed a cancelled caller returned before the
  shared load had finished unwinding, which conflicts with "cancels and awaits" in
  SPEC 5. It was recorded as Decision 4 (`383408e`) and fixed in its own commit
  (`699c267`) before the scanner commit. T5 therefore owns that file.
- **Decision-only commits.** Four small commits record or refine interpretations
  before the code depends on them: `f99aaaf` (deps.dev failure ordering, for T4),
  `490dafe` (package limit applies to loads, for T5), `383408e` (single-flight
  cancellation, for T5), and `fdc1b6d` (connection pool limitation, for T7).
- **Composition root untouched.** `bootstrap.py`, `api.py`, `agent_tool.py`, and
  `reporting.py` were not modified.
