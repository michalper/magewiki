import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import delete, update

from app.agent.tools import (
    _IDENTIFIER_MATCH_LIMIT,
    find_by_class,
    find_by_event,
    find_by_fact,
    find_duplicate_module_pairs,
    find_module_version_drift,
    find_similar_modules,
    get_dependencies,
    get_module,
    get_module_dependency_graph,
    get_module_findings,
    get_module_history,
    get_removal_impact,
    list_modules,
    read_file,
    recommend_module_cleanup,
    search_modules,
)
from app.analyzer.prompts import MODULE_SYNTHESIS_PROMPT_VERSION
from app.models import (
    AnalysisCache,
    Chunk,
    ConfigField,
    CronJob,
    DbTable,
    EventObserver,
    Module,
    ModuleDependency,
    ModuleDocument,
    ModuleExtensionAttribute,
    ModuleHistorySnapshot,
    ModuleLayoutOp,
    ModuleQualityFinding,
    PhpClass,
    WebapiRoute,
)
from tests.conftest import scan_demo_store


def _order_by_top_level_keys(statement: str) -> list[str]:
    """The real ORDER BY sort keys, as top-level comma-separated terms, not a
    plain substring search -- see modules.py's own test of this same thing
    for why a naive `"modules.id" in ...` check is a false positive.
    """
    order_by_clause = re.split(r"\bLIMIT\b", statement.split("ORDER BY", 1)[1])[0]
    keys, depth, current = [], 0, ""
    for char in order_by_clause:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if char == "," and depth == 0:
            keys.append(current.strip())
            current = ""
        else:
            current += char
    keys.append(current.strip())
    return keys


def _vector(active: dict[int, float]) -> list[float]:
    v = [0.0] * 1536
    for i, val in active.items():
        v[i] = val
    return v


async def _make_bare_module(session, suffix: str, name: str | None = None, repo_root: str | None = None) -> Module:
    module = Module(
        repo_root=repo_root or f"/tmp/agent-tools-test-{suffix[:8]}",  # one store per test by default
        name=name or f"AgentToolsTestModule_{suffix}",
        path=".",
        source_type="standalone",
        state="up_to_date",
        enabled=True,
        current_hash=f"hash-{suffix}",
        last_scanned_at=datetime.now(UTC),
    )
    session.add(module)
    await session.flush()
    return module


@pytest.mark.asyncio
async def test_search_modules_wraps_hybrid_search(db_session, monkeypatch):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_bare_module(db_session, suffix)
    chunk = Chunk(
        module_id=module.id,
        chunk_type="file",
        relative_path="checkout.php",
        content_hash=f"chunk-{suffix}",
        text=f"blocks checkout when over credit limit {suffix}",
        embedding=_vector({0: 1.0}),
    )
    db_session.add(chunk)
    await db_session.commit()

    async def _fake_embed(q, **kwargs):
        return _vector({0: 1.0})

    monkeypatch.setattr("app.search.hybrid.embed_query_text", _fake_embed)

    result = await search_modules(db_session, query=f"credit limit {suffix}", limit=50)
    result_ids = {r["module_id"] for r in result["results"]}
    assert module.id in result_ids

    # Per-signal rank detail (retrieval-debugging) must survive the hybrid_search
    # -> tool-output boundary, not just the raw fused score.
    our_result = next(r for r in result["results"] if r["module_id"] == module.id)
    assert our_result["semantic_rank"] == 1
    assert "keyword_rank" in our_result
    assert "identifier_rank" in our_result

    await db_session.execute(delete(Module).where(Module.id == module.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_search_modules_reranks_when_enabled(db_session, monkeypatch):
    from app.config import settings
    from app.search.hybrid import SearchResult

    monkeypatch.setattr(settings, "rerank_enabled", True)

    candidates = [
        SearchResult(chunk_id=1, chunk_type="file", module_id=10, module_name="A", relative_path="a.php", text="a", score=0.9),
        SearchResult(chunk_id=2, chunk_type="file", module_id=20, module_name="B", relative_path="b.php", text="b", score=0.5),
    ]
    hybrid_calls: list[int] = []

    async def fake_hybrid_search(session, query, limit=10, **kwargs):
        hybrid_calls.append(limit)
        return candidates

    rerank_calls: list[list[int]] = []

    async def fake_rerank(session, query, results, *, top_k):
        rerank_calls.append([r.chunk_id for r in results])
        return list(reversed(results))[:top_k]  # deterministic, known transform

    monkeypatch.setattr("app.agent.tools.hybrid_search", fake_hybrid_search)
    monkeypatch.setattr("app.agent.tools.rerank_results", fake_rerank)

    result = await search_modules(db_session, query="anything", limit=1)

    # hybrid_search must be asked for more than the final `limit` -- a
    # reranker given only `limit` candidates has nothing left to reorder.
    assert hybrid_calls == [20]
    assert rerank_calls == [[1, 2]]
    # The final result must be the reranker's own output (reversed order,
    # trimmed to top_k), not hybrid_search's untouched top-1.
    assert result["results"] == [
        {
            "module_id": 20, "module_name": "B", "chunk_type": "file", "relative_path": "b.php",
            "text": "b", "score": 0.5, "semantic_rank": None, "keyword_rank": None, "identifier_rank": None,
        }
    ]


@pytest.mark.asyncio
async def test_search_modules_skips_reranking_when_disabled(db_session, monkeypatch):
    from app.config import settings

    suffix = uuid.uuid4().hex[:8]
    module = await _make_bare_module(db_session, suffix)
    chunk = Chunk(
        module_id=module.id, chunk_type="file", relative_path="a.php",
        content_hash=f"chunk-{suffix}", text=f"a match {suffix}", embedding=_vector({0: 1.0}),
    )
    db_session.add(chunk)
    await db_session.commit()

    async def _fake_embed(q, **kwargs):
        return _vector({0: 1.0})

    monkeypatch.setattr("app.search.hybrid.embed_query_text", _fake_embed)
    monkeypatch.setattr(settings, "rerank_enabled", False)

    called = False

    async def fake_rerank(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("rerank_results must not be called when rerank_enabled is False")

    monkeypatch.setattr("app.agent.tools.rerank_results", fake_rerank)

    result = await search_modules(db_session, query=f"match {suffix}", limit=5)

    assert called is False
    assert any(r["module_id"] == module.id for r in result["results"])

    await db_session.execute(delete(Module).where(Module.id == module.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_search_modules_rewrites_query_when_enabled(db_session, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "query_rewrite_enabled", True)
    monkeypatch.setattr(settings, "rerank_enabled", False)

    rewrite_calls: list[str] = []

    async def fake_rewrite(session, query):
        rewrite_calls.append(query)
        return "rewritten query"

    hybrid_calls: list[str] = []

    async def fake_hybrid_search(session, query, limit=10, **kwargs):
        hybrid_calls.append(query)
        return []

    monkeypatch.setattr("app.agent.tools.rewrite_query", fake_rewrite)
    monkeypatch.setattr("app.agent.tools.hybrid_search", fake_hybrid_search)

    await search_modules(db_session, query="original query", limit=5)

    assert rewrite_calls == ["original query"]
    # hybrid_search must receive the rewrite's own output, not the original.
    assert hybrid_calls == ["rewritten query"]


@pytest.mark.asyncio
async def test_search_modules_skips_query_rewriting_when_disabled(db_session, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "query_rewrite_enabled", False)
    monkeypatch.setattr(settings, "rerank_enabled", False)

    called = False

    async def fake_rewrite(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("rewrite_query must not be called when query_rewrite_enabled is False")

    hybrid_calls: list[str] = []

    async def fake_hybrid_search(session, query, limit=10, **kwargs):
        hybrid_calls.append(query)
        return []

    monkeypatch.setattr("app.agent.tools.rewrite_query", fake_rewrite)
    monkeypatch.setattr("app.agent.tools.hybrid_search", fake_hybrid_search)

    await search_modules(db_session, query="original query", limit=5)

    assert called is False
    assert hybrid_calls == ["original query"]


@pytest.mark.asyncio
async def test_get_module_not_found(db_session):
    result = await get_module(db_session, module_id=-1)
    assert result == {"found": False}


@pytest.mark.asyncio
async def test_get_module_unanalyzed_reports_status_and_dependencies(demo_store_path: Path, db_session):
    module = await scan_demo_store(demo_store_path, db_session)

    result = await get_module(db_session, module_id=module.id)

    assert result["found"] is True
    assert result["name"] == "Vendor_Module"
    assert result["analyzed"] is False
    assert result["dependencies"] == ["Magento_Sales"]
    assert result["state"] == module.state
    assert result["last_scanned_at"]


@pytest.mark.asyncio
async def test_get_module_analyzed_includes_doc_fields(demo_store_path: Path, db_session):
    module = await scan_demo_store(demo_store_path, db_session)

    # This fixture's content_hash is deterministic across runs — clear any leftover
    # cache row from a previous run of this same test before inserting a fresh one.
    await db_session.execute(delete(AnalysisCache).where(AnalysisCache.content_hash == module.current_hash))
    await db_session.commit()

    cache = AnalysisCache(
        content_hash=module.current_hash,
        model="seeded",
        prompt_version=MODULE_SYNTHESIS_PROMPT_VERSION,
        kind="module_synthesis",
        response={},
        tokens_in=0,
        tokens_out=0,
        cost_usd=Decimal(0),
    )
    db_session.add(cache)
    await db_session.flush()
    db_session.add(
        ModuleDocument(
            module_id=module.id,
            content_hash=module.current_hash,
            model="seeded",
            prompt_version=MODULE_SYNTHESIS_PROMPT_VERSION,
            cache_id=cache.id,
            doc={
                "summary": "Does things.",
                "description": "Does more things.",
                "features": [],
                "integrations": [],
                "tags": [{"name": "checkout", "source": "ai", "confidence": 0.9}],
                "pm_text": "Business text.",
                "dev_text": "Dev text.",
            },
        )
    )
    await db_session.commit()

    result = await get_module(db_session, module_id=module.id)

    assert result["analyzed"] is True
    assert result["summary"] == "Does things."
    assert result["pm_text"] == "Business text."
    assert result["dev_text"] == "Dev text."
    assert result["tags"] == [{"name": "checkout", "source": "ai", "confidence": 0.9}]


@pytest.mark.asyncio
async def test_get_dependencies_forward(demo_store_path: Path, db_session):
    module = await scan_demo_store(demo_store_path, db_session)

    result = await get_dependencies(db_session, module_id=module.id)

    assert result["found"] is True
    assert result["depends_on"] == ["Magento_Sales"]


@pytest.mark.asyncio
async def test_get_dependencies_used_by(db_session):
    suffix = uuid.uuid4().hex[:8]
    upstream = await _make_bare_module(db_session, f"{suffix}-up", name=f"Upstream_{suffix}")
    downstream = await _make_bare_module(db_session, f"{suffix}-down", name=f"Downstream_{suffix}")
    from app.models import ModuleDependency

    db_session.add(ModuleDependency(module_id=downstream.id, depends_on_name=upstream.name))
    await db_session.commit()

    result = await get_dependencies(db_session, module_id=upstream.id)

    assert result["used_by"] == [downstream.name]

    await db_session.execute(delete(Module).where(Module.id.in_([upstream.id, downstream.id])))
    await db_session.commit()


@pytest.mark.asyncio
async def test_get_dependencies_not_found(db_session):
    result = await get_dependencies(db_session, module_id=999999999)
    assert result == {"found": False}


def _base_dim(suffix: str) -> int:
    # Same per-test-unique-dimension reasoning as
    # tests/search/test_similar_modules.py's own helper: find_similar_modules
    # is fleet-wide and db_session never rolls back between tests, so a
    # fixed dimension would make this test's vectors collide with every
    # other similarity test's in the same pytest run.
    return int(suffix, 16) % 1500


@pytest.mark.asyncio
async def test_find_similar_modules_tool_returns_a_real_match(db_session):
    suffix = uuid.uuid4().hex[:8]
    base = _base_dim(suffix)
    target = await _make_bare_module(db_session, f"{suffix}-target", name=f"Target_{suffix}")
    close = await _make_bare_module(db_session, f"{suffix}-close", name=f"Close_{suffix}")

    db_session.add(
        Chunk(
            module_id=target.id,
            chunk_type="module",
            content_hash=f"module-chunk-{target.id}",
            text="module summary",
            embedding=_vector({base: 1.0}),
        )
    )
    db_session.add(
        Chunk(
            module_id=close.id,
            chunk_type="module",
            content_hash=f"module-chunk-{close.id}",
            text="module summary",
            embedding=_vector({base: 0.99, base + 1: 0.01}),
        )
    )
    await db_session.commit()

    result = await find_similar_modules(db_session, module_id=target.id)

    assert result["found"] is True
    assert result["module_name"] == target.name
    assert [s["module_id"] for s in result["similar"]] == [close.id]
    assert result["similar"][0]["similarity"] > 0.9

    await db_session.execute(delete(Module).where(Module.id.in_([target.id, close.id])))
    await db_session.commit()


@pytest.mark.asyncio
async def test_find_similar_modules_tool_not_found(db_session):
    result = await find_similar_modules(db_session, module_id=999999999)
    assert result == {"found": False}


@pytest.mark.asyncio
async def test_find_similar_modules_tool_empty_when_nothing_close_enough(db_session):
    suffix = uuid.uuid4().hex[:8]
    target = await _make_bare_module(db_session, f"{suffix}-target", name=f"Target_{suffix}")

    result = await find_similar_modules(db_session, module_id=target.id)

    assert result == {"found": True, "module_name": target.name, "similar": []}

    await db_session.execute(delete(Module).where(Module.id == target.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_get_module_dependency_graph_tool_returns_a_real_edge(db_session):
    from app.models import ModuleDependency

    suffix = uuid.uuid4().hex[:8]
    upstream = await _make_bare_module(db_session, f"{suffix}-up", name=f"Upstream_{suffix}")
    downstream = await _make_bare_module(db_session, f"{suffix}-down", name=f"Downstream_{suffix}")
    db_session.add(ModuleDependency(module_id=downstream.id, depends_on_name=upstream.name))
    await db_session.commit()

    result = await get_module_dependency_graph(db_session, module_id=downstream.id)

    assert result["found"] is True
    assert result["center_label"] == downstream.name
    assert len(result["nodes"]) == 2
    assert result["edges"] == [
        {
            "source": f"module:{downstream.id}",
            "target": f"module:{upstream.id}",
            "relation": "depends_on",
        }
    ]
    assert result["truncated"] is False

    await db_session.execute(delete(Module).where(Module.id.in_([upstream.id, downstream.id])))
    await db_session.commit()


@pytest.mark.asyncio
async def test_get_module_dependency_graph_tool_not_found(db_session):
    result = await get_module_dependency_graph(db_session, module_id=999999999)
    assert result == {"found": False}


@pytest.mark.asyncio
async def test_get_removal_impact_tool_returns_a_real_dependent(db_session):
    from app.models import ModuleDependency

    suffix = uuid.uuid4().hex[:8]
    target = await _make_bare_module(db_session, suffix, name=f"RemovalTarget_{suffix}")
    dependent = await _make_bare_module(db_session, f"{suffix}-dep", name=f"RemovalDependent_{suffix}")
    db_session.add(ModuleDependency(module_id=dependent.id, depends_on_name=target.name))
    await db_session.commit()

    result = await get_removal_impact(db_session, module_id=target.id)

    assert result["found"] is True
    assert result["module_name"] == target.name
    assert result["impacted_modules"] == [
        {"module_id": dependent.id, "module_name": dependent.name, "hop": 1, "relation": "depends_on"}
    ]
    assert result["truncated"] is False
    assert result["direct_code_dependents"] == []

    await db_session.execute(delete(Module).where(Module.id.in_([target.id, dependent.id])))
    await db_session.commit()


@pytest.mark.asyncio
async def test_get_removal_impact_tool_lists_direct_code_dependents(db_session):
    suffix = uuid.uuid4().hex[:8]
    target = await _make_bare_module(db_session, suffix, name=f"CodeTarget_{suffix}")
    user = await _make_bare_module(db_session, f"{suffix}-usr", name=f"CodeUser_{suffix}")
    db_session.add_all(
        [
            PhpClass(module_id=target.id, fqcn=f"T{suffix}\\Order", class_name="Order", kind="class", file_path="Order.php"),
            PhpClass(
                module_id=user.id,
                fqcn=f"U{suffix}\\Consumer",
                class_name="Consumer",
                kind="class",
                file_path="Model/Consumer.php",
                constructor_dependencies=[f"T{suffix}\\OrderFactory"],
            ),
        ]
    )
    await db_session.commit()

    result = await get_removal_impact(db_session, module_id=target.id)

    assert result["impacted_modules"] == []
    assert result["direct_code_dependents"] == [
        {
            "module_id": user.id,
            "module_name": user.name,
            "example_class": f"U{suffix}\\Consumer",
            "example_file": "Model/Consumer.php",
            "uses_class": f"T{suffix}\\OrderFactory",
        }
    ]

    await db_session.execute(delete(Module).where(Module.id.in_([target.id, user.id])))
    await db_session.commit()


@pytest.mark.asyncio
async def test_get_removal_impact_tool_not_found(db_session):
    result = await get_removal_impact(db_session, module_id=999999999)
    assert result == {"found": False}


@pytest.mark.asyncio
async def test_find_duplicate_module_pairs_tool_returns_a_real_pair(db_session):
    suffix = uuid.uuid4().hex[:8]
    base = _base_dim(suffix)
    a = await _make_bare_module(db_session, f"{suffix}-a", name=f"DupA_{suffix}")
    b = await _make_bare_module(db_session, f"{suffix}-b", name=f"DupB_{suffix}")

    db_session.add(
        Chunk(
            module_id=a.id,
            chunk_type="module",
            content_hash=f"module-chunk-{a.id}",
            text="module summary",
            embedding=_vector({base: 1.0}),
        )
    )
    db_session.add(
        Chunk(
            module_id=b.id,
            chunk_type="module",
            content_hash=f"module-chunk-{b.id}",
            text="module summary",
            embedding=_vector({base: 0.99, base + 1: 0.01}),
        )
    )
    await db_session.commit()

    result = await find_duplicate_module_pairs(db_session, min_similarity=0.5)

    pair = next(
        p for p in result["pairs"] if {p["module_a_id"], p["module_b_id"]} == {a.id, b.id}
    )
    assert pair["similarity"] > 0.9

    await db_session.execute(delete(Module).where(Module.id.in_([a.id, b.id])))
    await db_session.commit()


@pytest.mark.asyncio
async def test_find_duplicate_module_pairs_tool_empty_when_nothing_close_enough(db_session):
    suffix = uuid.uuid4().hex[:8]
    alone = await _make_bare_module(db_session, f"{suffix}-alone", name=f"Alone_{suffix}")

    result = await find_duplicate_module_pairs(db_session, min_similarity=0.999999)

    assert all(alone.id not in (p["module_a_id"], p["module_b_id"]) for p in result["pairs"])

    await db_session.execute(delete(Module).where(Module.id == alone.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_recommend_module_cleanup_returns_a_merge_candidate_from_a_real_duplicate_pair(db_session):
    suffix = uuid.uuid4().hex[:8]
    base = _base_dim(suffix)
    a = await _make_bare_module(db_session, f"{suffix}-a", name=f"CleanupDupA_{suffix}")
    b = await _make_bare_module(db_session, f"{suffix}-b", name=f"CleanupDupB_{suffix}")
    db_session.add(
        Chunk(
            module_id=a.id, chunk_type="module", content_hash=f"module-chunk-{a.id}", text="s",
            embedding=_vector({base: 1.0}),
        )
    )
    db_session.add(
        Chunk(
            module_id=b.id, chunk_type="module", content_hash=f"module-chunk-{b.id}", text="s",
            embedding=_vector({base: 0.99, base + 1: 0.01}),
        )
    )
    await db_session.commit()

    try:
        result = await recommend_module_cleanup(db_session, min_similarity=0.5)
    finally:
        await db_session.execute(delete(Module).where(Module.id.in_([a.id, b.id])))
        await db_session.commit()

    pair = next(
        p for p in result["merge_candidates"] if {p["module_a_id"], p["module_b_id"]} == {a.id, b.id}
    )
    assert pair["similarity"] > 0.9


@pytest.mark.asyncio
async def test_recommend_module_cleanup_returns_a_deprecation_candidate_with_finding_context(db_session):
    suffix = uuid.uuid4().hex[:8]
    orphan = Module(
        repo_root=f"/tmp/agent-tools-test-{suffix}",
        name=f"CleanupOrphan_{suffix}",
        path=".",
        source_type="standalone",
        state="up_to_date",
        enabled=False,
        current_hash=f"hash-{suffix}",
        last_scanned_at=datetime.now(UTC),
    )
    db_session.add(orphan)
    await db_session.flush()
    db_session.add(
        ModuleQualityFinding(module_id=orphan.id, check_type="hardcoded_secret", severity="blocking", message="m")
    )
    await db_session.commit()

    try:
        result = await recommend_module_cleanup(db_session, limit=500)
    finally:
        await db_session.execute(delete(Module).where(Module.id == orphan.id))
        await db_session.commit()

    entry = next(d for d in result["deprecation_candidates"] if d["module_id"] == orphan.id)
    assert entry["finding_counts"] == {"hardcoded_secret": 1}


@pytest.mark.asyncio
async def test_recommend_module_cleanup_excludes_a_disabled_module_something_still_depends_on(db_session):
    suffix = uuid.uuid4().hex[:8]
    referenced = Module(
        repo_root=f"/tmp/agent-tools-test-{suffix}",
        name=f"CleanupReferenced_{suffix}",
        path=".",
        source_type="standalone",
        state="up_to_date",
        enabled=False,
        current_hash=f"hash-{suffix}",
        last_scanned_at=datetime.now(UTC),
    )
    db_session.add(referenced)
    await db_session.flush()
    dependent = await _make_bare_module(db_session, f"{suffix}-dep", name=f"CleanupDependent_{suffix}")
    db_session.add(ModuleDependency(module_id=dependent.id, depends_on_name=referenced.name))
    await db_session.commit()

    try:
        result = await recommend_module_cleanup(db_session, limit=500)
    finally:
        await db_session.execute(delete(Module).where(Module.id.in_([referenced.id, dependent.id])))
        await db_session.commit()

    assert all(d["module_id"] != referenced.id for d in result["deprecation_candidates"])


@pytest.mark.asyncio
async def test_find_module_version_drift_flags_a_module_with_different_hashes_across_stores(db_session):
    suffix = uuid.uuid4().hex[:8]
    name = f"DriftTool_{suffix}"
    a = Module(
        repo_root=f"/tmp/agent-tools-drift-a-{suffix}",
        name=name,
        path=".",
        source_type="standalone",
        state="up_to_date",
        enabled=True,
        current_hash=f"hash-old-{suffix}",
        setup_version="1.0.0",
        last_scanned_at=datetime.now(UTC),
    )
    b = Module(
        repo_root=f"/tmp/agent-tools-drift-b-{suffix}",
        name=name,
        path=".",
        source_type="standalone",
        state="up_to_date",
        enabled=False,
        current_hash=f"hash-new-{suffix}",
        setup_version="1.1.0",
        last_scanned_at=datetime.now(UTC),
    )
    db_session.add_all([a, b])
    await db_session.commit()

    try:
        result = await find_module_version_drift(db_session, name=name.upper())
        page = await find_module_version_drift(db_session, limit=1)
        b.current_hash = a.current_hash
        await db_session.commit()
        same = await find_module_version_drift(db_session, name=name)
        drifted_only = await find_module_version_drift(db_session, limit=50)
    finally:
        await db_session.execute(delete(Module).where(Module.id.in_([a.id, b.id])))
        await db_session.commit()

    entry = next(m for m in result["modules"] if m["name"] == name)
    assert entry["store_count"] == 2
    assert entry["version_drift"] is True
    assert {s["module_id"] for s in entry["stores"]} == {a.id, b.id}
    assert {s["setup_version"] for s in entry["stores"]} == {"1.0.0", "1.1.0"}
    assert (len(page["modules"]), page["drift_total"]) == (1, drifted_only["drift_total"] + 1)
    # The same everywhere: found by its name, left out of the general list.
    assert [(m["name"], m["version_drift"]) for m in same["modules"]] == [(name, False)]
    assert same["shared_total"] >= same["matching_total"] == 1
    assert all(m["version_drift"] for m in drifted_only["modules"])


@pytest.mark.asyncio
async def test_find_module_version_drift_excludes_a_module_present_in_only_one_store(db_session):
    suffix = uuid.uuid4().hex[:8]
    alone = await _make_bare_module(db_session, f"{suffix}-drift-alone", name=f"DriftAlone_{suffix}")
    await db_session.commit()

    try:
        result = await find_module_version_drift(db_session)
    finally:
        await db_session.execute(delete(Module).where(Module.id == alone.id))
        await db_session.commit()

    assert all(m["name"] != alone.name for m in result["modules"])


@pytest.mark.asyncio
async def test_find_by_event_matches_demo_store_observer(demo_store_path: Path, db_session):
    module = await scan_demo_store(demo_store_path, db_session)

    result = await find_by_event(db_session, event_name="sales_order_place_after")

    matches = [r for r in result["results"] if r["module_id"] == module.id]
    assert len(matches) == 1
    assert matches[0]["observer_class"] == "Vendor\\Module\\Observer\\SampleOrderObserver"


@pytest.mark.asyncio
async def test_find_by_class_covers_preference_and_plugin(demo_store_path: Path, db_session):
    module = await scan_demo_store(demo_store_path, db_session)

    plugin_result = await find_by_class(db_session, identifier="Address\\Total\\Collector")
    assert any(p["module_id"] == module.id for p in plugin_result["plugins_targeting_it"])

    override_result = await find_by_class(db_session, identifier="SampleInterface")
    assert any(p["module_id"] == module.id for p in override_result["overridden_by"])

    defined_result = await find_by_class(db_session, identifier="SampleCheckoutPlugin")
    assert any(c["module_id"] == module.id for c in defined_result["defined_in"])


@pytest.mark.asyncio
async def test_find_by_event_caps_a_broad_match_instead_of_returning_everything(db_session):
    """Regression test: event_name is matched with an unanchored ILIKE
    %...%, so a generic substring like "save" can match fleet-wide. Without a
    LIMIT, the full match set gets JSON-serialized into the tool result and
    stays in the chat history for the rest of that turn, inflating every
    later LLM call's prompt size and cost (see app/agent/loop.py)."""
    suffix = uuid.uuid4().hex[:8]
    module = await _make_bare_module(db_session, suffix)
    for i in range(_IDENTIFIER_MATCH_LIMIT + 10):
        db_session.add(
            EventObserver(
                module_id=module.id,
                event_name=f"save_event_{suffix}_{i:03d}",
                observer_name=f"observer_{i}",
                observer_class=f"Vendor\\Module\\Observer\\O{i}",
                disabled=False,
            )
        )
    await db_session.commit()

    result = await find_by_event(db_session, event_name=f"save_event_{suffix}")

    assert len(result["results"]) == _IDENTIFIER_MATCH_LIMIT
    # Without this flag the agent can't tell a clipped list from a genuinely
    # exhaustive one and could confidently report "these are all the observers".
    assert result["truncated"] is True

    await db_session.execute(delete(Module).where(Module.id == module.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_find_by_event_reports_not_truncated_when_everything_fits(db_session):
    module = await _make_bare_module(db_session, uuid.uuid4().hex[:8])

    result = await find_by_event(db_session, event_name=module.name)  # matches nothing -> 0 rows, not truncated

    assert result["results"] == []
    assert result["truncated"] is False

    await db_session.execute(delete(Module).where(Module.id == module.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_find_by_class_caps_a_broad_match_instead_of_returning_everything(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_bare_module(db_session, suffix)
    for i in range(_IDENTIFIER_MATCH_LIMIT + 10):
        db_session.add(
            PhpClass(
                module_id=module.id,
                fqcn=f"Vendor\\Module\\{suffix}\\Address{i:03d}",
                class_name=f"Address{i:03d}",
                kind="class",
                file_path=f"Model/Address{i:03d}.php",
            )
        )
    await db_session.commit()

    result = await find_by_class(db_session, identifier=f"{suffix}\\Address")

    assert len(result["defined_in"]) == _IDENTIFIER_MATCH_LIMIT
    assert result["defined_in_truncated"] is True
    # The other three relations genuinely have zero matches here -- must stay False.
    assert result["overridden_by_truncated"] is False
    assert result["plugins_targeting_it_truncated"] is False
    assert result["is_a_plugin_for_truncated"] is False
    assert result["injected_by_truncated"] is False

    await db_session.execute(delete(Module).where(Module.id == module.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_find_by_class_lists_classes_that_inject_it(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_bare_module(db_session, suffix)
    target = f"Vendor\\Target{suffix}\\Api\\OrderRepositoryInterface"
    for i in range(_IDENTIFIER_MATCH_LIMIT + 1):
        db_session.add(
            PhpClass(
                module_id=module.id,
                fqcn=f"Vendor\\User{suffix}\\Consumer{i:03d}",
                class_name=f"Consumer{i:03d}",
                kind="class",
                file_path=f"Model/Consumer{i:03d}.php",
                constructor_dependencies=["Magento\\Framework\\Registry", target if i % 2 else target + "Factory"],
            )
        )
    db_session.add(
        PhpClass(
            module_id=module.id,
            fqcn=f"Vendor\\User{suffix}\\Unrelated",
            class_name="Unrelated",
            kind="class",
            file_path="Model/Unrelated.php",
            constructor_dependencies=["Magento\\Framework\\Registry"],
        )
    )
    await db_session.commit()

    result = await find_by_class(db_session, identifier=f"target{suffix}\\Api\\OrderRepository")

    assert len(result["injected_by"]) == _IDENTIFIER_MATCH_LIMIT
    assert result["injected_by_truncated"] is True
    assert result["injected_by"][0] == {
        "module_id": module.id,
        "module_name": module.name,
        "fqcn": f"Vendor\\User{suffix}\\Consumer000",
        "file_path": "Model/Consumer000.php",
        "injects": [target + "Factory"],
    }
    assert result["injected_by"][1]["injects"] == [target]

    await db_session.execute(delete(Module).where(Module.id == module.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_read_file_not_found_without_a_chunk(demo_store_path: Path, db_session):
    module = await scan_demo_store(demo_store_path, db_session)

    result = await read_file(db_session, module_id=module.id, relative_path="etc/module.xml")

    assert result == {"found": False}


@pytest.mark.asyncio
async def test_read_file_returns_stored_chunk_text(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_bare_module(db_session, suffix)
    chunk = Chunk(
        module_id=module.id,
        chunk_type="file",
        relative_path="Plugin/SampleCheckoutPlugin.php",
        content_hash=f"chunk-{suffix}",
        text="Blocks checkout over the credit limit.",
        embedding=_vector({}),
    )
    db_session.add(chunk)
    await db_session.commit()

    result = await read_file(db_session, module_id=module.id, relative_path="Plugin/SampleCheckoutPlugin.php")

    assert result["found"] is True
    assert result["module_name"] == module.name
    assert result["chunks"] == [{"chunk_type": "file", "text": "Blocks checkout over the credit limit."}]

    await db_session.execute(delete(Module).where(Module.id == module.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_list_modules_filters_by_status_and_tags(db_session):
    suffix = uuid.uuid4().hex[:8]
    tagged = await _make_bare_module(db_session, f"{suffix}-tagged", name=f"Tagged_{suffix}")
    untagged = await _make_bare_module(db_session, f"{suffix}-untagged", name=f"Untagged_{suffix}")

    cache = AnalysisCache(
        content_hash=f"doc-{suffix}",
        model="seeded",
        prompt_version=MODULE_SYNTHESIS_PROMPT_VERSION,
        kind="module_synthesis",
        response={},
        tokens_in=0,
        tokens_out=0,
        cost_usd=Decimal(0),
    )
    db_session.add(cache)
    await db_session.flush()
    db_session.add(
        ModuleDocument(
            module_id=tagged.id,
            content_hash=f"doc-{suffix}",
            model="seeded",
            prompt_version=MODULE_SYNTHESIS_PROMPT_VERSION,
            cache_id=cache.id,
            doc={"tags": [{"name": "payments", "source": "ai", "confidence": 0.9}], "integrations": []},
        )
    )
    await db_session.commit()

    result = await list_modules(db_session, tags=["payments"], status="up_to_date")

    names = {m["name"] for m in result["modules"]}
    assert tagged.name in names
    assert untagged.name not in names

    await db_session.execute(delete(Module).where(Module.id.in_([tagged.id, untagged.id])))
    await db_session.commit()


@pytest.mark.asyncio
async def test_list_modules_order_by_includes_module_id_tiebreaker(db_session):
    """White-box regression test, same reasoning as modules.py's own version
    of this test (see its docstring): a tiny, unmodified table doesn't
    reliably show order *instability* without a tiebreaker (confirmed by
    hand), so this asserts on the real executed SQL's ORDER BY clause instead
    of trying to observe a skipped/duplicated row.
    """
    from sqlalchemy import event

    from app.db import engine as db_engine

    captured: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        if "FROM modules" in statement and "ORDER BY" in statement:
            captured.append(statement)

    event.listen(db_engine.sync_engine, "before_cursor_execute", _capture)
    try:
        await list_modules(db_session, limit=1, offset=0)
    finally:
        event.remove(db_engine.sync_engine, "before_cursor_execute", _capture)

    assert captured, "expected a SELECT ... FROM modules ... ORDER BY statement to run"
    assert _order_by_top_level_keys(captured[-1])[-1] == "modules.id"


@pytest.mark.asyncio
async def test_list_modules_breaks_name_ties_deterministically_across_pages(db_session):
    # Two modules with the *same name* (realistic in a multi-repo fleet: the
    # same vendor module installed in two repo_roots). Behavioral sanity check
    # only -- the white-box SQL-inspection test above is the reliable proof
    # the tiebreaker is actually in the query, see its docstring for why.
    suffix = uuid.uuid4().hex[:8]
    shared_name = f"Shared_{suffix}"
    first = await _make_bare_module(db_session, f"{suffix}-a", name=shared_name, repo_root=f"/tmp/store-a-{suffix}")
    second = await _make_bare_module(db_session, f"{suffix}-b", name=shared_name, repo_root=f"/tmp/store-b-{suffix}")

    cache = AnalysisCache(
        content_hash=f"doc-{suffix}",
        model="seeded",
        prompt_version=MODULE_SYNTHESIS_PROMPT_VERSION,
        kind="module_synthesis",
        response={},
        tokens_in=0,
        tokens_out=0,
        cost_usd=Decimal(0),
    )
    db_session.add(cache)
    await db_session.flush()
    for module in (first, second):
        db_session.add(
            ModuleDocument(
                module_id=module.id,
                content_hash=f"doc-{suffix}-{module.id}",
                model="seeded",
                prompt_version=MODULE_SYNTHESIS_PROMPT_VERSION,
                cache_id=cache.id,
                doc={"tags": [{"name": "payments", "source": "ai", "confidence": 0.9}], "integrations": []},
            )
        )
    await db_session.commit()

    first_page = await list_modules(db_session, tags=["payments"], limit=1, offset=0)
    second_page = await list_modules(db_session, tags=["payments"], limit=1, offset=1)

    assert first.id < second.id  # sequential flushes -> ascending ids
    assert first_page["modules"][0]["module_id"] == first.id
    assert second_page["modules"][0]["module_id"] == second.id

    await db_session.execute(delete(Module).where(Module.id.in_([first.id, second.id])))
    await db_session.commit()


@pytest.mark.asyncio
async def test_list_modules_total_and_pagination_are_correct_with_a_tags_filter(db_session):
    """Regression test: tags is now filtered in SQL (an EXISTS over
    jsonb_array_elements), with its own COUNT query for `total` and its own
    LIMIT/OFFSET for the page -- both must agree with each other and with
    reality, not just with whichever modules happen to land on one page.
    """
    suffix = uuid.uuid4().hex[:8]
    tagged = [await _make_bare_module(db_session, f"{suffix}-{i}", name=f"Tagged_{suffix}_{i:02d}") for i in range(5)]
    untagged = await _make_bare_module(db_session, f"{suffix}-untagged", name=f"Untagged_{suffix}")

    cache = AnalysisCache(
        content_hash=f"doc-{suffix}",
        model="seeded",
        prompt_version=MODULE_SYNTHESIS_PROMPT_VERSION,
        kind="module_synthesis",
        response={},
        tokens_in=0,
        tokens_out=0,
        cost_usd=Decimal(0),
    )
    db_session.add(cache)
    await db_session.flush()
    for module in tagged:
        db_session.add(
            ModuleDocument(
                module_id=module.id,
                content_hash=f"doc-{suffix}-{module.id}",
                model="seeded",
                prompt_version=MODULE_SYNTHESIS_PROMPT_VERSION,
                cache_id=cache.id,
                doc={"tags": [{"name": "payments", "source": "ai", "confidence": 0.9}], "integrations": []},
            )
        )
    await db_session.commit()

    first_page = await list_modules(db_session, tags=["payments"], limit=2, offset=0)
    second_page = await list_modules(db_session, tags=["payments"], limit=2, offset=2)

    assert first_page["total"] == 5  # the real count of tagged modules, not just this page's size
    assert [m["name"] for m in first_page["modules"]] == [tagged[0].name, tagged[1].name]
    assert second_page["total"] == 5
    assert [m["name"] for m in second_page["modules"]] == [tagged[2].name, tagged[3].name]

    await db_session.execute(delete(Module).where(Module.id.in_([m.id for m in tagged] + [untagged.id])))
    await db_session.commit()


@pytest.mark.asyncio
async def test_list_modules_filters_by_enabled_and_integration(db_session):
    suffix = uuid.uuid4().hex[:8]
    enabled_module = await _make_bare_module(db_session, f"{suffix}-enabled", name=f"Enabled_{suffix}")
    disabled_module = await _make_bare_module(db_session, f"{suffix}-disabled", name=f"Disabled_{suffix}")
    await db_session.execute(update(Module).where(Module.id == disabled_module.id).values(enabled=False))

    cache = AnalysisCache(
        content_hash=f"doc-{suffix}",
        model="seeded",
        prompt_version=MODULE_SYNTHESIS_PROMPT_VERSION,
        kind="module_synthesis",
        response={},
        tokens_in=0,
        tokens_out=0,
        cost_usd=Decimal(0),
    )
    db_session.add(cache)
    await db_session.flush()
    db_session.add(
        ModuleDocument(
            module_id=enabled_module.id,
            content_hash=f"doc-{suffix}",
            model="seeded",
            prompt_version=MODULE_SYNTHESIS_PROMPT_VERSION,
            cache_id=cache.id,
            doc={"tags": [], "integrations": [{"name": "Klaviyo"}]},
        )
    )
    await db_session.commit()

    by_enabled = await list_modules(db_session, enabled=True)
    enabled_names = {m["name"] for m in by_enabled["modules"]}
    assert enabled_module.name in enabled_names
    assert disabled_module.name not in enabled_names

    by_integration = await list_modules(db_session, integration="klaviyo")
    integration_names = {m["name"] for m in by_integration["modules"]}
    assert enabled_module.name in integration_names
    assert disabled_module.name not in integration_names

    await db_session.execute(delete(Module).where(Module.id.in_([enabled_module.id, disabled_module.id])))
    await db_session.commit()


@pytest.mark.asyncio
async def test_list_modules_filters_by_check_type_and_reports_its_finding_count(db_session):
    suffix = uuid.uuid4().hex[:8]
    with_cve = await _make_bare_module(db_session, f"{suffix}-cve", name=f"WithCve_{suffix}")
    without_cve = await _make_bare_module(db_session, f"{suffix}-nocve", name=f"WithoutCve_{suffix}")

    db_session.add_all(
        [
            ModuleQualityFinding(
                module_id=with_cve.id,
                check_type="security_advisory",
                severity="blocking",
                file_path="composer.json",
                line=None,
                message="CVE-1",
            ),
            ModuleQualityFinding(
                module_id=with_cve.id,
                check_type="security_advisory",
                severity="blocking",
                file_path="composer.json",
                line=None,
                message="CVE-2",
            ),
            ModuleQualityFinding(
                module_id=without_cve.id,
                check_type="hardcoded_secret",
                severity="blocking",
                file_path="Foo.php",
                line=1,
                message="a secret",
            ),
        ]
    )
    await db_session.commit()

    result = await list_modules(db_session, check_type="security_advisory")

    names = {m["name"]: m for m in result["modules"]}
    assert with_cve.name in names
    assert without_cve.name not in names
    assert names[with_cve.name]["finding_count"] == 2

    no_filter = await list_modules(db_session, status="up_to_date", limit=1000)
    my_modules = [m for m in no_filter["modules"] if m["name"] in (with_cve.name, without_cve.name)]
    assert len(my_modules) == 2
    for m in my_modules:
        assert "finding_count" not in m

    await db_session.execute(delete(Module).where(Module.id.in_([with_cve.id, without_cve.id])))
    await db_session.commit()


@pytest.mark.asyncio
async def test_get_module_history_tool_returns_newest_first(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_bare_module(db_session, suffix)
    older = ModuleHistorySnapshot(
        module_id=module.id,
        scanned_at=datetime(2026, 1, 1, tzinfo=UTC),
        current_hash="hash-a",
        state="up_to_date",
        enabled=True,
        finding_counts={"phpstan_error": 3},
    )
    newer = ModuleHistorySnapshot(
        module_id=module.id,
        scanned_at=datetime(2026, 2, 1, tzinfo=UTC),
        current_hash="hash-b",
        state="up_to_date",
        enabled=True,
        finding_counts={"phpstan_error": 1},
    )
    db_session.add_all([older, newer])
    await db_session.commit()

    result = await get_module_history(db_session, module_id=module.id)

    assert result["found"] is True
    assert result["module_name"] == module.name
    assert [entry["current_hash"] for entry in result["history"]] == ["hash-b", "hash-a"]
    assert result["history"][0]["finding_counts"] == {"phpstan_error": 1}

    await db_session.execute(delete(Module).where(Module.id == module.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_get_module_history_tool_not_found(db_session):
    result = await get_module_history(db_session, module_id=999999999)
    assert result == {"found": False}


@pytest.mark.asyncio
async def test_get_module_history_tool_empty_list_with_no_snapshots(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_bare_module(db_session, suffix)
    await db_session.commit()

    result = await get_module_history(db_session, module_id=module.id)

    assert result == {"found": True, "module_name": module.name, "history": []}

    await db_session.execute(delete(Module).where(Module.id == module.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_get_module_findings_tool_returns_real_findings(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_bare_module(db_session, suffix)
    db_session.add_all(
        [
            ModuleQualityFinding(
                module_id=module.id,
                check_type="hardcoded_secret",
                severity="blocking",
                file_path="Helper/Config.php",
                line=42,
                message="a secret",
            ),
            ModuleQualityFinding(
                module_id=module.id,
                check_type="license_risk",
                severity="warning",
                file_path="composer.json",
                line=None,
                message="GPL-3.0",
            ),
        ]
    )
    await db_session.commit()

    result = await get_module_findings(db_session, module_id=module.id)

    assert result["found"] is True
    assert result["module_name"] == module.name
    check_types = {f["check_type"] for f in result["findings"]}
    assert check_types == {"hardcoded_secret", "license_risk"}
    secret_finding = next(f for f in result["findings"] if f["check_type"] == "hardcoded_secret")
    assert secret_finding == {
        "check_type": "hardcoded_secret",
        "severity": "blocking",
        "file_path": "Helper/Config.php",
        "line": 42,
        "message": "a secret",
    }

    await db_session.execute(delete(Module).where(Module.id == module.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_get_module_findings_tool_filters_by_check_type(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_bare_module(db_session, suffix)
    db_session.add_all(
        [
            ModuleQualityFinding(
                module_id=module.id,
                check_type="hardcoded_secret",
                severity="blocking",
                file_path="Helper/Config.php",
                line=42,
                message="a secret",
            ),
            ModuleQualityFinding(
                module_id=module.id,
                check_type="license_risk",
                severity="warning",
                file_path="composer.json",
                line=None,
                message="GPL-3.0",
            ),
        ]
    )
    await db_session.commit()

    result = await get_module_findings(db_session, module_id=module.id, check_type="license_risk")

    assert [f["check_type"] for f in result["findings"]] == ["license_risk"]

    await db_session.execute(delete(Module).where(Module.id == module.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_get_module_findings_tool_not_found(db_session):
    result = await get_module_findings(db_session, module_id=999999999)
    assert result == {"found": False}


@pytest.mark.asyncio
async def test_get_module_findings_tool_empty_list_with_no_findings(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_bare_module(db_session, suffix)
    await db_session.commit()

    result = await get_module_findings(db_session, module_id=module.id)

    assert result == {"found": True, "module_name": module.name, "findings": []}

    await db_session.execute(delete(Module).where(Module.id == module.id))
    await db_session.commit()


async def _module_with_facts(session, suffix: str) -> Module:
    module = await _make_bare_module(session, suffix)
    session.add_all(
        [
            DbTable(module_id=module.id, table_name=f"fact_{suffix}_orders", comment="Orders", column_count=4),
            WebapiRoute(
                module_id=module.id,
                url=f"/V1/fact-{suffix}/orders",
                http_method="POST",
                service_class="Vendor\\Fact\\Api\\OrderInterface",
                service_method="save",
                acl_resource="Vendor_Fact::orders",
            ),
            ConfigField(
                module_id=module.id,
                section_id=f"fact_{suffix}",
                group_id="general",
                field_id="api_key",
                label="API key",
                field_type="obscure",
            ),
            CronJob(
                module_id=module.id,
                job_name=f"fact_{suffix}_sync",
                instance_class=f"Vendor\\Fact{suffix}\\Cron\\Sync",
                method="execute",
                schedule="*/5 * * * *",
            ),
        ]
    )
    await session.flush()
    return module


@pytest.mark.asyncio
async def test_find_by_fact_finds_the_owning_module_for_each_kind(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _module_with_facts(db_session, suffix)

    table = await find_by_fact(db_session, kind="db_table", query=f"FACT_{suffix}_ORD")
    assert table == {
        "kind": "db_table",
        "results": [
            {
                "module_id": module.id,
                "module_name": module.name,
                "table_name": f"fact_{suffix}_orders",
                "comment": "Orders",
                "column_count": 4,
            }
        ],
        "truncated": False,
    }

    route = await find_by_fact(db_session, kind="webapi_route", query=f"/V1/fact-{suffix}")
    assert route["results"] == [
        {
            "module_id": module.id,
            "module_name": module.name,
            "http_method": "POST",
            "url": f"/V1/fact-{suffix}/orders",
            "service_class": "Vendor\\Fact\\Api\\OrderInterface",
            "service_method": "save",
            "acl_resource": "Vendor_Fact::orders",
        }
    ]

    # Matched against the full section/group/field path, not one segment alone.
    config = await find_by_fact(db_session, kind="config_path", query=f"fact_{suffix}/general/api")
    assert config["results"] == [
        {
            "module_id": module.id,
            "module_name": module.name,
            "config_path": f"fact_{suffix}/general/api_key",
            "label": "API key",
            "field_type": "obscure",
        }
    ]

    cron_by_name = await find_by_fact(db_session, kind="cron_job", query=f"fact_{suffix}_sync")
    cron_by_class = await find_by_fact(db_session, kind="cron_job", query=f"Fact{suffix}\\Cron")
    expected_cron = [
        {
            "module_id": module.id,
            "module_name": module.name,
            "job_name": f"fact_{suffix}_sync",
            "schedule": "*/5 * * * *",
            "instance_class": f"Vendor\\Fact{suffix}\\Cron\\Sync",
            "method": "execute",
        }
    ]
    assert cron_by_name["results"] == expected_cron
    assert cron_by_class["results"] == expected_cron


@pytest.mark.asyncio
async def test_find_by_fact_returns_nothing_for_an_unknown_fact(db_session):
    suffix = uuid.uuid4().hex[:8]
    await _module_with_facts(db_session, suffix)

    for kind in (
        "db_table",
        "webapi_route",
        "config_path",
        "cron_job",
        "layout_handle",
        "layout_element",
        "extension_attribute",
    ):
        result = await find_by_fact(db_session, kind=kind, query=f"nothing-{suffix}")
        assert result == {"kind": kind, "results": [], "truncated": False}


@pytest.mark.asyncio
async def test_find_by_fact_treats_like_wildcards_literally(db_session):
    """'_' and '%' are LIKE wildcards; an unescaped '_' would let fact_x_orders
    match a query like 'fact_x%orders' and turn every table into a hit."""
    suffix = uuid.uuid4().hex[:8]
    await _module_with_facts(db_session, suffix)

    result = await find_by_fact(db_session, kind="db_table", query=f"fact%{suffix}")
    assert result["results"] == []


@pytest.mark.asyncio
async def test_find_by_fact_caps_a_broad_match(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_bare_module(db_session, suffix)
    db_session.add_all(
        [DbTable(module_id=module.id, table_name=f"cap_{suffix}_{i:03d}", column_count=1) for i in range(51)]
    )
    await db_session.flush()

    result = await find_by_fact(db_session, kind="db_table", query=f"cap_{suffix}_")

    assert len(result["results"]) == 50
    assert result["truncated"] is True


@pytest.mark.asyncio
async def test_find_by_fact_rejects_an_unknown_kind(db_session):
    result = await find_by_fact(db_session, kind="plugin", query="x")

    assert result == {
        "error": (
            "unknown kind 'plugin'; use one of db_table, webapi_route, config_path, cron_job, "
            "layout_handle, layout_element, extension_attribute"
        )
    }


def _layout_op(module_id: int, handle: str, op: str, element: str, target: str | None, line: int) -> ModuleLayoutOp:
    return ModuleLayoutOp(
        module_id=module_id,
        area="frontend",
        handle=handle,
        op=op,
        element_name=element,
        target=target,
        file_path=f"view/frontend/layout/{handle}.xml",
        line=line,
    )


@pytest.mark.asyncio
async def test_find_by_fact_layout_handle_counts_operations_per_module(db_session):
    suffix = uuid.uuid4().hex[:8]
    handle = f"checkout_{suffix}_index"
    first = await _make_bare_module(db_session, suffix, name=f"Vendor_A{suffix}")
    second = await _make_bare_module(db_session, f"{suffix}b", name=f"Vendor_B{suffix}")
    db_session.add_all(
        [
            _layout_op(first.id, handle, "declare_block", f"a.{suffix}", "Vendor\\A\\Block", 3),
            _layout_op(first.id, handle, "declare_container", f"a.wrap.{suffix}", None, 4),
            _layout_op(first.id, handle, "reference", "content", None, 5),
            _layout_op(second.id, handle, "remove", f"a.{suffix}", None, 6),
            _layout_op(second.id, handle, "move", "content", "main", 7),
            _layout_op(second.id, f"other_{suffix}", "reference", "content", None, 8),
        ]
    )
    await db_session.flush()

    result = await find_by_fact(db_session, kind="layout_handle", query=f"checkout_{suffix}")

    assert result == {
        "kind": "layout_handle",
        "results": [
            {
                "module_id": first.id,
                "module_name": first.name,
                "area": "frontend",
                "handle": handle,
                "declares": 2,
                "references": 1,
                "removes": 0,
                "moves": 0,
            },
            {
                "module_id": second.id,
                "module_name": second.name,
                "area": "frontend",
                "handle": handle,
                "declares": 0,
                "references": 0,
                "removes": 1,
                "moves": 1,
            },
        ],
        "truncated": False,
    }


@pytest.mark.asyncio
async def test_find_by_fact_layout_element_lists_every_operation(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_bare_module(db_session, suffix)
    db_session.add_all(
        [
            _layout_op(module.id, "catalog_product_view", "move", f"sku.{suffix}", "product.info.main", 9),
            _layout_op(module.id, "catalog_product_view", "declare_block", f"sku.{suffix}", "Vendor\\Sku", 4),
        ]
    )
    await db_session.flush()

    result = await find_by_fact(db_session, kind="layout_element", query=f"SKU.{suffix}")

    assert result["truncated"] is False
    assert result["results"] == [
        {
            "module_id": module.id,
            "module_name": module.name,
            "element_name": f"sku.{suffix}",
            "op": op,
            "target": target,
            "area": "frontend",
            "handle": "catalog_product_view",
            "file_path": "view/frontend/layout/catalog_product_view.xml",
            "line": line,
        }
        for op, target, line in (("declare_block", "Vendor\\Sku", 4), ("move", "product.info.main", 9))
    ]


@pytest.mark.asyncio
async def test_find_by_fact_layout_kinds_cap_a_broad_match(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_bare_module(db_session, suffix)
    db_session.add_all(
        [_layout_op(module.id, f"cap_{suffix}_{i:03d}", "reference", f"cap.{suffix}", None, i) for i in range(51)]
    )
    await db_session.flush()

    handles = await find_by_fact(db_session, kind="layout_handle", query=f"cap_{suffix}_")
    elements = await find_by_fact(db_session, kind="layout_element", query=f"cap.{suffix}")

    for result in (handles, elements):
        assert len(result["results"]) == 50
        assert result["truncated"] is True


@pytest.mark.asyncio
async def test_find_by_fact_extension_attribute_matches_code_or_interface(db_session):
    suffix = uuid.uuid4().hex[:8]
    order = f"Vendor{suffix}\\Api\\Data\\OrderInterface"
    product = f"Vendor{suffix}\\Api\\Data\\ProductInterface"
    module = await _make_bare_module(db_session, suffix)
    db_session.add_all(
        [
            ModuleExtensionAttribute(module_id=module.id, for_interface=order, code=f"delivery_{suffix}", attr_type="string", line=4),
            ModuleExtensionAttribute(module_id=module.id, for_interface=order, code=f"note_{suffix}", attr_type="int", line=5),
            ModuleExtensionAttribute(module_id=module.id, for_interface=product, code=f"badge_{suffix}", attr_type="string[]", line=9),
        ]
    )
    await db_session.flush()

    by_code = await find_by_fact(db_session, kind="extension_attribute", query=f"DELIVERY_{suffix}")
    assert by_code == {
        "kind": "extension_attribute",
        "results": [
            {
                "module_id": module.id,
                "module_name": module.name,
                "for_interface": order,
                "code": f"delivery_{suffix}",
                "type": "string",
                "file_path": "etc/extension_attributes.xml",
                "line": 4,
            }
        ],
        "truncated": False,
    }

    by_interface = await find_by_fact(db_session, kind="extension_attribute", query=f"Vendor{suffix}\\Api\\Data\\Order")
    assert [r["code"] for r in by_interface["results"]] == [f"delivery_{suffix}", f"note_{suffix}"]


@pytest.mark.asyncio
async def test_find_by_fact_extension_attribute_caps_a_broad_match(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_bare_module(db_session, suffix)
    db_session.add_all(
        [
            ModuleExtensionAttribute(
                module_id=module.id, for_interface="X", code=f"cap_{suffix}_{i:03d}", attr_type="string", line=i
            )
            for i in range(51)
        ]
    )
    await db_session.flush()

    result = await find_by_fact(db_session, kind="extension_attribute", query=f"cap_{suffix}_")

    assert len(result["results"]) == 50
    assert result["truncated"] is True
