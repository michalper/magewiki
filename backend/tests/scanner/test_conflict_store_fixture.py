"""Validates the e2e Playwright fixture (backend/tests/fixtures/conflict-store)
actually triggers every check_type it's designed for, at the much faster
pytest/real-DB layer -- before relying on it inside a full docker-compose +
Playwright run. Four synthetic modules: Vendor_ConflictA/Vendor_ConflictB
deliberately collide on every fleet-wide conflict check plus the Phase 19
acl checks, the Phase 20 indexer/mview checks, the Phase 22 routes.xml
checks, feature-search round 4's virtualType/widget conflict checks, and
Phase 25's menu.xml/cache.xml conflict checks, Phase 32's layout checks and
Phase 33's extension-attribute type check
(ConflictA alone carries the
missing_acl controller and the
Packagist-cache-backed external checks); Vendor_QualityChecks carries every
other single-module check (hardcoded_secret, deprecated_annotation,
license_risk, magento_php_incompatible, and -- verified separately against
the real php-analyzer sidecar, not provable at this layer -- the five
static-analysis checks); Vendor_PhpunitSample carries a real, deliberately
failing PHPUnit run (phpunit_failure), also only provable against the real
sidecar. Vendor_UndeclaredDep injects a ConflictA class without declaring
ConflictA (undeclared_dependency, Phase 34).
Acme_VendorInstalled lives in vendor/ like a Composer-installed module; its
PHPStan/Rector findings are also only provable against the real sidecar.
"""
import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import Module, ModuleQualityFinding
from app.scanner import orchestrator
from app.scanner.orchestrator import (
    _CROSS_MODULE_CHECK_TYPES,
    _persist_conflict_findings,
    scan_repository_events,
)
from app.scanner.packagist_cache import set_cached

FIXTURES_DIR = Path(__file__).parent.parent / "fixtures"
CONFLICT_STORE_PATH = FIXTURES_DIR / "conflict-store"

_FLEET_WIDE_CHECK_TYPES = {
    "plugin_conflict",
    "composer_conflict",
    "webapi_route_conflict",
    "db_schema_conflict",
    "circular_dependency",
    "preference_conflict",
    "cron_job_conflict",
    "graphql_field_conflict",
    "acl_resource_conflict",
    "indexer_id_conflict",
    "view_id_conflict",
    "route_id_conflict",
    "frontname_conflict",
    "virtual_type_conflict",
    "widget_id_conflict",
    "menu_item_id_conflict",
    "cache_type_conflict",
    "layout_removed_element_used",
    "layout_move_conflict",
    "extension_attribute_type_conflict",
}


@pytest.mark.asyncio
async def test_conflict_store_fixture_triggers_every_fleet_wide_check(db_session):
    repo_root = str(CONFLICT_STORE_PATH.resolve())

    await set_cached(
        db_session,
        "advisories:vendor/vulnerable-pkg",
        {
            "advisories": {
                "vendor/vulnerable-pkg": [
                    {
                        "cve": "CVE-2024-99999",
                        "title": "Fake test advisory",
                        "link": "https://example.com",
                        "affectedVersions": "<2.0",
                    }
                ]
            }
        },
    )
    await set_cached(
        db_session,
        "p2:vendor/abandoned-pkg",
        {"packages": {"vendor/abandoned-pkg": [{"version": "1.0.0", "abandoned": True}]}},
    )
    await set_cached(
        db_session,
        "p2:vendor/outdated-pkg",
        {"packages": {"vendor/outdated-pkg": [{"version": "2.0.0", "abandoned": False}]}},
    )
    # vendor/conflict-version-probe is a fake package (composer_conflict only)
    # -- seeded "clean" so neither security_advisory nor abandoned/outdated
    # ever depends on a real network call for it, matching global-setup.ts.
    await set_cached(
        db_session,
        "advisories:vendor/conflict-version-probe",
        {"advisories": {"vendor/conflict-version-probe": []}},
    )
    await set_cached(
        db_session,
        "p2:vendor/conflict-version-probe",
        {"packages": {"vendor/conflict-version-probe": [{"version": "6.5.0", "abandoned": False}]}},
    )
    # Vendor_QualityChecks declares no magento/* requirement, so only the
    # php-constraint half of check_magento_upgrade_readiness ever reads
    # this -- "replace" can stay empty.
    await set_cached(db_session, "magento-github:latest-stable-release", {"tag_name": "2.4.8"})
    await set_cached(
        db_session,
        "magento-github:2.4.8:composer.json",
        {"require": {"php": "~8.1.0||~8.2.0||~8.3.0"}, "replace": {}},
    )
    await db_session.commit()

    async for _event in scan_repository_events(repo_root, db_session):
        pass

    module_a = await db_session.scalar(
        select(Module).where(Module.repo_root == repo_root, Module.name == "Vendor_ConflictA")
    )
    module_b = await db_session.scalar(
        select(Module).where(Module.repo_root == repo_root, Module.name == "Vendor_ConflictB")
    )
    assert module_a is not None
    assert module_b is not None

    check_types_a = {
        f.check_type
        for f in (
            await db_session.scalars(
                select(ModuleQualityFinding).where(ModuleQualityFinding.module_id == module_a.id)
            )
        ).all()
    }
    check_types_b = {
        f.check_type
        for f in (
            await db_session.scalars(
                select(ModuleQualityFinding).where(ModuleQualityFinding.module_id == module_b.id)
            )
        ).all()
    }

    missing_from_a = _FLEET_WIDE_CHECK_TYPES - check_types_a
    missing_from_b = _FLEET_WIDE_CHECK_TYPES - check_types_b
    assert not missing_from_a, f"Vendor_ConflictA missing: {missing_from_a}"
    assert not missing_from_b, f"Vendor_ConflictB missing: {missing_from_b}"

    # Single-module checks, ConflictA only.
    assert "missing_acl" in check_types_a
    assert "security_advisory" in check_types_a
    assert "abandoned_dependency" in check_types_a
    assert "outdated_dependency" in check_types_a

    # Vendor_QualityChecks: the parser/cache-backed checks provable without
    # the real php-analyzer sidecar (hardcoded_secret, deprecated_annotation,
    # license_risk, magento_php_incompatible). The five static-analysis
    # checks and phpunit_failure (in the separate Vendor_PhpunitSample
    # module) need the real sidecar container and are verified separately,
    # directly against the real docker-compose stack. This module briefly
    # lived under an "Acme_" namespace as a workaround for a real
    # php-analyzer bug (phpmd/phpcs's exclude/ignore flags matched "vendor"
    # case-insensitively against a literal "Vendor" path segment, not just
    # a real nested vendor/ dir) -- fixed in php-analyzer/public/index.php,
    # so it's back to "Vendor_" like its siblings, which also makes it a
    # real regression test for that fix (it would go quiet again if the
    # anchoring regressed).
    module_c = await db_session.scalar(
        select(Module).where(Module.repo_root == repo_root, Module.name == "Vendor_QualityChecks")
    )
    assert module_c is not None
    check_types_c = {
        f.check_type
        for f in (
            await db_session.scalars(
                select(ModuleQualityFinding).where(ModuleQualityFinding.module_id == module_c.id)
            )
        ).all()
    }
    for expected in ("hardcoded_secret", "deprecated_annotation", "license_risk", "magento_php_incompatible"):
        assert expected in check_types_c, f"Vendor_QualityChecks missing: {expected}"

    # Phase 34: only the module that really leaves a dependency undeclared.
    undeclared = (
        await db_session.execute(
            select(Module.name, ModuleQualityFinding.file_path)
            .join(ModuleQualityFinding, ModuleQualityFinding.module_id == Module.id)
            .where(Module.repo_root == repo_root, ModuleQualityFinding.check_type == "undeclared_dependency")
        )
    ).all()
    assert [tuple(row) for row in undeclared] == [("Vendor_UndeclaredDep", "Model/SaveHandler.php")]


@pytest.mark.asyncio
async def test_a_scan_that_ends_early_keeps_the_conflicts(tmp_path, db_session, monkeypatch):
    """Closing the browser tab ends the scan before the conflicts are computed again."""
    replaced = set()

    async def spy(session, root, check_type, findings):
        replaced.add(check_type)
        await _persist_conflict_findings(session, root, check_type, findings)

    monkeypatch.setattr(orchestrator, "_persist_conflict_findings", spy)
    store = tmp_path / "store"
    shutil.copytree(CONFLICT_STORE_PATH, store)

    async def conflicts() -> list[tuple[int, str, str]]:
        rows = await db_session.execute(
            select(ModuleQualityFinding.module_id, ModuleQualityFinding.check_type, ModuleQualityFinding.message)
            .join(Module)
            .where(Module.repo_root == str(store), ModuleQualityFinding.check_type.in_(replaced))
        )
        return sorted(rows.tuples().all())

    async for _event in scan_repository_events(str(store), db_session):
        pass
    before = await conflicts()
    assert {check_type for _, check_type, _ in before} >= _FLEET_WIDE_CHECK_TYPES
    # A check missing from the list would lose its findings again.
    assert replaced == set(_CROSS_MODULE_CHECK_TYPES)

    # One module changed, the others not: their findings are replaced differently.
    module_xml = store / "app/code/Vendor/ConflictA/etc/module.xml"
    module_xml.write_text(module_xml.read_text() + "<!-- changed -->")
    events = scan_repository_events(str(store), db_session)
    async for event in events:
        if event["event"] == "module" and event["index"] == event["total"]:
            break
    await events.aclose()

    assert await conflicts() == before
