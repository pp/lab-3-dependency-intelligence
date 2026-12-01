# Concurrent dependency intelligence lab

Scans exact PyPI dependencies against three independent sources and returns one
stable report:

- PyPI for the latest version and Python requirement;
- OSV for known vulnerability advisories; and
- deps.dev for license, publication, and dependency-graph information.

Independent work runs concurrently, resource use is bounded, only complete
assessments are cached, and one failing source leaves a partial report with an
attributed failure instead of failing the whole scan. The same application service
powers an HTTP endpoint and a workspace-bounded agent tool.

## Status

The implementation is complete. The quality gate passes (see below) and
[EVIDENCE.md](EVIDENCE.md) maps every acceptance criterion in
[SPEC.md](SPEC.md) to a commit and a test or runtime observation.

## Documents

| File | Purpose |
| --- | --- |
| [HANDOUT.md](HANDOUT.md) | The lab assignment and process. |
| [SPEC.md](SPEC.md) | Authoritative behavior contract (not edited). |
| [AGENTS.md](AGENTS.md) | Repository working rules. |
| [TICKETS.md](TICKETS.md) | Ticket plan: goals, owned files, checks, merge order, commits. |
| [DECISIONS.md](DECISIONS.md) | Interpretations and trade-offs, recorded before code depended on them. |
| [EVIDENCE.md](EVIDENCE.md) | Quality gate, concurrency, cache, partial-failure, and boundary evidence; specification trace; acceptance decision. |

## Layout

| Concern | Module |
| --- | --- |
| Domain records and status semantics | `domain.py`, `ports.py`, `errors.py` |
| Transport to upstreams (bounded retry, size limit) | `http.py` |
| Source adapters | `sources/pypi.py`, `sources/osv.py`, `sources/deps_dev.py` |
| Strict upstream schemas and advisory merging | `upstream_models.py`, `advisories.py` |
| TTL/LRU cache | `cache.py` |
| Per-key work sharing | `singleflight.py` |
| Orchestration | `service.py` (`DependencyScanner`) |
| Presentation and transports | `reporting.py`, `api.py`, `agent_tool.py`, `manifest.py`, `tool_cli.py` |
| Composition root | `bootstrap.py` |
| Deterministic upstream fixtures | `fake_upstreams.py` |

All modules live in `src/dependency_intelligence/`.

## Setup

```bash
uv sync --locked --extra dev
uv run python checks/readiness.py
```

Python 3.12 is required.

## Run the API against the deterministic fixtures

In one terminal:

```bash
uv run dependency-fake-upstreams
```

In another:

```bash
PYPI_BASE_URL=http://127.0.0.1:8090 \
OSV_BASE_URL=http://127.0.0.1:8090 \
DEPS_DEV_BASE_URL=http://127.0.0.1:8090 \
uv run dependency-api
```

Then scan:

```bash
curl -s -X POST http://127.0.0.1:8000/v1/scans \
  -H 'content-type: application/json' \
  -d '{"dependencies":[{"name":"jinja2","version":"2.4.1"}]}'
curl -s http://127.0.0.1:8090/_admin/calls
```

Fixture behavior is selected by package name prefix: `slow-` (2 s per request),
`missing-` (404), `unavailable-<source>-` (503 from one source), and
`broken-<source>-` (valid JSON of the wrong shape). Reset counters with
`POST /_admin/reset`.

Response codes: 200 for complete and partial reports, 422 for invalid input
(before any upstream work), 503 when no source produced useful data, and 504 with
code `scan_timeout` when the scan deadline passes.

## Agent tool

```bash
uv run dependency-agent-tool --workspace sample-project --manifest requirements.lock
```

The tool reads one workspace-relative `requirements.lock` (`name==version` lines).
Without the `*_BASE_URL` variables from the section above it queries the real
services.
It rejects absolute paths, hidden or parent components, other filenames, and
symlinks that escape the workspace, and it never writes to the workspace.

## Configuration

Environment variables (defaults in `.env.example`): `PYPI_BASE_URL`,
`OSV_BASE_URL`, `DEPS_DEV_BASE_URL`, `REQUEST_TIMEOUT_SECONDS`,
`SCAN_TIMEOUT_SECONDS`, `MAX_CONCURRENT_PACKAGES`, `MAX_HTTP_CONNECTIONS`,
`CACHE_TTL_SECONDS`, `CACHE_MAX_ENTRIES`.

Keep `MAX_HTTP_CONNECTIONS` at or above four times `MAX_CONCURRENT_PACKAGES`;
otherwise requests can queue for a connection and time out (see Decision 5 in
[DECISIONS.md](DECISIONS.md)).

## Tests

```bash
uv run pytest                      # everything
uv run pytest -m sources           # source adapters
uv run pytest -m cache             # cache
uv run pytest -m orchestration     # scanner and single-flight
uv run pytest -m transport         # API, agent tool, end-to-end acceptance
```

`tests/test_contract.py` is the supplied public contract and is not edited. The
other test files were added with the tickets in [TICKETS.md](TICKETS.md).

## Final quality gate

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests checks
uv run pytest
```

## Known limitations

- Connection-pool pressure with default settings under slow upstreams
  (Decision 5).
- OSV result pagination is not handled.
- The cache is process-local, not shared across workers.
- Verified against deterministic fixtures only, not the live PyPI, OSV, or deps.dev
  services.
