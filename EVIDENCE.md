# Verification evidence and acceptance decision

## Quality gate

| Command | Exit | Concise result |
| --- | ---: | --- |
| `uv run ruff check .` | 0 | All checks passed! |
| `uv run ruff format --check .` | 0 | 39 files already formatted |
| `uv run mypy src tests checks` | 0 | Success: no issues found in 33 source files (strict) |
| `uv run pytest` | 0 | 113 passed |

Focused markers: `sources` 49 passed, `cache` 6 passed, `orchestration` 20 passed,
`transport` 33 passed. Baseline of the untouched starter (recorded before any code
change): readiness passed, 5 passed and 10 failed with `NotImplementedError`.

Environment note: the supplied `.venv` was created on another machine and its
interpreter link was broken, and `uv` was not installed. I installed `uv` with
Homebrew and rebuilt `.venv` with `uv sync --locked --extra dev`. No dependency was
added and `uv.lock` is unchanged.

## Concurrency evidence

Command or test: deterministic start gates plus a live timing run against the
fixture servers.

- `tests/test_contract.py::test_three_sources_start_concurrently`,
  `::test_deps_dev_requests_start_concurrently`, and
  `tests/test_scanner_unit.py::test_package_limit_is_shared_by_overlapping_scans`.
- Live, fixture upstreams where every `slow-*` endpoint sleeps 2 s:

```text
one slow package   (4 upstream requests x 2s): HTTP 200 total=2.009404s
three slow packages (12 upstream requests x 2s): HTTP 200 total=2.026352s
```

Observed timing/start-order evidence: the start gate does not release any source
until all expected operations (3 sources; 2 deps.dev endpoints) have started, and
the tests only pass if they all start before any finishes. The package-limit test
shows exactly 2 metadata calls while a limit of 2 is saturated by two overlapping
scans, then 4 in total after release.

Why this proves overlap rather than only fast execution: the live run would take
about 8 s (one package) and about 24 s (three packages) if the requests were
sequential; 2.0 s for both shows the four requests of a package, and the packages
themselves, ran at the same time. The gates prove ordering independent of speed.

## Cache evidence

Run the same API request twice, then inspect `GET http://127.0.0.1:8090/_admin/calls`.
Request: `fastapi==0.115.0` and `jinja2==2.4.1`.

First response cache state: status `complete`, both dependencies `miss`.

Second response cache state: status `complete`, both dependencies `hit`.

Upstream counters before/after the second request:

```text
after first scan : {"pypi":2,"osv":2,"deps":2,"deps_graph":2}
after second scan: {"pypi":2,"osv":2,"deps":2,"deps_graph":2}
```

Single-flight, expiry and eviction are covered by
`test_complete_result_is_cached_and_identical_misses_coalesce` (1 miss + 4
coalesced, one call per source), `test_expired_and_evicted_entries_reload`, and
`tests/test_cache_unit.py`.

## Partial-failure evidence

Scan `unavailable-osv-demo==1.0.0` against the fixtures.

Successful fields retained: HTTP 200, status `partial`, `latest_version` `2.0.0`,
`requires_python` `>=3.10`, `licenses` `["MIT"]`, `direct_dependency_count` 1,
`published_at` `2024-09-17T19:18:10Z`, `complete: false`, `cache_status: miss`.

Attributed failure:

```text
{'dependency': 'unavailable-osv-demo==1.0.0', 'service': 'osv', 'kind': 'unavailable',
 'retryable': True, 'detail': 'service returned HTTP 503', 'status_code': 503}
upstream counters: {"pypi":1,"osv":2,"deps":1,"deps_graph":1}   (osv: 2 attempts)
```

The partial result is not cached: in
`test_osv_outage_is_partial_attributed_and_not_cached` the second scan reports
`cache_status: miss` and queries the missing OSV source again (PyPI and deps.dev
are queried again too, because only complete assessments are cached).
Total failure (`missing-demo`) returned HTTP 503 with `failed`; invalid input
returned HTTP 422 with no upstream calls.

Why `vulnerabilities: null` is different from `vulnerabilities: []`: `[]` means OSV
answered successfully and found no advisory; `null` means OSV produced no
trustworthy data, so absence of advisories must not be read as safety. The summary
count `vulnerable_dependencies` counts only observed advisories.

## Agent-tool boundary evidence

Attempt `../requirements.lock` through the tool adapter.

Observed result:

```text
$ uv run dependency-agent-tool --workspace . --manifest ../requirements.lock
{"status": "invalid_manifest_path",
 "message": "hidden and parent path components are not allowed"}   (exit 2)
```

Boundary being enforced: the manifest must be a workspace-relative path named
`requirements.lock` with no hidden or parent components; the resolved real path
must stay below the workspace root. `test_agent_tool_rejects_unsafe_paths_before_scanning`
also rejects absolute paths, `sub/../`, hidden directories, other filenames, a
symlinked file and a symlinked directory that escape, a missing file, and an empty
path, always before the scanner is called. A valid manifest returns the same report
shape as the API, and the workspace is not modified.

## Specification trace

| Acceptance criterion | Implementing commit(s) | Test or runtime evidence |
| --- | --- | --- |
| AC-01 | supplied parser and API models (unchanged); `bff7f1c` tests | `test_invalid_http_input_is_422_without_upstream_work` (10 cases, zero upstream calls); `test_agent_tool_rejects_unsupported_manifest_syntax`; `tests/test_supplied.py` |
| AC-02 | `af16380`, `84fa304`, `c99df80` | `test_source_adapters_translate_valid_responses`; `tests/test_pypi_source.py`, `test_osv_source.py`, `test_deps_dev_source.py` (malformed payloads give `invalid_response`); fixture `broken-*` runs |
| AC-03 | `c99df80`, `e4fee29` | `test_three_sources_start_concurrently`, `test_deps_dev_requests_start_concurrently`; live 2.0 s timing |
| AC-04 | `e4fee29` | `test_package_limit_and_order_are_preserved`, `test_package_limit_is_shared_by_overlapping_scans`, `test_order_follows_request_not_completion` |
| AC-05 | `ac88d01`, `e4fee29`, `699c267` | `tests/test_cache_unit.py`, `test_complete_result_is_cached_and_identical_misses_coalesce`, `test_expired_and_evicted_entries_reload`, live hit/miss counters |
| AC-06 | `e4fee29` | `test_partial_result_is_attributed_and_not_cached`, `test_osv_outage_is_partial_attributed_and_not_cached`, live partial run |
| AC-07 | `e4fee29` | `test_all_sources_failing_yields_no_assessment_and_failed_report`, `test_all_sources_failing_returns_503_with_every_attribution`, live HTTP 503 |
| AC-08 | `e4fee29`, `699c267` | `test_scan_deadline_returns_504`, `test_cancelled_scan_cancels_all_outstanding_sources`, `tests/test_singleflight_unit.py`; live `SCAN_TIMEOUT_SECONDS=1`: HTTP 504 `scan_timeout` in 1.01 s |
| AC-09 | supplied tool (unchanged); `bff7f1c` tests | `test_agent_tool_rejects_parent_escape`, `test_agent_tool_rejects_unsafe_paths_before_scanning`, `test_agent_tool_returns_the_api_report_shape`; CLI run above |
| AC-10 | all | quality gate table above; transport, parsing, orchestration, cache and presentation stay in separate modules |

Interpretations behind these results are in `DECISIONS.md` (decisions 1 to 5).

## Human acceptance decision

- Decision: accept with stated limitation
- Evidence supporting the decision: the full quality gate passes (113 tests,
  strict mypy, ruff); each acceptance criterion maps to a commit and a test or
  runtime observation above; live runs against the deterministic fixtures confirm
  overlap (2.0 s for 12 sleeping requests), cache reuse (no new upstream calls),
  an attributed partial failure that is not cached, 503, 504, 422, and the agent
  boundary rejection.
- Unresolved production risk: with defaults, 8 package loads can issue up to 32
  concurrent requests against a 24-connection pool; under slow upstreams, requests
  can then time out waiting for a connection and be reported as a retryable
  `timeout` for a source that was never contacted (Decision 5). Also not covered:
  OSV result pagination, a process-local cache (not shared across workers), and no
  run against the real PyPI, OSV or deps.dev services.
- Why passing tests alone are or are not sufficient here: they are not sufficient.
  The tests use fakes and an in-process transport, so they cannot show pool
  pressure, real upstream shapes, or wall-clock overlap. The live fixture run
  (timing and call counters) and the stated risk cover what the test suite cannot.
