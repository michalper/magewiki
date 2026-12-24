"""MageWiki PR gate (Phase 26) -- a standalone CLI, not part of the FastAPI
backend process. It runs inside a *third-party* Magento store's own CI job
and fails that job's check when the pull request touches a module that a
MageWiki instance already knows has a blocking quality finding (CVE,
hardcoded secret, Magento-upgrade blocker, ...). Deliberately dependency-light
-- stdlib + httpx only, no `app.models`/`app.db`/FastAPI/SQLAlchemy imports --
so the consumer repo's CI image only needs `pip install httpx`, not the whole
backend. See CLAUDE.md's Phase 26 entry and docs/roadmap.md for the design.

Reads the *already-scanned* state of the target repo (whatever commit the
nightly cron / webhook last scanned) -- it does not trigger a fresh scan of
the PR branch itself.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import httpx

# GitHub rejects a comment over 65536 characters, and with it the whole report.
_MAX_REPORT_LENGTH = 60_000
# Non-blocking findings listed per module; the rest is only counted.
_MAX_OTHER_FINDINGS = 20

# Of the changed files in one request: they go into the address, and servers refuse
# one that is too long (8 KB in nginx).
_MAX_PATHS_LENGTH = 6_000

_SEVERITY_BADGE = {"blocking": "\U0001f534", "warning": "\U0001f7e0", "info": "\U0001f535"}


class UnknownStoreError(Exception):
    """MageWiki has no scanned store under the given repo_root."""


@dataclass
class Finding:
    check_type: str
    severity: str
    file_path: str | None
    line: int | None
    message: str


@dataclass
class ModuleFindings:
    module_id: int
    name: str
    path: str
    matched_paths: list[str]
    findings: list[Finding]


@dataclass
class GateResult:
    modules: list[ModuleFindings]
    unmatched_paths: list[str]

    @property
    def has_blocking_finding(self) -> bool:
        return any(finding.severity == "blocking" for module in self.modules for finding in module.findings)


def changed_files(local_checkout: str, base_ref: str) -> list[str]:
    """Every file this PR's branch (HEAD, checked out at `local_checkout`)
    changes relative to `base_ref` -- plain `git diff`, no MageWiki call.
    A moved file counts in both places. -z because git otherwise writes
    "Za\\305\\274" for non-ASCII names.
    """
    output = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", f"{base_ref}...HEAD"],
        cwd=local_checkout,
        check=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    ).stdout
    return [path for path in output.split("\0") if path]


def _batches(paths: list[str]) -> Iterator[list[str]]:
    batch: list[str] = []
    length = 0
    for path in paths:
        path_length = len(quote(path, safe="")) + len("%2C")
        if batch and length + path_length > _MAX_PATHS_LENGTH:
            yield batch
            batch, length = [], 0
        batch.append(path)
        length += path_length
    if batch:
        yield batch


def fetch_findings(api_url: str, magewiki_repo_root: str, paths: list[str]) -> GateResult:
    """Resolves `paths` against a running MageWiki instance's
    GET /modules/findings-by-path. `magewiki_repo_root` is the `repo_root`
    value MageWiki's own scanner stored for this store -- deliberately not
    `local_checkout` (the CI job's ephemeral checkout path, e.g.
    /home/runner/work/..., never matches whatever path the nightly scanner
    used).
    """
    modules: dict[int, ModuleFindings] = {}
    unmatched_paths: list[str] = []
    for batch in _batches(paths):
        response = httpx.get(
            f"{api_url.rstrip('/')}/modules/findings-by-path",
            params={"repo_root": magewiki_repo_root, "paths": ",".join(batch)},
            timeout=30.0,
        )
        if response.status_code == 404:
            raise UnknownStoreError(magewiki_repo_root)
        response.raise_for_status()
        body = response.json()

        unmatched_paths += body["unmatched_paths"]
        for module in body["modules"]:
            if known := modules.get(module["module_id"]):
                known.matched_paths += module["matched_paths"]
                continue
            modules[module["module_id"]] = ModuleFindings(
                module_id=module["module_id"],
                name=module["name"],
                path=module["path"],
                matched_paths=module["matched_paths"],
                findings=[Finding(**finding) for finding in module["findings"]],
            )
    return GateResult(modules=list(modules.values()), unmatched_paths=unmatched_paths)


def _why_nothing_was_checked(exc: Exception, args: argparse.Namespace) -> str:
    """For the public PR comment, so without MageWiki's address."""
    if isinstance(exc, UnknownStoreError):
        return (
            f"MageWiki has no scanned store at `{args.magewiki_repo_root}`. "
            "Set the gate's repo root to the path shown on MageWiki's Repos page, or scan the store first."
        )
    if isinstance(exc, subprocess.CalledProcessError):
        return (
            f"git couldn't compare this branch with `{args.base_ref}`. "
            "Check the base ref, and that the checkout step uses `fetch-depth: 0`."
        )
    if isinstance(exc, httpx.HTTPStatusError):
        return f"MageWiki answered with an error (HTTP {exc.response.status_code})."
    return f"MageWiki gave no usable answer ({type(exc).__name__}). Check that it is running and the API address."


def render_report(result: GateResult) -> str:
    """The sticky PR-comment body (same marocchino/sticky-pull-request-
    comment pattern the Phase 7b RAG-eval comment already uses). Blocking
    findings first, so the verdict is readable without scrolling.
    """
    blocking_count = sum(
        1 for module in result.modules for finding in module.findings if finding.severity == "blocking"
    )
    lines = ["## MageWiki PR gate", ""]
    if blocking_count:
        lines.append(f"❌ {blocking_count} blocking finding(s) on modules this PR touches — merge blocked.")
    else:
        lines.append("✅ No blocking findings on the modules this PR touches.")
    lines.append("")
    if result.unmatched_paths:
        lines += [f"{len(result.unmatched_paths)} changed file(s) are not part of any scanned module.", ""]

    for module in sorted(result.modules, key=lambda m: m.name):
        if not module.findings:
            continue
        lines.append(f"### {module.name} (`{module.path}`)")
        ordered = sorted(module.findings, key=lambda f: (f.severity != "blocking", f.check_type))
        shown = sum(f.severity == "blocking" for f in ordered) + _MAX_OTHER_FINDINGS
        for finding in ordered[:shown]:
            badge = _SEVERITY_BADGE.get(finding.severity, "⚪")
            citation = ""
            if finding.file_path:
                location = f"{finding.file_path}:{finding.line}" if finding.line is not None else finding.file_path
                citation = f" — `{location}`"
            lines.append(f"- {badge} **{finding.check_type}**: {finding.message}{citation}")
        if len(ordered) > shown:
            lines.append(f"- … and {len(ordered) - shown} more that don't block")
        lines.append("")

    report = "\n".join(lines).rstrip() + "\n"
    if len(report) > _MAX_REPORT_LENGTH:
        report = report[:_MAX_REPORT_LENGTH].rsplit("\n", 1)[0] + "\n\n… report shortened, see MageWiki for the rest.\n"
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MageWiki PR gate")
    parser.add_argument("--local-checkout", required=True, help="git checkout to diff (for git diff only)")
    parser.add_argument("--base-ref", required=True, help="e.g. origin/main -- diffed against HEAD")
    parser.add_argument("--api-url", required=True, help="base URL of a reachable MageWiki instance")
    parser.add_argument(
        "--magewiki-repo-root", required=True, help="the repo_root value stored in MageWiki's DB for this store"
    )
    parser.add_argument("--report", required=True, help="Markdown report output path")
    args = parser.parse_args(argv)

    try:
        paths = changed_files(args.local_checkout, args.base_ref)
        result = fetch_findings(args.api_url, args.magewiki_repo_root, paths)
    except (UnknownStoreError, subprocess.CalledProcessError, httpx.HTTPError, ValueError) as exc:
        # Passing here would switch the gate off for good over a typo.
        failed = True
        report = f"## MageWiki PR gate\n\n❌ Nothing was checked: {_why_nothing_was_checked(exc, args)}\n"
        print(getattr(exc, "stderr", None) or repr(exc), file=sys.stderr)
    else:
        failed = result.has_blocking_finding
        report = render_report(result)

    with Path(args.report).open("w", encoding="utf-8") as report_file:
        report_file.write(report)
    print(report)

    return 1 if failed else 0


if __name__ == "__main__":  # pragma: no cover - entry-point guard, exercised via subprocess, not instrumented
    sys.exit(main())
