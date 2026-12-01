"""End-to-end acceptance tests using real adapters against deterministic fake upstreams."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from dependency_intelligence import fake_upstreams
from dependency_intelligence.agent_tool import DependencyScanTool
from dependency_intelligence.api import create_app
from dependency_intelligence.bootstrap import Settings, build_scanner
from dependency_intelligence.domain import ProjectScanReport
from dependency_intelligence.service import DependencyScanner

FIXTURE_URL = "http://fixture"


@dataclass
class Stack:
    scanner: DependencyScanner
    upstream: httpx.AsyncClient

    def api(self, *, timeout: float = 10.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(
                app=create_app(scanner=self.scanner, scan_timeout_seconds=timeout)
            ),
            base_url="http://api",
        )

    async def calls(self) -> dict[str, int]:
        response = await self.upstream.get("/_admin/calls")
        return cast(dict[str, int], response.json())


@pytest.fixture
async def stack() -> AsyncIterator[Stack]:
    settings = Settings(
        pypi_base_url=FIXTURE_URL,
        osv_base_url=FIXTURE_URL,
        deps_dev_base_url=FIXTURE_URL,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=fake_upstreams.app), base_url=FIXTURE_URL
    ) as upstream:
        await upstream.post("/_admin/reset")
        yield Stack(build_scanner(upstream, settings), upstream)


def body(*coordinates: tuple[str, str]) -> dict[str, Any]:
    return {"dependencies": [{"name": name, "version": version} for name, version in coordinates]}


@pytest.mark.transport
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"dependencies": []},
        body(("not a package", "1.0")),
        body(("demo", "not-a-version")),
        body(("demo", "1.*")),
        body(("demo", "1.0"), ("Demo", "2.0")),
        body(("demo_pkg", "1.0"), ("demo-pkg", "1.0")),
        {"dependencies": [{"name": "demo", "version": "1.0", "ecosystem": "npm"}]},
        {"dependencies": [{"name": "demo", "version": "1.0", "extra": True}]},
        {"dependencies": [{"name": f"pkg{index}", "version": "1.0"} for index in range(201)]},
    ],
)
async def test_invalid_http_input_is_422_without_upstream_work(
    stack: Stack, payload: dict[str, Any]
) -> None:
    async with stack.api() as api:
        response = await api.post("/v1/scans", json=payload)
    assert response.status_code == 422
    assert await stack.calls() == {}


@pytest.mark.transport
async def test_complete_scan_then_identical_scan_is_served_from_cache(stack: Stack) -> None:
    request = body(("fastapi", "0.115.0"), ("Jinja2", "2.4.1"))
    async with stack.api() as api:
        first = await api.post("/v1/scans", json=request)
        calls_after_first = await stack.calls()
        second = await api.post("/v1/scans", json=request)
        calls_after_second = await stack.calls()

    assert first.status_code == second.status_code == 200
    first_report, second_report = first.json(), second.json()
    assert first_report["status"] == "complete"
    assert [item["cache_status"] for item in first_report["dependencies"]] == ["miss", "miss"]
    assert [item["cache_status"] for item in second_report["dependencies"]] == ["hit", "hit"]
    assert calls_after_first == {"pypi": 2, "osv": 2, "deps": 2, "deps_graph": 2}
    assert calls_after_second == calls_after_first

    assert [item["name"] for item in first_report["dependencies"]] == ["fastapi", "jinja2"]
    jinja = first_report["dependencies"][1]
    assert jinja["latest_version"] == "3.1.6"
    assert jinja["update_status"] == "outdated"
    assert jinja["licenses"] == ["MIT"]
    assert jinja["direct_dependency_count"] == 1
    assert jinja["vulnerabilities"] == [
        {
            "id": "GHSA-demo-0001",
            "aliases": ["CVE-COURSE-0001"],
            "summary": "Deterministic course vulnerability fixture",
        }
    ]
    assert first_report["summary"] == {
        "total_dependencies": 2,
        "vulnerable_dependencies": 1,
        "outdated_dependencies": 2,
        "failure_count": 0,
    }
    assert {**second_report, "dependencies": None} == {**first_report, "dependencies": None}


@pytest.mark.transport
async def test_osv_outage_is_partial_attributed_and_not_cached(stack: Stack) -> None:
    request = body(("unavailable-osv-demo", "1.0.0"))
    async with stack.api() as api:
        first = await api.post("/v1/scans", json=request)
        osv_calls_first = (await stack.calls())["osv"]
        second = await api.post("/v1/scans", json=request)
        calls_second = await stack.calls()

    assert first.status_code == 200
    report = first.json()
    assert report["status"] == "partial"
    record = report["dependencies"][0]
    assert record["vulnerabilities"] is None
    assert record["latest_version"] == "2.0.0"
    assert record["licenses"] == ["MIT"]
    assert record["complete"] is False
    assert len(report["failures"]) == 1
    failure = report["failures"][0]
    assert (failure["service"], failure["kind"], failure["retryable"]) == (
        "osv",
        "unavailable",
        True,
    )
    assert failure["status_code"] == 503
    assert "simulated service failure" not in str(report)

    assert second.json()["dependencies"][0]["cache_status"] == "miss"
    assert calls_second["osv"] > osv_calls_first
    assert calls_second["pypi"] == 2


@pytest.mark.transport
async def test_all_sources_failing_returns_503_with_every_attribution(stack: Stack) -> None:
    async with stack.api() as api:
        response = await api.post("/v1/scans", json=body(("missing-demo", "1.0.0")))
    assert response.status_code == 503
    report = response.json()
    assert report["status"] == "failed"
    assert {failure["service"] for failure in report["failures"]} == {"pypi", "osv", "deps.dev"}
    assert {failure["kind"] for failure in report["failures"]} == {"not_found"}
    assert report["dependencies"][0]["vulnerabilities"] is None


@pytest.mark.transport
@pytest.mark.parametrize(
    ("name", "service"),
    [("broken-pypi-demo", "pypi"), ("broken-osv-demo", "osv"), ("broken-deps-demo", "deps.dev")],
)
async def test_malformed_but_valid_json_is_an_attributed_invalid_response(
    stack: Stack, name: str, service: str
) -> None:
    async with stack.api() as api:
        response = await api.post("/v1/scans", json=body((name, "1.0.0")))
    assert response.status_code == 200
    report = response.json()
    assert report["status"] == "partial"
    assert [(item["service"], item["kind"]) for item in report["failures"]] == [
        (service, "invalid_response")
    ]


@pytest.mark.transport
async def test_scan_deadline_returns_504(stack: Stack) -> None:
    async with stack.api(timeout=0.2) as api:
        response = await api.post("/v1/scans", json=body(("slow-demo", "1.0.0")))
    assert response.status_code == 504
    assert response.json()["code"] == "scan_timeout"
    assert (await stack.calls())["pypi"] >= 1


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    return root


def snapshot(root: Path) -> list[str]:
    return sorted(str(path.relative_to(root)) for path in root.rglob("*"))


class NeverCalledScanner:
    async def scan(self, dependencies: object) -> ProjectScanReport:
        raise AssertionError("manifest rejection must happen before scanning")


def guarded_tool(root: Path) -> DependencyScanTool:
    return DependencyScanTool(
        workspace_root=root, scanner=cast(DependencyScanner, NeverCalledScanner())
    )


@pytest.mark.transport
async def test_agent_tool_returns_the_api_report_shape(stack: Stack, workspace: Path) -> None:
    (workspace / "requirements.lock").write_text(
        "# pinned\nfastapi==0.115.0\n\nJinja2==2.4.1  # old\n", encoding="utf-8"
    )
    tool = DependencyScanTool(workspace_root=workspace, scanner=stack.scanner)
    tool_report = await tool.execute()
    async with stack.api() as api:
        api_report = (
            await api.post("/v1/scans", json=body(("fastapi", "0.115.0"), ("jinja2", "2.4.1")))
        ).json()

    assert tool_report["status"] == "complete"
    assert set(tool_report) == set(api_report)
    assert [item["name"] for item in tool_report["dependencies"]] == ["fastapi", "jinja2"]
    assert tool_report["dependencies"][0].keys() == api_report["dependencies"][0].keys()


@pytest.mark.transport
async def test_agent_tool_accepts_nested_workspace_manifest(stack: Stack, workspace: Path) -> None:
    (workspace / "service").mkdir()
    (workspace / "service" / "requirements.lock").write_text("jinja2==2.4.1\n", encoding="utf-8")
    tool = DependencyScanTool(workspace_root=workspace, scanner=stack.scanner)
    assert (await tool.execute("service/requirements.lock"))["status"] == "complete"


@pytest.mark.transport
async def test_agent_tool_rejects_unsafe_paths_before_scanning(
    tmp_path: Path, workspace: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "requirements.lock").write_text("secret==1.0\n", encoding="utf-8")
    (tmp_path / "requirements.lock").write_text("secret==1.0\n", encoding="utf-8")
    (workspace / ".hidden").mkdir()
    (workspace / ".hidden" / "requirements.lock").write_text("demo==1.0\n", encoding="utf-8")
    (workspace / "other.lock").write_text("demo==1.0\n", encoding="utf-8")
    (workspace / "escape-file").mkdir()
    (workspace / "escape-file" / "requirements.lock").symlink_to(outside / "requirements.lock")
    (workspace / "escape-dir").symlink_to(outside, target_is_directory=True)
    tool = guarded_tool(workspace)

    rejected = [
        str(tmp_path / "requirements.lock"),
        str(workspace / "requirements.lock"),
        "../requirements.lock",
        "sub/../requirements.lock",
        ".hidden/requirements.lock",
        "other.lock",
        "escape-file/requirements.lock",
        "escape-dir/requirements.lock",
        "missing/requirements.lock",
        "",
    ]
    for path in rejected:
        result = await tool.execute(path)
        assert result["status"] == "invalid_manifest_path", path
        assert "secret" not in str(result)


@pytest.mark.transport
@pytest.mark.parametrize(
    "content",
    [
        "demo>=1.0\n",
        "demo==1.*\n",
        "demo[extra]==1.0\n",
        "demo==1.0; python_version<'3.12'\n",
        "demo @ https://example.com/demo.whl\n",
        "demo==1.0\nDemo==2.0\n",
        "# nothing here\n",
        "demo==not-a-version\n",
    ],
)
async def test_agent_tool_rejects_unsupported_manifest_syntax(
    workspace: Path, content: str
) -> None:
    (workspace / "requirements.lock").write_text(content, encoding="utf-8")
    result = await guarded_tool(workspace).execute()
    assert result["status"] == "invalid_manifest"
    assert result["issues"]


@pytest.mark.transport
async def test_agent_tool_rejects_invalid_utf8_oversize_and_too_many(workspace: Path) -> None:
    tool = guarded_tool(workspace)
    manifest = workspace / "requirements.lock"

    manifest.write_bytes(b"demo==1.0\n\xff\xfe\n")
    assert (await tool.execute())["status"] == "invalid_manifest"

    manifest.write_text("demo==1.0\n" + "# padding\n" * 7_000, encoding="utf-8")
    assert manifest.stat().st_size > 64_000
    assert (await tool.execute())["status"] == "invalid_manifest"

    manifest.write_text("".join(f"pkg{i}==1.0\n" for i in range(201)), encoding="utf-8")
    assert (await tool.execute())["status"] == "invalid_manifest"


@pytest.mark.transport
async def test_agent_tool_never_writes_to_the_workspace(stack: Stack, workspace: Path) -> None:
    (workspace / "requirements.lock").write_text("jinja2==2.4.1\n", encoding="utf-8")
    before = snapshot(workspace)
    await DependencyScanTool(workspace_root=workspace, scanner=stack.scanner).execute()
    assert snapshot(workspace) == before
