import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import Module
from app.scanner.orchestrator import scan_repository, scan_repository_events


def _write_module(module_dir: Path, package: str) -> None:
    (module_dir / "etc").mkdir(parents=True)
    (module_dir / "etc" / "module.xml").write_text(
        '<?xml version="1.0"?><config><module name="Vendor_Same" /></config>', encoding="utf-8"
    )
    (module_dir / "composer.json").write_text(json.dumps({"name": package}), encoding="utf-8")


@pytest.mark.asyncio
async def test_the_copy_composer_installed_wins_and_a_rescan_is_free(tmp_path: Path, db_session):
    repo_root = tmp_path / "repo"
    _write_module(repo_root / "vendor" / "a-old" / "same", "a-old/same")
    _write_module(repo_root / "vendor" / "z-new" / "same", "z-new/same")
    (repo_root / "vendor" / "composer").mkdir()
    (repo_root / "vendor" / "composer" / "installed.json").write_text(
        json.dumps({"packages": [{"name": "z-new/same", "version": "1.0.0"}]}), encoding="utf-8"
    )

    events = [event async for event in scan_repository_events(str(repo_root), db_session)]
    result = events[-1]["result"]

    assert (result.modules_created, result.modules_updated) == (1, 0)
    # No PHP sidecar runs next to these tests, which is a warning of its own.
    [warning] = [w for w in result.warnings if not w.startswith("PHP checks")]
    assert "vendor/a-old/same: skipped, Vendor_Same is also in vendor/z-new/same" in warning
    module = await db_session.scalar(select(Module).where(Module.repo_root == str(repo_root)))
    assert module.path == "vendor/z-new/same"
    progress = [e for e in events if e["event"] == "module"]
    assert [e["index"] for e in progress] == [1, 2]
    assert progress[-1]["total"] == 2

    rescan = await scan_repository(str(repo_root), db_session)
    assert rescan.tasks_enqueued == 0


@pytest.mark.asyncio
async def test_without_composer_the_first_path_wins(tmp_path: Path, db_session):
    repo_root = tmp_path / "repo"
    _write_module(repo_root / "vendor" / "vendor" / "same", "vendor/same")
    _write_module(repo_root / "app" / "code" / "Vendor" / "Same", "vendor/same")

    await scan_repository(str(repo_root), db_session)

    module = await db_session.scalar(select(Module).where(Module.repo_root == str(repo_root)))
    assert module.path == "app/code/Vendor/Same"
