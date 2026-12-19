from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import Module, ModuleExtensionAttribute, ModuleQualityFinding
from app.scanner.orchestrator import scan_repository_events

_ORDER = "Magento\\Sales\\Api\\Data\\OrderInterface"


def _write_module(repo_root: Path, short: str, attr_type: str | None) -> Path:
    module_dir = repo_root / "app" / "code" / "Vendor" / short
    (module_dir / "etc").mkdir(parents=True, exist_ok=True)
    (module_dir / "etc" / "module.xml").write_text(
        f'<?xml version="1.0"?><config><module name="Vendor_{short}" /></config>', encoding="utf-8"
    )
    if attr_type is not None:
        (module_dir / "etc" / "extension_attributes.xml").write_text(
            f'<?xml version="1.0"?><config><extension_attributes for="{_ORDER}">'
            f'<attribute code="delivery_date" type="{attr_type}"/></extension_attributes></config>',
            encoding="utf-8",
        )
    return module_dir


async def _scan(repo_root: Path, db_session) -> None:
    async for _event in scan_repository_events(str(repo_root), db_session):
        pass


async def _conflict_modules(db_session, repo_root: Path) -> list[str]:
    return list(
        (
            await db_session.scalars(
                select(Module.name)
                .join(ModuleQualityFinding, ModuleQualityFinding.module_id == Module.id)
                .where(
                    Module.repo_root == str(repo_root),
                    ModuleQualityFinding.check_type == "extension_attribute_type_conflict",
                )
                .order_by(Module.name)
            )
        ).all()
    )


@pytest.mark.asyncio
async def test_scan_persists_attributes_flags_a_type_conflict_and_clears_it_on_rescan(tmp_path: Path, db_session):
    repo_root = tmp_path / "repo"
    _write_module(repo_root, "A", "string")
    module_b_dir = _write_module(repo_root, "B", "int")

    await _scan(repo_root, db_session)

    module_a = await db_session.scalar(
        select(Module).where(Module.repo_root == str(repo_root), Module.name == "Vendor_A")
    )
    rows = (
        await db_session.scalars(
            select(ModuleExtensionAttribute).where(ModuleExtensionAttribute.module_id == module_a.id)
        )
    ).all()
    assert [(r.for_interface, r.code, r.attr_type, r.line) for r in rows] == [
        (_ORDER, "delivery_date", "string", 1)
    ]
    assert await _conflict_modules(db_session, repo_root) == ["Vendor_A", "Vendor_B"]

    # Module B stops declaring the attribute.
    (module_b_dir / "etc" / "extension_attributes.xml").unlink()
    await _scan(repo_root, db_session)

    assert await _conflict_modules(db_session, repo_root) == []
    module_b = await db_session.scalar(
        select(Module).where(Module.repo_root == str(repo_root), Module.name == "Vendor_B")
    )
    remaining = (
        await db_session.scalars(
            select(ModuleExtensionAttribute).where(ModuleExtensionAttribute.module_id == module_b.id)
        )
    ).all()
    assert remaining == []
