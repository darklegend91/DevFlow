import runpy
from pathlib import Path

import pytest

from devflow import github


@pytest.mark.parametrize("kind", ["issues", "pulls"])
async def test_repository_page_filters_and_keeps_pagination(monkeypatch, kind):
    monkeypatch.setenv("DEVFLOW_GITHUB_REPOS", "example/repo")

    async def read(path):
        assert path == f"/repos/example/repo/{kind}?state=all&per_page=30&page=2"
        return [
            {
                "number": 12,
                "title": "Fix boundary",
                "state": "open",
                "draft": True,
                "pull_request": {},
            },
            {"number": 11, "title": "Boundary ticket", "state": "closed"},
        ], True

    monkeypatch.setattr(github, "request", read)
    result = await github.repository_page("example", "repo", kind, 2)
    assert result.has_next
    if kind == "issues":
        assert [item.number for item in result.items] == [11]
    else:
        assert result.items[0].status == "draft"


def test_failure_report_preserves_each_failure_and_network_marker(tmp_path):
    read_report = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "sandbox" / "run_suite.py")
    )["result_report"]
    junit = tmp_path / "report.xml"
    junit.write_text(
        """<testsuite>
        <testcase classname="tests.test_invoice" name="test_threshold">
            <failure message="Wrong total">AssertionError: 10000 != 9000</failure>
        </testcase>
        <testcase classname="tests.test_network" name="test_https">
            <error message="Internet needed">DEVFLOW_NO_INTERNET</error>
            <system-err>Network is unreachable</system-err>
        </testcase>
        <testcase classname="tests.test_invoice" name="test_zero" />
        </testsuite>"""
    )
    report = read_report(1, junit, tmp_path / "pytest.log")
    assert report["failed"] == 2 and report["passed"] == 1
    threshold, network = report["failure_logs"]
    assert threshold["node"].endswith("test_threshold")
    assert "10000 != 9000" in threshold["detail"]
    assert network["network_required"]
    assert network["output"] == "Network is unreachable"
