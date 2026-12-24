import re
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.scanner.dto import QualityFinding
from app.scanner.packagist_cache import fetch_many_with_cache
from app.scanner.semver import constraints_overlap

_P2_URL_TEMPLATE = "https://repo.packagist.org/p2/{package}.json"

# Composer's own stability vocabulary (minimum-stability: dev < alpha < beta < RC <
# stable). Packagist's P2 API lists versions newest-first but does NOT filter by
# stability — confirmed live: symfony/console's P2 response lists "v8.2.0-BETA1"
# ahead of the true latest stable "v8.1.11". Taking versions[0] unfiltered produces a
# false outdated_dependency finding for a module already on the newest stable release.
_PRERELEASE_RE = re.compile(r"-(dev|alpha|beta|rc)", re.IGNORECASE)


def _cache_key(package_name: str) -> str:
    return f"p2:{package_name}"


async def _fetch_from_packagist(package_name: str) -> dict[str, Any] | None:
    """HTTP-only, no session — safe to run concurrently across packages, unlike
    packagist_cache.py's get_cached/set_cached which share the scan's one AsyncSession.
    """
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(_P2_URL_TEMPLATE.format(package=package_name))
            if response.status_code == 404:
                # Not on Packagist (magento/framework, every magento/module-*,
                # private vendor packages). An empty but valid answer gets cached
                # like a real one, so it isn't fetched again for every module on
                # every scan; it yields no finding, same as before. Network and
                # 5xx errors still return None and are retried next time.
                return {"packages": {}}
            response.raise_for_status()
            data: dict[str, Any] = response.json()
            return data
    except (httpx.HTTPError, ValueError):  # ValueError: not JSON, e.g. a proxy's error page
        return None


def _latest_version_entry(package_name: str, data: dict[str, Any]) -> dict[str, Any] | None:
    versions: list[dict[str, Any]] = data.get("packages", {}).get(package_name) or []
    for entry in versions:
        version = entry.get("version", "")
        if not _PRERELEASE_RE.search(version):
            return entry
    # Every listed version is a pre-release (e.g. a package with no stable release
    # yet) — fall back to the newest one rather than reporting nothing.
    return versions[0] if versions else None


async def check_abandoned_outdated(
    session: AsyncSession, requirements: dict[str, str], unreachable: set[str] | None = None
) -> list[QualityFinding]:
    """Packagist's package-metadata (P2) API — shares the same cache table as
    the CVE check. Non-blocking: staleness/abandonment is tech debt, not a
    known vulnerability, matching v1's own severity judgment.
    """
    data_by_package = await fetch_many_with_cache(
        session, list(requirements), _cache_key, _fetch_from_packagist, unreachable
    )

    findings: list[QualityFinding] = []
    for package_name, declared_constraint in requirements.items():
        data = data_by_package.get(package_name)
        if data is None:
            continue
        latest = _latest_version_entry(package_name, data)
        if latest is None:
            continue

        abandoned = latest.get("abandoned")
        if abandoned:
            suffix = f" — use {abandoned} instead" if isinstance(abandoned, str) else ""
            findings.append(
                QualityFinding(
                    check_type="abandoned_dependency",
                    severity="warning",
                    file_path="composer.json",
                    line=None,
                    message=f"{package_name} is abandoned{suffix}",
                )
            )
            continue  # an abandoned package's "latest" isn't a meaningful outdated baseline

        latest_version = latest.get("version")
        if latest_version and not constraints_overlap(declared_constraint, latest_version):
            findings.append(
                QualityFinding(
                    check_type="outdated_dependency",
                    severity="warning",
                    file_path="composer.json",
                    line=None,
                    message=(
                        f"{package_name} {declared_constraint} does not allow "
                        f"the latest release {latest_version}"
                    ),
                )
            )
    return findings
