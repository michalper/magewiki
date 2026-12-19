"""Two scanned stores often contain a module of the same name (Magento_Catalog,
the same vendor module). A module.xml dependency, di.xml preference or plugin
only relates modules within one store, so another store's module with the same
name or class must never count as a dependent, a graph edge, or a reason not
to deprecate."""

import uuid
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.agent.tools import get_dependencies
from app.main import app
from app.models import DiPlugin, Module, ModuleDependency, PhpClass
from app.search.cleanup_candidates import find_orphaned_disabled_modules
from app.search.removal_impact import get_removal_impact


async def _module(session, repo_root: str, name: str, *, enabled: bool = True) -> Module:
    module = Module(
        repo_root=repo_root,
        name=name,
        path=".",
        source_type="standalone",
        state="up_to_date",
        enabled=enabled,
        current_hash="h",
        last_scanned_at=datetime.now(UTC),
    )
    session.add(module)
    await session.flush()
    return module


@pytest.fixture
async def two_stores(db_session):
    """Store A: a disabled Target nothing in A references. Store B: a Target of
    the same name (same class) that B's Dependent depends on and plugs into."""
    suffix = uuid.uuid4().hex[:8]
    target_name = f"Vendor_Target{suffix}"
    target_fqcn = f"Vendor\\Target{suffix}\\Model\\Thing"
    target_a = await _module(db_session, f"/tmp/store-a-{suffix}", target_name, enabled=False)
    target_b = await _module(db_session, f"/tmp/store-b-{suffix}", target_name)
    dependent_b = await _module(db_session, f"/tmp/store-b-{suffix}", f"Vendor_Dependent{suffix}")
    for target in (target_a, target_b):
        db_session.add(
            PhpClass(module_id=target.id, fqcn=target_fqcn, class_name="Thing", kind="class", file_path="Model/Thing.php")
        )
    db_session.add(ModuleDependency(module_id=dependent_b.id, depends_on_name=target_name))
    db_session.add(
        DiPlugin(module_id=dependent_b.id, intercepted_type=target_fqcn, plugin_name="p", plugin_class="Vendor\\P")
    )
    await db_session.commit()
    yield target_a, target_b, dependent_b
    await db_session.execute(delete(Module).where(Module.id.in_([target_a.id, target_b.id, dependent_b.id])))
    await db_session.commit()


@pytest.mark.asyncio
async def test_removal_impact_ignores_another_stores_dependents(db_session, two_stores):
    target_a, target_b, dependent_b = two_stores
    assert (await get_removal_impact(db_session, target_a)).entries == []
    assert {e.module_id for e in (await get_removal_impact(db_session, target_b)).entries} == {dependent_b.id}


@pytest.mark.asyncio
async def test_used_by_ignores_another_stores_dependents(db_session, two_stores):
    target_a, target_b, dependent_b = two_stores
    assert (await get_dependencies(db_session, module_id=target_a.id))["used_by"] == []
    assert (await get_dependencies(db_session, module_id=target_b.id))["used_by"] == [dependent_b.name]


@pytest.mark.asyncio
async def test_cleanup_offers_a_module_only_another_store_references(db_session, two_stores):
    target_a, _target_b, _dependent_b = two_stores
    candidates = await find_orphaned_disabled_modules(db_session, limit=5000)
    assert target_a.id in {c.module_id for c in candidates}


@pytest.mark.asyncio
async def test_graph_has_no_edges_into_another_store(two_stores):
    target_a, target_b, dependent_b = two_stores
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        graph_a = (await client.get(f"/modules/{target_a.id}/graph")).json()
        graph_b = (await client.get(f"/modules/{target_b.id}/graph")).json()
        graph_dependent = (await client.get(f"/modules/{dependent_b.id}/graph")).json()
    assert graph_a["edges"] == []
    assert len(graph_b["edges"]) == 2  # Dependent depends on it and plugs into it
    labels = {n["label"] for n in graph_dependent["nodes"]}
    node_ids_for_target = [n["id"] for n in graph_dependent["nodes"] if n["label"] == target_b.name]
    assert labels == {dependent_b.name, target_b.name}
    assert node_ids_for_target == [f"module:{target_b.id}"]
