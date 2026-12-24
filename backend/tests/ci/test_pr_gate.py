import subprocess

import httpx
import pytest

from app.ci import pr_gate


class _FakeResponse:
    status_code = 200

    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


def _git(folder, *args):
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *identity, *args], cwd=folder, check=True, capture_output=True)


def test_changed_files_names_non_ascii_files_and_both_places_of_a_moved_one(tmp_path):
    _git(tmp_path, "init", "-b", "main")
    (tmp_path / "Old.php").write_text("the same content in both places\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-m", "base")
    _git(tmp_path, "checkout", "-b", "pr")
    (tmp_path / "Old.php").rename(tmp_path / "New.php")
    (tmp_path / "Café menu.php").write_text("x")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-m", "change")

    assert sorted(pr_gate.changed_files(str(tmp_path), "main")) == ["Café menu.php", "New.php", "Old.php"]


def test_many_files_are_asked_about_in_several_requests(monkeypatch):
    requests = []

    def fake_get(url, params, timeout):
        paths = params["paths"].split(",")
        requests.append(paths)
        module = {"module_id": 1, "name": "A_B", "path": "a", "matched_paths": paths[1:], "findings": []}
        return _FakeResponse({"modules": [module], "unmatched_paths": paths[:1]})

    monkeypatch.setattr(pr_gate.httpx, "get", fake_get)
    paths = [f"app/code/Acme/Module/Model/Class{i}.php" for i in range(1000)]

    result = pr_gate.fetch_findings("http://api", "/store", paths)

    assert [path for request in requests for path in request] == paths
    assert all(len(str(httpx.QueryParams({"paths": ",".join(request)}))) < 7000 for request in requests)
    [module] = result.modules
    assert len(requests) > 1
    assert len(module.matched_paths) + len(result.unmatched_paths) == 1000


def test_fetch_findings_returns_empty_result_without_calling_the_api_when_there_are_no_paths(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("httpx.get should not be called with no changed paths")

    monkeypatch.setattr(pr_gate.httpx, "get", fail)

    result = pr_gate.fetch_findings("http://api", "/store", [])

    assert result.modules == []
    assert result.unmatched_paths == []
    assert result.has_blocking_finding is False


def test_fetch_findings_calls_the_endpoint_and_parses_modules_and_findings(monkeypatch):
    captured = {}

    def fake_get(url, params, timeout):
        captured["url"] = url
        captured["params"] = params
        return _FakeResponse(
            {
                "modules": [
                    {
                        "module_id": 1,
                        "name": "Vendor_Foo",
                        "path": "app/code/Vendor/Foo",
                        "matched_paths": ["app/code/Vendor/Foo/Model/Thing.php"],
                        "findings": [
                            {
                                "check_type": "hardcoded_secret",
                                "severity": "blocking",
                                "file_path": "Model/Thing.php",
                                "line": 12,
                                "message": "looks like an API key",
                            }
                        ],
                    }
                ],
                "unmatched_paths": ["README.md"],
            }
        )

    monkeypatch.setattr(pr_gate.httpx, "get", fake_get)

    result = pr_gate.fetch_findings(
        "http://api/", "/store", ["app/code/Vendor/Foo/Model/Thing.php", "README.md"]
    )

    assert captured["url"] == "http://api/modules/findings-by-path"
    assert captured["params"] == {
        "repo_root": "/store",
        "paths": "app/code/Vendor/Foo/Model/Thing.php,README.md",
    }
    assert result.unmatched_paths == ["README.md"]
    assert len(result.modules) == 1
    module = result.modules[0]
    assert module.name == "Vendor_Foo"
    assert module.findings[0].check_type == "hardcoded_secret"
    assert result.has_blocking_finding is True


def test_fetch_findings_raises_on_an_http_error(monkeypatch):
    def fake_get(url, params, timeout):
        return httpx.Response(500, request=httpx.Request("GET", url))

    monkeypatch.setattr(pr_gate.httpx, "get", fake_get)

    with pytest.raises(httpx.HTTPStatusError):
        pr_gate.fetch_findings("http://api", "/store", ["a.php"])


def test_render_report_is_clean_when_there_are_no_findings_at_all():
    result = pr_gate.GateResult(modules=[], unmatched_paths=["README.md"])

    report = pr_gate.render_report(result)

    assert "✅ No blocking findings" in report
    assert "❌" not in report


def test_render_report_skips_a_matched_module_that_has_no_findings():
    clean_module = pr_gate.ModuleFindings(
        module_id=1, name="Vendor_Clean", path="app/code/Vendor/Clean", matched_paths=["x.php"], findings=[]
    )
    result = pr_gate.GateResult(modules=[clean_module], unmatched_paths=[])

    report = pr_gate.render_report(result)

    assert "Vendor_Clean" not in report
    assert "✅ No blocking findings" in report


def test_render_report_omits_the_line_number_from_the_citation_when_there_is_none():
    module = pr_gate.ModuleFindings(
        module_id=1,
        name="Vendor_Foo",
        path="app/code/Vendor/Foo",
        matched_paths=["composer.json"],
        findings=[
            pr_gate.Finding(
                check_type="composer_completeness",
                severity="warning",
                file_path="composer.json",
                line=None,
                message="missing require-dev",
            )
        ],
    )
    result = pr_gate.GateResult(modules=[module], unmatched_paths=[])

    report = pr_gate.render_report(result)

    assert "`composer.json`" in report
    assert "composer.json:None" not in report


def test_render_report_flags_blocking_findings_first_with_a_citation():
    module = pr_gate.ModuleFindings(
        module_id=1,
        name="Vendor_Foo",
        path="app/code/Vendor/Foo",
        matched_paths=["app/code/Vendor/Foo/Model/Thing.php"],
        findings=[
            pr_gate.Finding(
                check_type="phpstan_error", severity="warning", file_path=None, line=None, message="a warning"
            ),
            pr_gate.Finding(
                check_type="hardcoded_secret",
                severity="blocking",
                file_path="Model/Thing.php",
                line=12,
                message="looks like an API key",
            ),
        ],
    )
    result = pr_gate.GateResult(modules=[module], unmatched_paths=[])

    report = pr_gate.render_report(result)

    assert "❌ 1 blocking finding(s)" in report
    assert "### Vendor_Foo (`app/code/Vendor/Foo`)" in report
    blocking_line = next(line for line in report.splitlines() if "hardcoded_secret" in line)
    warning_line = next(line for line in report.splitlines() if "phpstan_error" in line)
    assert report.index(blocking_line) < report.index(warning_line)
    assert "`Model/Thing.php:12`" in blocking_line


def test_main_writes_the_report_and_returns_1_when_a_blocking_finding_is_touched(monkeypatch, tmp_path):
    monkeypatch.setattr(pr_gate, "changed_files", lambda local_checkout, base_ref: ["Model/Thing.php"])
    monkeypatch.setattr(
        pr_gate,
        "fetch_findings",
        lambda api_url, repo_root, paths: pr_gate.GateResult(
            modules=[
                pr_gate.ModuleFindings(
                    module_id=1,
                    name="Vendor_Foo",
                    path="app/code/Vendor/Foo",
                    matched_paths=paths,
                    findings=[
                        pr_gate.Finding(
                            check_type="hardcoded_secret",
                            severity="blocking",
                            file_path=None,
                            line=None,
                            message="m",
                        )
                    ],
                )
            ],
            unmatched_paths=[],
        ),
    )
    report_path = tmp_path / "report.md"

    exit_code = pr_gate.main(
        [
            "--local-checkout",
            str(tmp_path),
            "--base-ref",
            "origin/main",
            "--api-url",
            "http://api",
            "--magewiki-repo-root",
            "/store",
            "--report",
            str(report_path),
        ]
    )

    assert exit_code == 1
    assert "❌" in report_path.read_text()


def test_main_returns_0_when_nothing_blocking_is_touched(monkeypatch, tmp_path):
    monkeypatch.setattr(pr_gate, "changed_files", lambda local_checkout, base_ref: [])
    monkeypatch.setattr(
        pr_gate,
        "fetch_findings",
        lambda api_url, repo_root, paths: pr_gate.GateResult(modules=[], unmatched_paths=[]),
    )
    report_path = tmp_path / "report.md"

    exit_code = pr_gate.main(
        [
            "--local-checkout",
            str(tmp_path),
            "--base-ref",
            "origin/main",
            "--api-url",
            "http://api",
            "--magewiki-repo-root",
            "/store",
            "--report",
            str(report_path),
        ]
    )

    assert exit_code == 0
    assert "✅" in report_path.read_text()


def test_an_unknown_store_fails_the_gate_instead_of_passing_it(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(pr_gate, "changed_files", lambda local_checkout, base_ref: ["app/code/A/B/C.php"])
    monkeypatch.setattr(
        pr_gate.httpx, "get", lambda url, **kw: httpx.Response(404, request=httpx.Request("GET", url))
    )
    report_path = tmp_path / "report.md"
    arguments = {
        "--local-checkout": str(tmp_path),
        "--base-ref": "origin/main",
        "--api-url": "http://api",
        "--magewiki-repo-root": "/typo",
        "--report": str(report_path),
    }

    assert pr_gate.main([part for pair in arguments.items() for part in pair]) == 1
    assert "no scanned store at `/typo`" in report_path.read_text()
    assert "✅" not in report_path.read_text()


def _finding(severity: str, message: str = "m") -> pr_gate.Finding:
    return pr_gate.Finding(check_type="x", severity=severity, file_path=None, line=None, message=message)


def test_render_report_counts_files_outside_any_module_and_shortens_long_lists():
    module = pr_gate.ModuleFindings(1, "A_B", "p", [], [_finding("warning")] * 500 + [_finding("blocking")] * 30)
    report = pr_gate.render_report(pr_gate.GateResult(modules=[module], unmatched_paths=["a", "b"]))

    assert "2 changed file(s) are not part of any scanned module" in report
    assert report.count("\U0001f534") == 30
    assert report.count("\U0001f7e0") == 20
    assert "… and 480 more that don't block" in report


def test_render_report_never_exceeds_what_github_accepts_as_a_comment():
    module = pr_gate.ModuleFindings(1, "A_B", "p", [], [_finding("blocking", "long " * 50)] * 500)
    report = pr_gate.render_report(pr_gate.GateResult(modules=[module], unmatched_paths=[]))

    assert len(report) < 65_536
    assert "report shortened" in report


def _raise(exc: Exception):
    def fail(*args, **kwargs):
        raise exc

    return fail


@pytest.mark.parametrize(
    ("broken", "exc", "expected"),
    [
        ("changed_files", subprocess.CalledProcessError(128, "git", stderr="bad revision"), "`fetch-depth: 0`"),
        ("fetch_findings", httpx.ConnectError("http://secret-host refused"), "(ConnectError)"),
        ("fetch_findings", ValueError("not JSON"), "(ValueError)"),
        (
            "fetch_findings",
            httpx.HTTPStatusError(
                "http://secret-host", request=httpx.Request("GET", "http://x"), response=httpx.Response(401)
            ),
            "(HTTP 401)",
        ),
    ],
)
def test_a_failed_check_is_explained_in_the_report(monkeypatch, tmp_path, broken, exc, expected):
    monkeypatch.setattr(pr_gate, "changed_files", lambda local_checkout, base_ref: ["a.php"])
    monkeypatch.setattr(pr_gate, broken, _raise(exc))
    report_path = tmp_path / "report.md"
    arguments = ["--local-checkout", ".", "--base-ref", "origin/main", "--api-url", "http://secret-host"]
    arguments += ["--magewiki-repo-root", "/store", "--report", str(report_path)]

    assert pr_gate.main(arguments) == 1
    report = report_path.read_text()
    assert "❌ Nothing was checked" in report
    assert expected in report
    assert "secret-host" not in report
