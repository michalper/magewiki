from sqlalchemy.ext.asyncio import AsyncSession

from app.scanner.dto import QualityFinding
from app.scanner.magento_github import (
    GitHubUnavailableError,
    fetch_release_component_versions,
    fetch_release_php_constraint,
    resolve_latest_release,
)
from app.scanner.semver import constraints_overlap


def compare_against_release(
    tag: str,
    target_php_constraint: str | None,
    component_versions: dict[str, str],
    php_constraint: str | None,
    requirements: dict[str, str],
) -> list[QualityFinding]:
    """Pure, no-I/O comparison of one module against one already-fetched
    release's data -- extracted so Phase 27's on-demand upgrade-impact
    endpoint can fetch a chosen release's data once and compare every module
    in a fleet against it in-memory, instead of re-fetching per module (still
    a packagist_cache round trip each time) the way a naive per-module call
    to check_magento_upgrade_readiness would. Two signals, both against the
    exact data the target release itself declares (not an approximation via
    "latest on Packagist" — see magento_github.py for why that's not
    available for Magento's own packages):

    - the module's own require.php constraint vs. the target release's
      require.php constraint
    - each magento/* requirement's constraint vs. the exact version that
      package is locked to in the target release
    """
    findings: list[QualityFinding] = []

    if (
        php_constraint
        and target_php_constraint
        and not constraints_overlap(php_constraint, target_php_constraint)
    ):
        findings.append(
            QualityFinding(
                check_type="magento_php_incompatible",
                severity="blocking",
                file_path="composer.json",
                line=None,
                message=(
                    f"Requires PHP {php_constraint}, but Magento {tag} needs "
                    f"{target_php_constraint}"
                ),
            )
        )

    magento_requirements = {
        name: constraint for name, constraint in requirements.items() if name.startswith("magento/")
    }
    for package_name, declared_constraint in magento_requirements.items():
        locked_version = component_versions.get(package_name)
        if locked_version and not constraints_overlap(declared_constraint, locked_version):
            findings.append(
                QualityFinding(
                    check_type="magento_version_blocker",
                    severity="blocking",
                    file_path="composer.json",
                    line=None,
                    message=(
                        f"{package_name} {declared_constraint} does not allow "
                        f"Magento {tag}'s {locked_version}"
                    ),
                )
            )

    return findings


async def check_magento_upgrade_readiness(
    session: AsyncSession, php_constraint: str | None, requirements: dict[str, str]
) -> list[QualityFinding] | None:
    """Is this module ready for the latest Magento release? None when GitHub gave
    no answer and none is stored: the module wasn't checked, which the caller must
    not present as "no problems". A flaky external call never fails the whole scan.
    """
    try:
        return await _check_against_latest_release(session, php_constraint, requirements)
    except GitHubUnavailableError:
        return None


async def _check_against_latest_release(
    session: AsyncSession, php_constraint: str | None, requirements: dict[str, str]
) -> list[QualityFinding]:
    tag = await resolve_latest_release(session)
    if tag is None:
        return []

    magento_requirements = {
        name: constraint for name, constraint in requirements.items() if name.startswith("magento/")
    }
    # Sequential, not asyncio.gather — both calls share the one `session`
    # AsyncSession (via packagist_cache's get_cached/set_cached), and
    # SQLAlchemy's AsyncSession doesn't support concurrent use from multiple
    # coroutines (confirmed directly: gather here raised a real
    # IllegalStateChangeError under load). Cheap regardless: both read the
    # same tag's composer.json, so the second call is always a cache hit
    # after the first, never a second real GitHub round trip.
    target_php_constraint = await fetch_release_php_constraint(session, tag)
    component_versions = await fetch_release_component_versions(session, tag) if magento_requirements else {}

    return compare_against_release(tag, target_php_constraint, component_versions, php_constraint, requirements)
