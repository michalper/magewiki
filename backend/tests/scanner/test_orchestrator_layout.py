from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import Module, ModuleLayoutOp, ModuleQualityFinding
from app.scanner.orchestrator import scan_repository_events


def _write_module(repo_root: Path, short: str, layout: str | None) -> None:
    module_dir = repo_root / "app" / "code" / "Vendor" / short
    (module_dir / "etc").mkdir(parents=True)
    (module_dir / "etc" / "module.xml").write_text(
        f'<?xml version="1.0"?><config><module name="Vendor_{short}" /></config>', encoding="utf-8"
    )
    if layout is not None:
        layout_dir = module_dir / "view" / "frontend" / "layout"
        layout_dir.mkdir(parents=True, exist_ok=True)
        (layout_dir / "catalog_product_view.xml").write_text(
            f'<?xml version="1.0"?><page><body>{layout}</body></page>', encoding="utf-8"
        )


async def _scan(repo_root: Path, db_session) -> None:
    async for _event in scan_repository_events(str(repo_root), db_session):
        pass


async def _findings(db_session, repo_root: Path) -> list[tuple[str, str]]:
    rows = (
        await db_session.execute(
            select(Module.name, ModuleQualityFinding.check_type)
            .join(Module, Module.id == ModuleQualityFinding.module_id)
            .where(Module.repo_root == str(repo_root), ModuleQualityFinding.check_type.like("layout_%"))
            .order_by(Module.name, ModuleQualityFinding.check_type)
        )
    ).all()
    return [tuple(r) for r in rows]


@pytest.mark.asyncio
async def test_scan_persists_layout_ops_and_flags_layout_conflicts(tmp_path: Path, db_session):
    repo_root = tmp_path / "repo"
    _write_module(
        repo_root,
        "A",
        '<referenceBlock name="product.info.sku" remove="true"/>'
        '<move element="product.info.stock.sku" destination="product.info.main"/>',
    )
    _write_module(
        repo_root,
        "B",
        '<referenceBlock name="product.info.sku"/>'
        '<move element="product.info.stock.sku" destination="product.info.extrahint"/>',
    )

    await _scan(repo_root, db_session)

    module_a = await db_session.scalar(
        select(Module).where(Module.repo_root == str(repo_root), Module.name == "Vendor_A")
    )
    ops = (
        await db_session.scalars(
            select(ModuleLayoutOp).where(ModuleLayoutOp.module_id == module_a.id).order_by(ModuleLayoutOp.line)
        )
    ).all()
    assert [(o.op, o.element_name, o.target, o.handle, o.file_path) for o in ops] == [
        ("remove", "product.info.sku", None, "catalog_product_view", "view/frontend/layout/catalog_product_view.xml"),
        (
            "move",
            "product.info.stock.sku",
            "product.info.main",
            "catalog_product_view",
            "view/frontend/layout/catalog_product_view.xml",
        ),
    ]

    assert await _findings(db_session, repo_root) == [
        ("Vendor_A", "layout_move_conflict"),
        ("Vendor_A", "layout_removed_element_used"),
        ("Vendor_B", "layout_move_conflict"),
        ("Vendor_B", "layout_removed_element_used"),
    ]


@pytest.mark.asyncio
async def test_rescan_after_the_conflict_is_fixed_clears_rows_and_findings(tmp_path: Path, db_session):
    repo_root = tmp_path / "repo"
    _write_module(repo_root, "A", '<referenceBlock name="product.info.sku" remove="true"/>')
    _write_module(repo_root, "B", '<referenceBlock name="product.info.sku"/>')
    await _scan(repo_root, db_session)
    assert len(await _findings(db_session, repo_root)) == 2

    # Module A drops its layout file entirely.
    (repo_root / "app" / "code" / "Vendor" / "A" / "view" / "frontend" / "layout" / "catalog_product_view.xml").unlink()
    await _scan(repo_root, db_session)

    assert await _findings(db_session, repo_root) == []
    module_a = await db_session.scalar(
        select(Module).where(Module.repo_root == str(repo_root), Module.name == "Vendor_A")
    )
    remaining = (
        await db_session.scalars(select(ModuleLayoutOp).where(ModuleLayoutOp.module_id == module_a.id))
    ).all()
    assert remaining == []
