from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import Module, ModuleQualityFinding
from app.scanner.orchestrator import scan_repository


@pytest.mark.asyncio
async def test_a_switched_off_module_takes_no_part_in_conflicts_until_it_is_enabled(tmp_path: Path, db_session):
    for name in ("One", "Two"):
        etc = tmp_path / "app" / "code" / "Acme" / name / "etc"
        etc.mkdir(parents=True)
        (etc / "module.xml").write_text(f'<config><module name="Acme_{name}"/></config>')
        (etc / "di.xml").write_text(f'<config><preference for="Some\\Api" type="Acme\\{name}\\Impl"/></config>')
    config = tmp_path / "app" / "etc" / "config.php"
    config.parent.mkdir()

    async def _scan(two_enabled: int) -> list[str]:
        config.write_text(f"<?php return ['modules' => ['Acme_One' => 1, 'Acme_Two' => {two_enabled}]];")
        await scan_repository(str(tmp_path), db_session)
        names = await db_session.scalars(
            select(Module.name)
            .join(ModuleQualityFinding, ModuleQualityFinding.module_id == Module.id)
            .where(
                Module.repo_root == str(tmp_path.resolve()),
                ModuleQualityFinding.check_type == "preference_conflict",
            )
            .order_by(Module.name)
        )
        return list(names)

    assert await _scan(two_enabled=1) == ["Acme_One", "Acme_Two"]
    assert await _scan(two_enabled=0) == []
    assert await _scan(two_enabled=1) == ["Acme_One", "Acme_Two"]
