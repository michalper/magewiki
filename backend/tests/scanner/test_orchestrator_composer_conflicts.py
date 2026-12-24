import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import Module, ModuleQualityFinding
from app.scanner.orchestrator import scan_repository, scan_repository_events


def _write_module(module_dir: Path, name: str, requirements: dict[str, str]) -> None:
    (module_dir / "etc").mkdir(parents=True)
    (module_dir / "etc" / "module.xml").write_text(
        f'<?xml version="1.0"?><config><module name="{name}" /></config>', encoding="utf-8"
    )
    (module_dir / "composer.json").write_text(json.dumps({"require": requirements}), encoding="utf-8")


@pytest.mark.asyncio
async def test_scan_flags_a_cross_module_composer_version_conflict(tmp_path: Path, db_session):
    repo_root = tmp_path / "repo"

    _write_module(
        repo_root / "app" / "code" / "Vendor" / "A", "Vendor_A", {"guzzlehttp/guzzle": "^6.0"}
    )
    _write_module(
        repo_root / "app" / "code" / "Vendor" / "B", "Vendor_B", {"guzzlehttp/guzzle": "^7.0"}
    )

    events = [event async for event in scan_repository_events(str(repo_root), db_session)]
    done = next(e for e in events if e["event"] == "done")
    assert done["result"].modules_created == 2

    module_a = await db_session.scalar(
        select(Module).where(Module.repo_root == str(repo_root), Module.name == "Vendor_A")
    )
    module_b = await db_session.scalar(
        select(Module).where(Module.repo_root == str(repo_root), Module.name == "Vendor_B")
    )

    findings_a = (
        await db_session.scalars(
            select(ModuleQualityFinding).where(
                ModuleQualityFinding.module_id == module_a.id,
                ModuleQualityFinding.check_type == "composer_conflict",
            )
        )
    ).all()
    findings_b = (
        await db_session.scalars(
            select(ModuleQualityFinding).where(
                ModuleQualityFinding.module_id == module_b.id,
                ModuleQualityFinding.check_type == "composer_conflict",
            )
        )
    ).all()

    assert len(findings_a) == 1
    assert len(findings_b) == 1
    assert "guzzlehttp/guzzle" in findings_a[0].message
    assert "^6.0" in findings_a[0].message
    assert "^7.0" in findings_a[0].message
    assert findings_a[0].severity == "warning"


@pytest.mark.asyncio
async def test_scan_does_not_flag_overlapping_composer_requirements(tmp_path: Path, db_session):
    repo_root = tmp_path / "repo"

    _write_module(
        repo_root / "app" / "code" / "Vendor" / "A", "Vendor_A", {"guzzlehttp/guzzle": ">=6.0,<8.0"}
    )
    _write_module(
        repo_root / "app" / "code" / "Vendor" / "B", "Vendor_B", {"guzzlehttp/guzzle": ">=7.0,<9.0"}
    )

    async for _event in scan_repository_events(str(repo_root), db_session):
        pass

    findings = (
        await db_session.scalars(
            select(ModuleQualityFinding)
            .join(Module, Module.id == ModuleQualityFinding.module_id)
            .where(ModuleQualityFinding.check_type == "composer_conflict", Module.repo_root == str(repo_root))
        )
    ).all()
    assert findings == []


@pytest.mark.asyncio
async def test_scan_does_not_flag_packages_needed_only_for_development(tmp_path: Path, db_session):
    for name, version in (("A", "^9.0"), ("B", "^12.0")):
        module_dir = tmp_path / "app" / "code" / "Vendor" / name
        _write_module(module_dir, f"Vendor_{name}", {"php": ">=8.1"})
        (module_dir / "composer.json").write_text(json.dumps({"require-dev": {"phpunit/phpunit": version}}))
    await scan_repository(str(tmp_path), db_session)

    findings = await db_session.scalars(
        select(ModuleQualityFinding)
        .join(Module, Module.id == ModuleQualityFinding.module_id)
        .where(ModuleQualityFinding.check_type == "composer_conflict", Module.repo_root == str(tmp_path))
    )
    assert findings.all() == []
