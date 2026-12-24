import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models import (
    AclResource,
    AnalysisCache,
    Module,
    ModuleCacheType,
    ModuleDocument,
    ModuleExtensionAttribute,
    ModuleIndexer,
    ModuleLayoutOp,
    ModuleMenuItem,
    ModuleMview,
    ModuleRoute,
    ModuleWidget,
)
from app.scanner.orchestrator import ScanAlreadyInProgressError


async def _make_module(session, suffix: str) -> Module:
    module = Module(
        repo_root=f"/tmp/module-detail-test-{suffix}",
        name=f"ModuleDetailTest_{suffix}",
        path=".",
        source_type="standalone",
        state="up_to_date",
        current_hash=f"hash-{suffix}",
        last_scanned_at=datetime.now(UTC),
    )
    session.add(module)
    await session.flush()
    return module


@pytest.mark.asyncio
async def test_get_module_returns_404_for_a_nonexistent_id():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/modules/999999999")

    assert response.status_code == 404
    assert response.json()["detail"] == "module not found"


@pytest.mark.asyncio
async def test_get_module_readme_returns_404_for_a_nonexistent_id():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/modules/999999999/readme")

    assert response.status_code == 404
    assert response.json()["detail"] == "module not found"


@pytest.mark.asyncio
async def test_get_module_readme_returns_404_when_not_yet_analyzed(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_module(db_session, suffix)
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(f"/modules/{module.id}/readme")

    assert response.status_code == 404
    assert response.json()["detail"] == "module has not been analyzed yet"


@pytest.mark.asyncio
async def test_get_module_readme_renders_markdown_from_the_stored_doc(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_module(db_session, suffix)

    cache = AnalysisCache(
        content_hash=module.current_hash,
        model="anthropic/claude-haiku-5-5",
        prompt_version="module_synthesis_v1",
        kind="module_synthesis",
        response={},
        tokens_in=100,
        tokens_out=50,
        cost_usd=Decimal("0.001"),
    )
    db_session.add(cache)
    await db_session.flush()

    doc = ModuleDocument(
        module_id=module.id,
        content_hash=module.current_hash,
        model="anthropic/claude-haiku-5-5",
        prompt_version="module_synthesis_v1",
        cache_id=cache.id,
        doc={
            "summary": "A test module.",
            "description": "Does testing things.",
            "features": [],
            "integrations": [],
            "tags": [],
            "config_options": [],
            "risks": [],
            "confidence": 0.9,
            "pm_text": "Business summary.",
            "dev_text": "Technical summary.",
            "rejected_tags": [],
        },
    )
    db_session.add(doc)
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(f"/modules/{module.id}/readme")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    assert f"# {module.name}" in response.text
    assert "A test module." in response.text
    assert "Business summary." in response.text


@pytest.mark.asyncio
async def test_get_module_includes_the_phase_19_20_22_23_25_fact_types(db_session):
    # acl_resources/indexers/mviews/routes/widgets/menu_items/cache_types are
    # parsed and persisted purely for fleet-wide conflict detection (Phases
    # 19/20/22/23/25) -- this confirms they also reach ModuleDetail, the gap
    # Phase 26 closes.
    suffix = uuid.uuid4().hex[:8]
    module = await _make_module(db_session, suffix)
    db_session.add_all(
        [
            AclResource(module_id=module.id, resource_id="Vendor_Module::sample", title="Sample", parent_id=None),
            ModuleIndexer(module_id=module.id, indexer_id="vendor_module_indexer", view_id="vendor_module_view", class_name="Vendor\\Module\\Indexer"),
            ModuleMview(module_id=module.id, view_id="vendor_module_view", class_name="Vendor\\Module\\Indexer", group_name="indexer"),
            ModuleRoute(module_id=module.id, area="frontend", route_id="vendor_module", front_name="vendormodule"),
            ModuleWidget(module_id=module.id, widget_id="vendor_module_widget", class_name="Vendor\\Module\\Widget"),
            ModuleMenuItem(module_id=module.id, menu_item_id="vendor_module_menu", title="Sample Menu"),
            ModuleCacheType(module_id=module.id, cache_type_id="vendor_module_cache", instance="Vendor\\Module\\Cache"),
        ]
    )
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(f"/modules/{module.id}")

    assert response.status_code == 200
    detail = response.json()
    assert detail["acl_resources"] == [{"resource_id": "Vendor_Module::sample", "title": "Sample", "parent_id": None}]
    assert detail["indexers"] == [
        {"indexer_id": "vendor_module_indexer", "view_id": "vendor_module_view", "class_name": "Vendor\\Module\\Indexer"}
    ]
    assert detail["mviews"] == [
        {"view_id": "vendor_module_view", "class_name": "Vendor\\Module\\Indexer", "group_name": "indexer"}
    ]
    assert detail["routes"] == [{"area": "frontend", "route_id": "vendor_module", "front_name": "vendormodule"}]
    assert detail["widgets"] == [{"widget_id": "vendor_module_widget", "class_name": "Vendor\\Module\\Widget"}]
    assert detail["menu_items"] == [{"menu_item_id": "vendor_module_menu", "title": "Sample Menu"}]
    assert detail["cache_types"] == [{"cache_type_id": "vendor_module_cache", "instance": "Vendor\\Module\\Cache"}]


@pytest.mark.asyncio
async def test_get_module_includes_layout_handle_counts_and_layout_changes(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_module(db_session, suffix)

    def op(area: str, handle: str, kind: str, element: str, target: str | None, line: int) -> ModuleLayoutOp:
        return ModuleLayoutOp(
            module_id=module.id,
            area=area,
            handle=handle,
            op=kind,
            element_name=element,
            target=target,
            file_path=f"view/{area}/layout/{handle}.xml",
            line=line,
        )

    db_session.add_all(
        [
            op("frontend", "default", "declare_block", "vendor.banner", "Vendor\\Banner", 3),
            op("frontend", "default", "declare_container", "vendor.wrap", None, 4),
            op("frontend", "default", "reference", "content", None, 5),
            op("frontend", "catalog_product_view", "move", "product.info.sku", "product.info.main", 9),
            op("frontend", "catalog_product_view", "remove", "product.info.price", None, 7),
            op("adminhtml", "default", "remove", "footer", None, 2),
        ]
    )
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(f"/modules/{module.id}")

    assert response.status_code == 200
    detail = response.json()
    assert detail["layout_handles"] == [
        {"area": "adminhtml", "handle": "default", "declares": 0, "references": 0, "removes": 1, "moves": 0},
        {
            "area": "frontend",
            "handle": "catalog_product_view",
            "declares": 0,
            "references": 0,
            "removes": 1,
            "moves": 1,
        },
        {"area": "frontend", "handle": "default", "declares": 2, "references": 1, "removes": 0, "moves": 0},
    ]
    # Only removes and moves, sorted by area, handle, then line.
    assert [(c["area"], c["handle"], c["op"], c["element_name"], c["target"], c["line"]) for c in detail["layout_changes"]] == [
        ("adminhtml", "default", "remove", "footer", None, 2),
        ("frontend", "catalog_product_view", "remove", "product.info.price", None, 7),
        ("frontend", "catalog_product_view", "move", "product.info.sku", "product.info.main", 9),
    ]
    assert detail["layout_changes"][0]["file_path"] == "view/adminhtml/layout/default.xml"


@pytest.mark.asyncio
async def test_get_module_includes_extension_attributes_sorted_by_interface_and_code(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_module(db_session, suffix)
    db_session.add_all(
        [
            ModuleExtensionAttribute(module_id=module.id, for_interface="B\\OrderInterface", code="note", attr_type="int", line=6),
            ModuleExtensionAttribute(module_id=module.id, for_interface="B\\OrderInterface", code="date", attr_type="string", line=5),
            ModuleExtensionAttribute(module_id=module.id, for_interface="A\\ProductInterface", code="badge", attr_type="string[]", line=None),
        ]
    )
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(f"/modules/{module.id}")

    assert response.status_code == 200
    assert response.json()["extension_attributes"] == [
        {"for_interface": "A\\ProductInterface", "code": "badge", "attr_type": "string[]", "line": None},
        {"for_interface": "B\\OrderInterface", "code": "date", "attr_type": "string", "line": 5},
        {"for_interface": "B\\OrderInterface", "code": "note", "attr_type": "int", "line": 6},
    ]


@pytest.mark.asyncio
async def test_scan_returns_409_when_already_in_progress(tmp_path, monkeypatch):
    async def _raise(repo_root, session):
        raise ScanAlreadyInProgressError(f"a scan of {repo_root} is already in progress")
        yield  # pragma: no cover - makes this an async generator function

    monkeypatch.setattr("app.scanner.orchestrator.scan_repository_events", _raise)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/scan", json={"path": str(tmp_path)})

    assert response.status_code == 409
    assert "already in progress" in response.json()["detail"]


@pytest.mark.asyncio
async def test_get_module_says_why_the_analysis_failed_without_the_api_key(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = Module(
        repo_root=f"/tmp/last-error-{suffix}",
        name=f"Vendor_Failed{suffix}",
        path=".",
        source_type="standalone",
        state="failed",
        current_hash="h1",
        last_scanned_at=datetime.now(UTC),
        last_error="Incorrect API key provided: sk-" + "ab12****************cd34. " + "x" * 600,
    )
    db_session.add(module)
    await db_session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        failed = (await client.get(f"/modules/{module.id}")).json()["last_error"]
        # Until a new run ends, the old error stays in the database.
        module.state = "analyzing"
        await db_session.commit()
        running = (await client.get(f"/modules/{module.id}")).json()["last_error"]

    assert failed.startswith("Incorrect API key provided: [API key]. xxx")
    assert len(failed) == 501
    assert running is None
