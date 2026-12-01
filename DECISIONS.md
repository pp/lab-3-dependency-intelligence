# Engineering decisions

Record only decisions that affect behavior, interfaces, failure semantics, or
verification. “The AI suggested it” is not a rationale.

## Decision 1

- Context: SPEC 5 says packages are scanned concurrently with a configurable
  positive package limit and AC-04 says no more than that many packages run at
  once. It does not say whether the limit is per scan call or per scanner.
- Options considered: (a) a semaphore created inside each `scan` call; (b) one
  semaphore owned by the `DependencyScanner` and shared by all concurrent scans.
- Decision: (b), applied to package loads. The scanner owns one semaphore of
  `max_concurrent_packages`; a package load (the three concurrent source
  operations for one coordinate) holds a slot for its duration, whichever scan
  started it. Cache hits and coalesced waiters do not hold a slot: the single
  in-flight load per coordinate does. Waiters therefore cannot deadlock the load
  they wait for, and coalescing behaves the same for every limit.
- Consequences and risk: concurrent API requests share the bound, so total
  upstream pressure is bounded for the process, at the cost that one large scan
  can delay another. The HTTP pool is bounded separately; with the default 8
  packages and up to four requests per package the default 24-connection pool
  can queue requests (see EVIDENCE.md for the remaining production risk).
- Specification or acceptance criteria affected: SPEC 5, AC-04.
- Evidence that will verify it: `test_package_limit_and_order_are_preserved`,
  plus a unit test running two overlapping scans against one scanner.

## Decision 2

- Context: `ProjectScanReport.status` treats any non-`None` assessment as useful
  data, and SPEC 2 says an empty successful source answer (`[]`) is trustworthy
  while a failed source is `null`.
- Options considered: (a) always build a `PackageAssessment`, even when every
  source failed; (b) return `assessment=None` when every source failed.
- Decision: (b). If all three sources fail the result has `assessment=None` and
  three attributed failures; otherwise the assessment carries `None` for each
  failed source and a real value (including `()` for OSV) for each successful one.
  Only an assessment with all three sources successful is written to the cache.
  An unexpected non-source exception becomes a non-retryable `unexpected` failure
  with a fixed safe detail (never the exception text); cancellation is never
  swallowed.
- Consequences and risk: a package where only OSV answered `[]` counts as
  `partial`, not `failed`. This matches the SPEC wording that any useful data
  makes the report partial.
- Specification or acceptance criteria affected: SPEC 2, 6, 7; AC-05, AC-06,
  AC-07.
- Evidence that will verify it: orchestration unit tests for all-failed,
  one-failed, and unexpected-exception cases; the API 503/200 acceptance tests.

## Decision 3

- Context: deps.dev responses echo a `versionKey`; `upstream_models.VersionKey`
  exposes `coordinate()` for it. Two independent deps.dev requests can both fail.
  A concurrent miss can also land just after another load stored its result.
- Options considered: trust the response body versus compare it to the requested
  coordinate; report either or both endpoint failures; skip or perform a second
  cache read inside the single-flight load.
- Decision: (1) a deps.dev metadata or graph root whose `versionKey` does not
  normalize to the requested coordinate, or cannot be normalized at all, is an
  `invalid_response`. (2) The source yields one failure per source; when both
  endpoint requests fail the metadata endpoint failure is reported (deterministic
  order). Both requests run to completion before the outcome is decided, so the
  reported failure never depends on which request happened to fail first; if the
  caller is cancelled, both requests are cancelled and awaited. Identity is
  compared by normalized name and PEP 440 version equality, not string equality.
  (3) The load function
  re-checks the cache before calling sources; a hit found there is reported as
  `hit`, so no duplicate upstream work happens in that race.
- Consequences and risk: a legitimate upstream that returns a differently
  normalized name would be rejected; canonicalization through
  `DependencyCoordinate` makes this unlikely. Reporting one failure per source
  matches the per-source attribution in SPEC 7.
- Specification or acceptance criteria affected: SPEC 4.3, 5, 6; AC-02, AC-03,
  AC-05.
- Evidence that will verify it: deps.dev adapter unit tests for mismatched
  identity and double failure; scanner test for the cache re-check race.

## Decision 4

- Context: SPEC 5 requires that cancelling a scan "cancels and awaits" its
  outstanding child tasks. The supplied `SingleFlight._release` cancels the shared
  load task when the last waiter leaves but returns without awaiting it. A probe
  showed source operations only observe cancellation one event-loop tick after
  the cancelled caller has already returned.
- Options considered: (a) leave `singleflight.py` as supplied and accept the
  one-tick gap; (b) await the cancelled load task in `_release`, outside the
  per-flight lock so other keys are not blocked.
- Decision: (b). `_release` removes the flight, cancels its task when the last
  waiter leaves, then waits for that task to finish. Waiter counting, result
  sharing, and the public `run` signature are unchanged.
- Consequences and risk: a cancelled caller now returns only after source
  coroutines have unwound, so a source that ignores cancellation could delay it;
  the supplied HTTP client honors cancellation.
- Specification or acceptance criteria affected: SPEC 5; AC-08.
- Evidence that will verify it: `tests/test_singleflight_unit.py` asserts the
  sources have observed cancellation as soon as the cancelled caller returns.

## Decision 5

- Context: the default settings allow 8 concurrent package loads, each issuing up
  to four upstream requests at once (PyPI, OSV, and two deps.dev endpoints), but
  the shared HTTP pool defaults to 24 connections. The supplied `httpx` timeout
  also applies to waiting for a pooled connection.
- Options considered: (a) change the supplied composition-root defaults;
  (b) leave them and record the limitation.
- Decision: (b). The pool bound is a required, supplied safety limit (SPEC 5) and
  the right size depends on deployment and upstream latency. With healthy
  upstreams the queue drains quickly and no failure occurs; the deterministic
  evidence runs never exceeded it.
- Consequences and risk: under slow upstreams and a full package limit, a request
  may wait for a connection until the request timeout and then be reported as a
  retryable `timeout` failure for that source even though the upstream was not
  consulted. Operators should keep `MAX_HTTP_CONNECTIONS` at or above four times
  `MAX_CONCURRENT_PACKAGES` or raise the request timeout. This is recorded as the
  remaining production risk in EVIDENCE.md.
- Specification or acceptance criteria affected: SPEC 5, 7.
- Evidence that will verify it: none by test; documented limitation only.
