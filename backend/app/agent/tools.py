from collections.abc import Awaitable, Callable, Sequence
from functools import wraps
from typing import Any, cast

from sqlalchemy import ColumnElement, TextClause, bindparam, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.modules import get_module_dependency_graph as _get_module_dependency_graph
from app.config import settings
from app.models import (
    Chunk,
    ConfigField,
    CronJob,
    DbTable,
    DiPlugin,
    DiPreference,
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
from app.search.cleanup_candidates import (
    find_orphaned_disabled_modules as _find_orphaned_disabled_modules,
)
from app.search.code_dependencies import find_direct_code_dependents
from app.search.hybrid import hybrid_search
from app.search.module_overlap import find_module_overlap as _find_module_overlap
from app.search.query_rewrite import rewrite_query
from app.search.removal_impact import get_removal_impact as _get_removal_impact
from app.search.rerank import rerank_results
from app.search.similar_modules import find_duplicate_module_pairs as _find_duplicate_module_pairs
from app.search.similar_modules import find_similar_modules as _find_similar_modules

# Reranking needs more raw candidates than the final answer to actually have
# something to reorder -- asking a hybrid search for exactly `limit` results
# and then "reranking" them would just reshuffle an already-narrow list.
_RERANK_CANDIDATE_POOL = 20

# find_by_event/find_by_class match on a substring (ILIKE %...%) of an
# identifier the model chose, not an exact one -- a generic word ("save",
# "Address") can match fleet-wide across hundreds of rows. Unlike
# search_modules/list_modules (both already capped), these two had no LIMIT
# at all: the full match set got JSON-serialized into the tool result and then
# stayed in `history` for every remaining round of this chat turn (see
# app/agent/loop.py), inflating every subsequent LLM call's prompt size and
# cost. Capped, not paginated -- these are "who/what" lookups the model is
# expected to narrow by rephrasing, not a browse-all-results UI.
_IDENTIFIER_MATCH_LIMIT = 50


def _module_tool(fn: Callable[..., Awaitable[dict[str, Any]]]) -> Callable[..., Awaitable[dict[str, Any]]]:
    """Every tool below that takes a `module_id` wants the exact same thing first:
    fetch the Module, or short-circuit with {"found": False} on a miss. Doing that
    fetch-and-check once here, instead of copy-pasted into each tool, means the
    wrapped function receives an already-resolved `module` instead of `module_id`.
    """

    @wraps(fn)
    async def wrapper(session: AsyncSession, module_id: int, **kwargs: Any) -> dict[str, Any]:
        module = await session.get(Module, module_id)
        if module is None:
            return {"found": False}
        return await fn(session, module, **kwargs)

    return wrapper


async def search_modules(session: AsyncSession, query: str, limit: int = 10) -> dict[str, Any]:
    # Two independent, independently-costed optimizations over the same base
    # hybrid_search call -- rewriting reformulates the query *before*
    # retrieval runs, reranking reorders what retrieval found *after*. Each
    # is its own per-query LLM cost decision (see each module's own docstring
    # and docs/architecture.md's "What this doesn't do (yet)" note), so each
    # has its own settings flag rather than one gating the other.
    effective_query = await rewrite_query(session, query) if settings.query_rewrite_enabled else query
    if settings.rerank_enabled:
        candidates = await hybrid_search(session, effective_query, limit=max(limit, _RERANK_CANDIDATE_POOL))
        results = await rerank_results(session, effective_query, candidates, top_k=limit)
    else:
        results = await hybrid_search(session, effective_query, limit=limit)
    return {
        "results": [
            {
                "module_id": r.module_id,
                "module_name": r.module_name,
                "chunk_type": r.chunk_type,
                "relative_path": r.relative_path,
                "text": r.text,
                "score": r.score,
                "semantic_rank": r.semantic_rank,
                "keyword_rank": r.keyword_rank,
                "identifier_rank": r.identifier_rank,
                **({"same_text_in_other_stores": r.other_repo_roots} if r.other_repo_roots else {}),
            }
            for r in results
        ]
    }


@_module_tool
async def get_module(session: AsyncSession, module: Module) -> dict[str, Any]:
    dependencies = (
        await session.scalars(select(ModuleDependency.depends_on_name).where(ModuleDependency.module_id == module.id))
    ).all()

    result = {
        "found": True,
        "module_id": module.id,
        "name": module.name,
        "state": module.state,
        "enabled": module.enabled,
        "last_scanned_at": module.last_scanned_at.isoformat(),
        "dependencies": list(dependencies),
        "analyzed": False,
    }

    doc_row = await session.scalar(select(ModuleDocument).where(ModuleDocument.module_id == module.id))
    if doc_row is not None:
        doc = doc_row.doc
        result["analyzed"] = True
        result["doc_content_hash"] = doc_row.content_hash
        result["summary"] = doc.get("summary")
        result["description"] = doc.get("description")
        result["features"] = doc.get("features")
        result["integrations"] = doc.get("integrations")
        result["tags"] = doc.get("tags")
        result["pm_text"] = doc.get("pm_text")
        result["dev_text"] = doc.get("dev_text")

    return result


@_module_tool
async def get_dependencies(session: AsyncSession, module: Module) -> dict[str, Any]:
    depends_on = (
        await session.scalars(select(ModuleDependency.depends_on_name).where(ModuleDependency.module_id == module.id))
    ).all()
    used_by = (
        await session.scalars(
            select(Module.name)
            .join(ModuleDependency, ModuleDependency.module_id == Module.id)
            .where(ModuleDependency.depends_on_name == module.name, Module.repo_root == module.repo_root)
        )
    ).all()

    return {
        "found": True,
        "module_name": module.name,
        "depends_on": list(depends_on),
        "used_by": list(used_by),
    }


@_module_tool
async def get_module_findings(session: AsyncSession, module: Module, check_type: str | None = None) -> dict[str, Any]:
    query = select(ModuleQualityFinding).where(ModuleQualityFinding.module_id == module.id)
    if check_type:
        query = query.where(ModuleQualityFinding.check_type == check_type)

    findings = (await session.scalars(query.order_by(ModuleQualityFinding.check_type))).all()
    return {
        "found": True,
        "module_name": module.name,
        "findings": [
            {
                "check_type": f.check_type,
                "severity": f.severity,
                "file_path": f.file_path,
                "line": f.line,
                "message": f.message,
            }
            for f in findings
        ],
    }


@_module_tool
async def find_similar_modules(session: AsyncSession, module: Module, limit: int = 5) -> dict[str, Any]:
    similar = await _find_similar_modules(session, module.id, limit=limit)
    return {
        "found": True,
        "module_name": module.name,
        "similar": [
            {"module_id": s.module_id, "name": s.name, "composer_name": s.composer_name, "similarity": s.similarity}
            for s in similar
        ],
    }


@_module_tool
async def get_module_history(session: AsyncSession, module: Module, limit: int = 10) -> dict[str, Any]:
    rows = (
        await session.scalars(
            select(ModuleHistorySnapshot)
            .where(ModuleHistorySnapshot.module_id == module.id)
            .order_by(ModuleHistorySnapshot.scanned_at.desc())
            .limit(limit)
        )
    ).all()
    return {
        "found": True,
        "module_name": module.name,
        "history": [
            {
                "scanned_at": row.scanned_at.isoformat(),
                "current_hash": row.current_hash,
                "state": row.state,
                "enabled": row.enabled,
                "finding_counts": row.finding_counts,
            }
            for row in rows
        ],
    }


@_module_tool
async def get_module_dependency_graph(session: AsyncSession, module: Module, depth: int = 1) -> dict[str, Any]:
    graph = await _get_module_dependency_graph(module.id, depth, session)
    return {
        "found": True,
        "center_label": graph.center_label,
        "nodes": [n.model_dump() for n in graph.nodes],
        "edges": [e.model_dump() for e in graph.edges],
        "truncated": graph.truncated,
    }


@_module_tool
async def get_removal_impact(session: AsyncSession, module: Module, max_depth: int = 10) -> dict[str, Any]:
    impact = await _get_removal_impact(session, module, max_depth=max_depth)
    code_dependents = await find_direct_code_dependents(session, module)
    return {
        "found": True,
        "module_id": module.id,
        "module_name": module.name,
        "impacted_modules": [
            {"module_id": e.module_id, "module_name": e.module_name, "hop": e.hop, "relation": e.relation}
            for e in impact.entries
        ],
        "truncated": impact.truncated,
        "direct_code_dependents": [
            {
                "module_id": d.module_id,
                "module_name": d.module_name,
                "example_class": d.example_class,
                "example_file": d.example_file,
                "uses_class": d.uses_class,
            }
            for d in code_dependents
        ],
    }


async def find_duplicate_module_pairs(session: AsyncSession, min_similarity: float = 0.5, limit: int = 20) -> dict[str, Any]:
    pairs = await _find_duplicate_module_pairs(session, min_similarity=min_similarity, limit=limit)
    return {
        "pairs": [
            {
                "module_a_id": p.module_a_id,
                "module_a_name": p.module_a_name,
                "module_a_composer_name": p.module_a_composer_name,
                "module_b_id": p.module_b_id,
                "module_b_name": p.module_b_name,
                "module_b_composer_name": p.module_b_composer_name,
                "similarity": p.similarity,
            }
            for p in pairs
        ],
    }


async def recommend_module_cleanup(session: AsyncSession, min_similarity: float = 0.5, limit: int = 10) -> dict[str, Any]:
    """Two deterministic, SQL-only signals combined into one recommendation --
    never a quality-finding-weighted "score": a module with many findings
    needs fixing, not necessarily removing, so findings stay attached per
    deprecation candidate as context only, never part of the decision itself.
    """
    pairs = await _find_duplicate_module_pairs(session, min_similarity=min_similarity, limit=limit)
    orphaned = await _find_orphaned_disabled_modules(session, limit=limit)
    return {
        "merge_candidates": [
            {
                "module_a_id": p.module_a_id,
                "module_a_name": p.module_a_name,
                "module_a_composer_name": p.module_a_composer_name,
                "module_b_id": p.module_b_id,
                "module_b_name": p.module_b_name,
                "module_b_composer_name": p.module_b_composer_name,
                "similarity": p.similarity,
            }
            for p in pairs
        ],
        "deprecation_candidates": [
            {
                "module_id": o.module_id,
                "name": o.name,
                "composer_name": o.composer_name,
                "path": o.path,
                "repo_root": o.repo_root,
                "finding_counts": o.finding_counts,
            }
            for o in orphaned
        ],
    }


async def find_module_version_drift(
    session: AsyncSession, name: str | None = None, limit: int = 20, offset: int = 0
) -> dict[str, Any]:
    """Modules that differ between the stores (repo_roots) they are installed in --
    or, with `name`, every shared module it matches, different or not. One page at a
    time: stores that share a vendor folder have hundreds of modules in common, and
    the whole list goes to the LLM. version_drift is hash-based
    (so it also catches real code changes a store never bumped
    setup_version for), and enabled is per-store: the same module can be
    enabled in one store and disabled in another.
    """
    overlaps = await _find_module_overlap(session)
    drifted = [o for o in overlaps if o.version_drift]
    matching = drifted if name is None else [o for o in overlaps if name.lower() in o.name.lower()]
    return {
        "shared_total": len(overlaps),
        "drift_total": len(drifted),
        "matching_total": len(matching),
        "modules": [
            {
                "name": o.name,
                "composer_name": o.composer_name,
                "store_count": o.store_count,
                "version_drift": o.version_drift,
                "stores": [
                    {
                        "module_id": s.module_id,
                        "repo_root": s.repo_root,
                        # Enough to see which stores have the same code.
                        "code_hash": s.current_hash and s.current_hash[:8],
                        "setup_version": s.setup_version,
                        "enabled": s.enabled,
                    }
                    for s in o.stores
                ],
            }
            for o in matching[offset : offset + min(limit, 50)]
        ],
    }


def _escape_like(value: str) -> str:
    """Postgres LIKE/ILIKE treats backslash as its own escape character by default,
    so an unescaped FQCN like Vendor\\Module\\Foo would silently mismatch. Escape
    backslash first, then the two LIKE wildcards, before wrapping in %...%.
    """
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _split_truncated(rows: Sequence[Any], limit: int = _IDENTIFIER_MATCH_LIMIT) -> tuple[Sequence[Any], bool]:
    """Fetch-limit+1-and-slice: tells the caller whether a capped SQL result list
    is actually exhaustive or was clipped, without a separate COUNT(*) query.
    CLAUDE.md routes enumeration questions through SQL specifically because top-k
    retrieval doesn't guarantee completeness -- a capped list with no truncation
    signal would silently reintroduce that same problem for find_by_event/find_by_class.
    """
    return (rows[:limit], len(rows) > limit)


async def find_by_event(session: AsyncSession, event_name: str) -> dict[str, Any]:
    like = f"%{_escape_like(event_name)}%"
    rows = (
        await session.execute(
            select(EventObserver, Module.name)
            .join(Module, Module.id == EventObserver.module_id)
            .where(EventObserver.event_name.ilike(like))
            .order_by(EventObserver.event_name)
            .limit(_IDENTIFIER_MATCH_LIMIT + 1)
        )
    ).all()
    rows, truncated = _split_truncated(rows)

    return {
        "results": [
            {
                "module_id": observer.module_id,
                "module_name": module_name,
                "event_name": observer.event_name,
                "observer_name": observer.observer_name,
                "observer_class": observer.observer_class,
                "disabled": observer.disabled,
                "area": observer.area,
            }
            for observer, module_name in rows
        ],
        "truncated": truncated,
    }


_FACT_KINDS = ("db_table", "webapi_route", "config_path", "cron_job", "layout_handle", "layout_element", "extension_attribute")


async def find_by_fact(session: AsyncSession, kind: str, query: str) -> dict[str, Any]:
    """Reverse lookup over parsed structural facts: which module owns a database
    table, exposes a REST route, declares an admin config path, registers a
    cron job, changes a layout page handle, touches a layout block, or adds an
    extension attribute to a data interface. get_module already shows these per module; this answers the
    question the other way round, when the module isn't known yet. Same
    substring match, cap and truncated flag as find_by_event.
    """
    like = f"%{_escape_like(query)}%"
    results: list[dict[str, Any]]
    if kind == "db_table":
        table_rows = (
            await session.execute(
                select(DbTable, Module.name)
                .join(Module, Module.id == DbTable.module_id)
                .where(DbTable.table_name.ilike(like))
                .order_by(DbTable.table_name, Module.name)
                .limit(_IDENTIFIER_MATCH_LIMIT + 1)
            )
        ).all()
        table_rows, truncated = _split_truncated(table_rows)
        results = [
            {
                "module_id": t.module_id,
                "module_name": name,
                "table_name": t.table_name,
                "comment": t.comment,
                "column_count": t.column_count,
            }
            for t, name in table_rows
        ]
    elif kind == "webapi_route":
        route_rows = (
            await session.execute(
                select(WebapiRoute, Module.name)
                .join(Module, Module.id == WebapiRoute.module_id)
                .where(WebapiRoute.url.ilike(like))
                .order_by(WebapiRoute.url, WebapiRoute.http_method, Module.name)
                .limit(_IDENTIFIER_MATCH_LIMIT + 1)
            )
        ).all()
        route_rows, truncated = _split_truncated(route_rows)
        results = [
            {
                "module_id": r.module_id,
                "module_name": name,
                "http_method": r.http_method,
                "url": r.url,
                "service_class": r.service_class,
                "service_method": r.service_method,
                "acl_resource": r.acl_resource,
            }
            for r, name in route_rows
        ]
    elif kind == "config_path":
        path = ConfigField.section_id + "/" + ConfigField.group_id + "/" + ConfigField.field_id
        field_rows = (
            await session.execute(
                select(ConfigField, Module.name)
                .join(Module, Module.id == ConfigField.module_id)
                .where(path.ilike(like))
                .order_by(path, Module.name)
                .limit(_IDENTIFIER_MATCH_LIMIT + 1)
            )
        ).all()
        field_rows, truncated = _split_truncated(field_rows)
        results = [
            {
                "module_id": f.module_id,
                "module_name": name,
                "config_path": f"{f.section_id}/{f.group_id}/{f.field_id}",
                "label": f.label,
                "field_type": f.field_type,
            }
            for f, name in field_rows
        ]
    elif kind == "cron_job":
        cron_rows = (
            await session.execute(
                select(CronJob, Module.name)
                .join(Module, Module.id == CronJob.module_id)
                .where(CronJob.job_name.ilike(like) | CronJob.instance_class.ilike(like))
                .order_by(CronJob.job_name, Module.name)
                .limit(_IDENTIFIER_MATCH_LIMIT + 1)
            )
        ).all()
        cron_rows, truncated = _split_truncated(cron_rows)
        results = [
            {
                "module_id": c.module_id,
                "module_name": name,
                "job_name": c.job_name,
                "schedule": c.schedule,
                "instance_class": c.instance_class,
                "method": c.method,
            }
            for c, name in cron_rows
        ]
    elif kind == "layout_handle":
        # One row per (module, area, handle) with op counts rather than every
        # operation: a busy page like checkout_index_index has hundreds of
        # them across ~20 core modules, which would hit the cap long before
        # the question "which modules change this page" is answered.
        def op_count(*ops: str) -> Any:
            return func.count().filter(ModuleLayoutOp.op.in_(ops))

        handle_rows = (
            await session.execute(
                select(
                    ModuleLayoutOp.module_id,
                    Module.name,
                    ModuleLayoutOp.area,
                    ModuleLayoutOp.handle,
                    op_count("declare_block", "declare_container"),
                    op_count("reference"),
                    op_count("remove"),
                    op_count("move"),
                )
                .join(Module, Module.id == ModuleLayoutOp.module_id)
                .where(ModuleLayoutOp.handle.ilike(like))
                .group_by(ModuleLayoutOp.module_id, Module.name, ModuleLayoutOp.area, ModuleLayoutOp.handle)
                .order_by(ModuleLayoutOp.handle, ModuleLayoutOp.area, Module.name)
                .limit(_IDENTIFIER_MATCH_LIMIT + 1)
            )
        ).all()
        handle_rows, truncated = _split_truncated(handle_rows)
        results = [
            {
                "module_id": module_id,
                "module_name": name,
                "area": area,
                "handle": handle,
                "declares": declares,
                "references": references,
                "removes": removes,
                "moves": moves,
            }
            for module_id, name, area, handle, declares, references, removes, moves in handle_rows
        ]
    elif kind == "layout_element":
        element_rows = (
            await session.execute(
                select(ModuleLayoutOp, Module.name)
                .join(Module, Module.id == ModuleLayoutOp.module_id)
                .where(ModuleLayoutOp.element_name.ilike(like))
                .order_by(ModuleLayoutOp.element_name, ModuleLayoutOp.handle, Module.name, ModuleLayoutOp.line)
                .limit(_IDENTIFIER_MATCH_LIMIT + 1)
            )
        ).all()
        element_rows, truncated = _split_truncated(element_rows)
        results = [
            {
                "module_id": op.module_id,
                "module_name": name,
                "element_name": op.element_name,
                "op": op.op,
                "target": op.target,
                "area": op.area,
                "handle": op.handle,
                "file_path": op.file_path,
                "line": op.line,
            }
            for op, name in element_rows
        ]
    elif kind == "extension_attribute":
        # Matches the attribute code or the interface, so a question about
        # "everything added to orders" works with just "OrderInterface".
        attribute_rows = (
            await session.execute(
                select(ModuleExtensionAttribute, Module.name)
                .join(Module, Module.id == ModuleExtensionAttribute.module_id)
                .where(
                    ModuleExtensionAttribute.code.ilike(like) | ModuleExtensionAttribute.for_interface.ilike(like)
                )
                .order_by(ModuleExtensionAttribute.for_interface, ModuleExtensionAttribute.code, Module.name)
                .limit(_IDENTIFIER_MATCH_LIMIT + 1)
            )
        ).all()
        attribute_rows, truncated = _split_truncated(attribute_rows)
        results = [
            {
                "module_id": a.module_id,
                "module_name": name,
                "for_interface": a.for_interface,
                "code": a.code,
                "type": a.attr_type,
                "file_path": "etc/extension_attributes.xml",
                "line": a.line,
            }
            for a, name in attribute_rows
        ]
    else:
        return {"error": f"unknown kind {kind!r}; use one of {', '.join(_FACT_KINDS)}"}

    return {"kind": kind, "results": results, "truncated": truncated}


async def find_by_class(session: AsyncSession, identifier: str) -> dict[str, Any]:
    like = f"%{_escape_like(identifier)}%"

    defined_in, defined_in_truncated = _split_truncated(
        (
            await session.execute(
                select(PhpClass, Module.name)
                .join(Module, Module.id == PhpClass.module_id)
                .where(PhpClass.fqcn.ilike(like) | PhpClass.class_name.ilike(like))
                .order_by(PhpClass.fqcn)
                .limit(_IDENTIFIER_MATCH_LIMIT + 1)
            )
        ).all()
    )
    overridden_by, overridden_by_truncated = _split_truncated(
        (
            await session.execute(
                select(DiPreference, Module.name)
                .join(Module, Module.id == DiPreference.module_id)
                .where(DiPreference.for_type.ilike(like))
                .order_by(DiPreference.for_type)
                .limit(_IDENTIFIER_MATCH_LIMIT + 1)
            )
        ).all()
    )
    plugins_targeting_it, plugins_targeting_it_truncated = _split_truncated(
        (
            await session.execute(
                select(DiPlugin, Module.name)
                .join(Module, Module.id == DiPlugin.module_id)
                .where(DiPlugin.intercepted_type.ilike(like))
                .order_by(DiPlugin.intercepted_type)
                .limit(_IDENTIFIER_MATCH_LIMIT + 1)
            )
        ).all()
    )
    # Classes whose constructor takes a matching class (or its generated
    # Factory/Proxy, which a substring match on the name already covers).
    injected_dependency = func.unnest(PhpClass.constructor_dependencies).column_valued("dependency")
    injected_by, injected_by_truncated = _split_truncated(
        (
            await session.execute(
                select(PhpClass, Module.name)
                .join(Module, Module.id == PhpClass.module_id)
                .where(
                    select(injected_dependency).where(injected_dependency.ilike(like)).exists()
                )
                .order_by(PhpClass.fqcn)
                .limit(_IDENTIFIER_MATCH_LIMIT + 1)
            )
        ).all()
    )
    is_a_plugin_for, is_a_plugin_for_truncated = _split_truncated(
        (
            await session.execute(
                select(DiPlugin, Module.name)
                .join(Module, Module.id == DiPlugin.module_id)
                .where(DiPlugin.plugin_class.ilike(like))
                .order_by(DiPlugin.plugin_class)
                .limit(_IDENTIFIER_MATCH_LIMIT + 1)
            )
        ).all()
    )

    return {
        "defined_in": [
            {
                "module_id": c.module_id,
                "module_name": m,
                "fqcn": c.fqcn,
                "file_path": c.file_path,
                "is_plugin": c.is_plugin,
                "is_observer": c.is_observer,
            }
            for c, m in defined_in
        ],
        "defined_in_truncated": defined_in_truncated,
        "overridden_by": [
            {"module_id": p.module_id, "module_name": m, "for_type": p.for_type, "preference_type": p.preference_type, "area": p.area}
            for p, m in overridden_by
        ],
        "overridden_by_truncated": overridden_by_truncated,
        "plugins_targeting_it": [
            {"module_id": p.module_id, "module_name": m, "plugin_class": p.plugin_class, "plugin_name": p.plugin_name, "area": p.area}
            for p, m in plugins_targeting_it
        ],
        "plugins_targeting_it_truncated": plugins_targeting_it_truncated,
        "is_a_plugin_for": [
            {"module_id": p.module_id, "module_name": m, "intercepted_type": p.intercepted_type, "plugin_name": p.plugin_name, "area": p.area}
            for p, m in is_a_plugin_for
        ],
        "is_a_plugin_for_truncated": is_a_plugin_for_truncated,
        "injected_by": [
            {
                "module_id": c.module_id,
                "module_name": m,
                "fqcn": c.fqcn,
                "file_path": c.file_path,
                "injects": [d for d in c.constructor_dependencies if identifier.lower() in d.lower()],
            }
            for c, m in injected_by
        ],
        "injected_by_truncated": injected_by_truncated,
    }


async def read_file(session: AsyncSession, module_id: int, relative_path: str) -> dict[str, Any]:
    chunks = (
        await session.scalars(
            select(Chunk).where(Chunk.module_id == module_id, Chunk.relative_path == relative_path)
        )
    ).all()
    if not chunks:
        return {"found": False}

    module_name = await session.scalar(select(Module.name).where(Module.id == module_id))

    return {
        "found": True,
        "module_name": module_name,
        "chunks": [{"chunk_type": c.chunk_type, "text": c.text} for c in chunks],
    }


async def list_modules(
    session: AsyncSession,
    tags: list[str] | None = None,
    integration: str | None = None,
    status: str | None = None,
    enabled: bool | None = None,
    check_type: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    # tags/integration used to be filtered in Python after fetching every
    # matching module's full row -- on a large fleet, a single chat question
    # with either filter loaded the whole table into the agent process before
    # discarding most of it. module_docs.doc->'tags'/'integrations' are each a
    # JSON array of objects (not a plain array of strings), so this needs a
    # real EXISTS-over-jsonb_array_elements subquery, not a jsonb containment
    # operator -- same SQL-first-class-citizen treatment status/enabled/
    # check_type already got.
    filters: list[ColumnElement[bool] | TextClause] = []
    if status:
        filters.append(Module.state == status)
    if enabled is not None:
        filters.append(Module.enabled == enabled)
    if check_type:
        # A plain IN-subquery, not a join -- a module can have several
        # findings of the same check_type (e.g. 3 hardcoded_secret rows),
        # which would otherwise duplicate that module's own row in the
        # result set.
        filters.append(
            Module.id.in_(select(ModuleQualityFinding.module_id).where(ModuleQualityFinding.check_type == check_type))
        )
    if tags:
        filters.append(
            text(
                "EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(module_docs.doc->'tags', '[]'::jsonb)) AS tag_elem "
                "WHERE tag_elem->>'name' IN :tool_tags)"
            ).bindparams(bindparam("tool_tags", value=tags, expanding=True))
        )
    if integration:
        filters.append(
            text(
                "EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(module_docs.doc->'integrations', '[]'::jsonb)) "
                "AS integration_elem WHERE integration_elem->>'name' ILIKE :tool_integration_pattern)"
            ).bindparams(bindparam("tool_integration_pattern", value=f"%{integration}%"))
        )

    total = (
        await session.scalar(
            select(func.count(Module.id)).outerjoin(ModuleDocument, ModuleDocument.module_id == Module.id).where(*filters)
        )
    ) or 0

    rows = (
        await session.execute(
            select(Module, ModuleDocument.doc)
            .outerjoin(ModuleDocument, ModuleDocument.module_id == Module.id)
            .where(*filters)
            # Module.id as a tiebreaker: the same module name can repeat across
            # repo_roots in a multi-repo fleet, and enumeration questions page
            # through this with repeated offset/limit calls -- an unstable order
            # among name ties could skip or duplicate a module across calls.
            .order_by(Module.name, Module.id)
            .limit(limit)
            .offset(offset)
        )
    ).all()

    # select(Module, ModuleDocument.doc)'s Row degenerates each element to
    # `object` under mypy (confirmed via reveal_type) — cast() is the
    # type-level fix, zero runtime effect.
    page = [(cast(Module, row[0]), cast(dict[str, Any] | None, row[1]) or {}) for row in rows]

    finding_counts: dict[int, int] = {}
    if check_type:
        page_ids = [module.id for module, _doc in page]
        count_rows = (
            await session.execute(
                select(ModuleQualityFinding.module_id, func.count())
                .where(ModuleQualityFinding.module_id.in_(page_ids), ModuleQualityFinding.check_type == check_type)
                .group_by(ModuleQualityFinding.module_id)
            )
        ).all()
        finding_counts = dict(count_rows)

    return {
        "total": total,
        "modules": [
            {
                "module_id": module.id,
                "name": module.name,
                "state": module.state,
                "enabled": module.enabled,
                "tags": [t.get("name") for t in doc.get("tags", [])],
                "integrations": [i.get("name") for i in doc.get("integrations", [])],
                **({"finding_count": finding_counts.get(module.id, 0)} if check_type else {}),
            }
            for module, doc in page
        ],
    }


TOOL_FUNCTIONS: dict[str, Callable[..., Awaitable[dict[str, Any]]]] = {
    "search_modules": search_modules,
    "get_module": get_module,
    "get_dependencies": get_dependencies,
    "get_module_findings": get_module_findings,
    "find_similar_modules": find_similar_modules,
    "get_module_history": get_module_history,
    "get_module_dependency_graph": get_module_dependency_graph,
    "get_removal_impact": get_removal_impact,
    "find_duplicate_module_pairs": find_duplicate_module_pairs,
    "recommend_module_cleanup": recommend_module_cleanup,
    "find_module_version_drift": find_module_version_drift,
    "find_by_event": find_by_event,
    "find_by_class": find_by_class,
    "find_by_fact": find_by_fact,
    "read_file": read_file,
    "list_modules": list_modules,
}

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "search_modules",
            "description": (
                "Hybrid semantic + keyword + identifier search over module/file/method summaries. "
                "Use for open-ended questions like 'do we have a Klaviyo integration?' or 'how does X send data?'."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Natural-language search query"},
                    "limit": {"type": "integer", "description": "Max results, default 10"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_module",
            "description": (
                "Get full details for one module by id: summary, description, features, integrations, tags, "
                "pm/dev text variants, dependencies, scan status (state, enabled, last_scanned_at)."
            ),
            "parameters": {
                "type": "object",
                "properties": {"module_id": {"type": "integer"}},
                "required": ["module_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_dependencies",
            "description": "Get what a module depends on, and what other modules depend on it.",
            "parameters": {
                "type": "object",
                "properties": {"module_id": {"type": "integer"}},
                "required": ["module_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_module_findings",
            "description": (
                "Get a module's real quality-check findings (check_type, severity, file path, line, message) -- "
                "use this to cite the specific file/line/reason behind a claim like 'why does this module have a "
                "hardcoded_secret finding?' or 'what quality issues does this module have?'. Optionally filter to "
                "one check_type. Returns found=false if the module doesn't exist, and an empty list if it has no "
                "findings (or none of that check_type)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "module_id": {"type": "integer"},
                    "check_type": {"type": "string", "description": "Optional, e.g. 'hardcoded_secret'"},
                },
                "required": ["module_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_similar_modules",
            "description": (
                "Find other modules whose stored content is semantically similar to this one -- likely "
                "redundant/duplicate integrations (e.g. two modules both doing Klaviyo). Fleet-wide, not limited "
                "to this module's own store; excludes modules from the same vendor/package. Returns found=false "
                "if the module doesn't exist, and an empty list if it hasn't been analyzed/embedded yet or "
                "nothing is similar enough."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "module_id": {"type": "integer"},
                    "limit": {"type": "integer", "description": "Max results, default 5"},
                },
                "required": ["module_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_module_history",
            "description": (
                "Get a module's own change history: one entry per scan that actually changed something "
                "(hash, state, enabled status, or quality-finding counts), newest first. Use for 'what changed "
                "in this module recently?' or 'is this module getting better or worse?'. Returns found=false if "
                "the module doesn't exist, and an empty list if nothing has changed since its first scan."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "module_id": {"type": "integer"},
                    "limit": {"type": "integer", "description": "Max entries, default 10"},
                },
                "required": ["module_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_module_dependency_graph",
            "description": (
                "Get the dependency graph centered on a module: module.xml dependencies and di.xml preference/"
                "plugin relationships, expanded breadth-first up to `depth` hops. Use for 'what does this module "
                "depend on, transitively?' or 'show me the dependency graph'. An unresolved class (core/unscanned) "
                "becomes an external leaf node, never a guess. Returns found=false if the module doesn't exist."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "module_id": {"type": "integer"},
                    "depth": {"type": "integer", "description": "1-3 hops, default 1"},
                },
                "required": ["module_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_removal_impact",
            "description": (
                "For one named module: every other module that would break if it were disabled or removed -- "
                "walks module.xml dependencies and di.xml preference/plugin relationships in REVERSE (who "
                "points at this module), transitively up to `max_depth` hops. Use for 'what depends on X', "
                "'what breaks if I remove/disable X', or 'what's the blast radius of removing X'. Distinct from "
                "get_module_dependency_graph (that walks FORWARD: what this module itself depends on), from "
                "get_dependencies (direct, one-hop only, module.xml only), and from "
                "recommend_module_cleanup's deprecation_candidates (a fleet-wide scan for modules with ZERO "
                "incoming edges, not one named module's full impact set). Every real dependent counts "
                "regardless of its own enabled state. Also returns direct_code_dependents: modules whose classes "
                "take one of this module's classes in their constructor -- real code usage that module.xml "
                "often doesn't declare. Those are ONE hop only and never walked further (constructor links "
                "between modules form cycles, so a transitive walk would report nearly every module); present "
                "them as a separate list, with an example class each. Returns found=false if the module doesn't "
                "exist; check `truncated` -- if true, the transitive impact set is incomplete."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "module_id": {"type": "integer"},
                    "max_depth": {"type": "integer", "description": "Max BFS hops, default 10"},
                },
                "required": ["module_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_duplicate_module_pairs",
            "description": (
                "Fleet-wide: every pair of modules whose stored content is semantically similar but aren't the "
                "same vendor/package -- likely redundant integrations across the whole fleet, not scoped to one "
                "module. Use for 'which modules across the fleet look like duplicates?', distinct from "
                "find_similar_modules (which is scoped to one given module). Always returns a list, possibly "
                "empty if nothing has been embedded yet or nothing is similar enough."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "min_similarity": {"type": "number", "description": "0-1, default 0.5"},
                    "limit": {"type": "integer", "description": "Max pairs, default 20"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recommend_module_cleanup",
            "description": (
                "Fleet-wide cleanup recommendations, two kinds: merge_candidates (modules that look like "
                "duplicate/redundant integrations, same as find_duplicate_module_pairs) and "
                "deprecation_candidates (modules that are disabled AND nothing else in the fleet still "
                "references them -- no module sequences after them, overrides one of their classes, or "
                "plugs into one of their classes). Use for 'which modules should we deprecate/merge/"
                "consolidate?'. Each deprecation candidate's finding_counts is context only, never the "
                "reason it's listed -- a module with many findings needs fixing, not necessarily removing."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "min_similarity": {"type": "number", "description": "0-1, default 0.5"},
                    "limit": {"type": "integer", "description": "Max candidates per kind, default 10"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_module_version_drift",
            "description": (
                "Fleet-wide: modules installed under more than one repo_root (store), e.g. a shared in-house "
                "module deployed to several stores, or the same third-party module repeated across the fleet. "
                "Use for 'is this module installed with different versions across my stores?' or 'do we have "
                "version drift?'. version_drift is based on each store's content hash, not setup_version alone "
                "-- it also catches real code changes a store never bumped setup_version for. enabled is "
                "per-store: the same module can be enabled in one store and disabled in another. Without name it "
                "lists only modules that differ between stores; pass name (part of a module name) to check a given "
                "module, which is then listed even when it is the same everywhere. shared_total and drift_total "
                "count the whole fleet, matching_total this list; use limit (at most 50) and offset for more."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_by_event",
            "description": (
                "Find which observers listen to a given Magento event name. Matches are capped at "
                f"{_IDENTIFIER_MATCH_LIMIT}; check the `truncated` field in the result -- if true, this "
                "list is incomplete and you must say so rather than presenting it as exhaustive, or ask "
                "for a more specific event_name."
            ),
            "parameters": {
                "type": "object",
                "properties": {"event_name": {"type": "string"}},
                "required": ["event_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_by_fact",
            "description": (
                "Find which module owns a parsed structural fact, when the module isn't known yet: "
                "kind=db_table (match on table name, e.g. 'sales_order'), webapi_route (match on REST URL, "
                "e.g. '/V1/carts'), config_path (match on admin config path section/group/field, e.g. "
                "'payment/klarna'), cron_job (match on cron job name or its class), layout_handle (match on layout "
                "page handle, e.g. 'checkout_index_index'; one row per module and area with counts of blocks it "
                "declares/references/removes/moves there), layout_element (match on layout block/container name, "
                "e.g. 'product.info.sku'; one row per operation: declare_block/declare_container/reference/"
                "remove/move, with target = block class or move destination), extension_attribute (match on the "
                "attribute code or the data interface it extends, e.g. 'delivery_date' or 'OrderInterface'). "
                "Substring match, case-"
                f"insensitive. Matches are capped at {_IDENTIFIER_MATCH_LIMIT}; if `truncated` is true the list "
                "is incomplete and you must say so rather than presenting it as exhaustive."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(_FACT_KINDS)},
                    "query": {"type": "string"},
                },
                "required": ["kind", "query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_by_class",
            "description": (
                "Find where a class/interface is defined, what overrides it (di.xml preference), what plugins "
                "intercept it, what it is itself a plugin for, and which classes take it in their constructor "
                "(injected_by -- also matches Magento's generated XFactory/X\\Proxy). Accepts a partial FQCN or "
                "class name. Each "
                f"result list is capped at {_IDENTIFIER_MATCH_LIMIT}; check its matching `..._truncated` field -- "
                "if true, that list is incomplete and you must say so rather than presenting it as exhaustive, "
                "or ask for a more specific identifier."
            ),
            "parameters": {
                "type": "object",
                "properties": {"identifier": {"type": "string"}},
                "required": ["identifier"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": (
                "Read the stored summary/source for one file (or a plugin/observer method) of a module, for "
                "citation. Returns found=false if nothing is stored for that exact path."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "module_id": {"type": "integer"},
                    "relative_path": {"type": "string"},
                },
                "required": ["module_id", "relative_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_modules",
            "description": (
                "Enumerate modules by tag/integration/status/enabled/check_type, with total count and pagination. "
                "Use for counting/enumeration questions ('how many payment modules', 'which modules have a known "
                "CVE', 'show modules with failing PHPUnit tests') where top-k search can't guarantee completeness. "
                "check_type is one of: composer_completeness, deprecated_annotation, hardcoded_secret, "
                "security_advisory (known CVEs), abandoned_dependency, outdated_dependency, phpstan_error, "
                "phpmd_issue, phpcs_violation, php_compat_issue, magento_php_incompatible, magento_version_blocker, "
                "plugin_conflict, phpmetrics_issue, composer_conflict, webapi_route_conflict, db_schema_conflict, "
                "circular_dependency, license_risk, phpunit_failure, preference_conflict, cron_job_conflict, "
                "graphql_field_conflict, acl_resource_conflict, missing_acl, indexer_id_conflict, "
                "view_id_conflict, route_id_conflict, frontname_conflict, virtual_type_conflict, "
                "widget_id_conflict, menu_item_id_conflict, cache_type_conflict, email_template_id_conflict, "
                "layout_removed_element_used, layout_move_conflict, extension_attribute_type_conflict, "
                "undeclared_dependency. "
                "When check_type is set, each returned module also has a finding_count for that specific check_type."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "integration": {"type": "string"},
                    "status": {"type": "string"},
                    "enabled": {"type": "boolean"},
                    "check_type": {"type": "string"},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                },
                "required": [],
            },
        },
    },
]
