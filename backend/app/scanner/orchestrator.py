import asyncio
import logging
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import ColumnElement, delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import engine
from app.models import (
    AclResource,
    Chunk,
    ComposerPackageRequirement,
    ConfigField,
    CronJob,
    DbColumn,
    DbTable,
    DiPlugin,
    DiPreference,
    DiVirtualType,
    EventObserver,
    FileAnalysis,
    FileHash,
    GraphQlField,
    Module,
    ModuleCacheType,
    ModuleDependency,
    ModuleEmailTemplate,
    ModuleExtensionAttribute,
    ModuleHistorySnapshot,
    ModuleIndexer,
    ModuleLayoutOp,
    ModuleMenuItem,
    ModuleMview,
    ModuleQualityFinding,
    ModuleRemoval,
    ModuleRoute,
    ModuleWidget,
    PhpClass,
    PhpClassMethod,
    QueueBinding,
    WebapiRoute,
)
from app.scanner.abandoned_dependencies import check_abandoned_outdated
from app.scanner.acl_conflicts import AclResourceRow, detect_acl_resource_conflicts
from app.scanner.acl_xml import parse_acl_xml
from app.scanner.admin_acl import find_missing_acl
from app.scanner.alerts import send_quality_alert
from app.scanner.cache_type_conflicts import CacheTypeRow, detect_cache_type_conflicts
from app.scanner.cache_xml import parse_cache_xml
from app.scanner.circular_dependencies import ModuleDependencyRow, detect_circular_dependencies
from app.scanner.composer_conflicts import ComposerRequirementRow, detect_composer_conflicts
from app.scanner.composer_json import composer_completeness_findings, parse_composer_json
from app.scanner.config_php import parse_config_php
from app.scanner.cron_conflicts import CronJobRow, detect_cron_job_conflicts
from app.scanner.crontab_xml import parse_crontab_xml
from app.scanner.db_schema_conflicts import DbColumnRow, detect_db_schema_conflicts
from app.scanner.db_schema_xml import parse_db_schema_xml
from app.scanner.deprecated_scanner import scan_deprecated_annotations
from app.scanner.di_xml import parse_module_di
from app.scanner.discovery import find_modules, is_safe_to_read, read_module_source_files
from app.scanner.dto import (
    AclResourceEntry,
    CacheTypeEntry,
    ComposerResult,
    ConfigFieldEntry,
    CronJobEntry,
    DbColumnEntry,
    DbTableEntry,
    DiscoveredModule,
    DiXmlResult,
    EmailTemplateEntry,
    EventObserverEntry,
    ExtensionAttributeEntry,
    GraphQlFieldEntry,
    IndexerEntry,
    LayoutOpEntry,
    MenuItemEntry,
    ModuleXmlResult,
    MviewEntry,
    PendingAnalysisJob,
    PhpClassEntry,
    QualityFinding,
    QueueBindingEntry,
    RouteEntry,
    TestExecutionResult,
    WebapiRouteEntry,
    WidgetEntry,
)
from app.scanner.email_template_conflicts import (
    EmailTemplateRow,
    detect_email_template_id_conflicts,
)
from app.scanner.email_templates_xml import parse_email_templates_xml
from app.scanner.events_xml import parse_module_events
from app.scanner.extension_attribute_conflicts import (
    ExtensionAttributeRow,
    detect_extension_attribute_type_conflicts,
)
from app.scanner.extension_attributes_xml import parse_extension_attributes_xml
from app.scanner.graphql_conflicts import GraphQlFieldRow, detect_graphql_field_conflicts
from app.scanner.graphql_schema import parse_graphql_schema
from app.scanner.hashing import (
    aggregate_hash,
    compute_module_file_hashes,
    diff_file_hashes,
    phpcs_rules_hash,
)
from app.scanner.history import write_history_snapshots
from app.scanner.indexer_conflicts import IndexerRow, detect_indexer_conflicts
from app.scanner.indexer_xml import parse_indexer_xml
from app.scanner.installed_versions import parse_installed_versions
from app.scanner.layout_conflicts import (
    LayoutOpRow,
    detect_layout_move_conflicts,
    detect_layout_removed_element_used,
)
from app.scanner.layout_xml import parse_module_layouts
from app.scanner.license_check import check_license_risk
from app.scanner.magento_upgrade import check_magento_upgrade_readiness
from app.scanner.menu_conflicts import MenuItemRow, detect_menu_item_id_conflicts
from app.scanner.menu_xml import parse_menu_xml
from app.scanner.module_xml import InvalidModuleXmlError, parse_module_xml
from app.scanner.multi_store import find_store_roots
from app.scanner.mview_conflicts import MviewRow, detect_mview_conflicts
from app.scanner.mview_xml import parse_mview_xml
from app.scanner.php_analyzer_client import (
    PHP_TOOL_CHECK_TYPES,
    check_php_static_analysis,
    check_php_unit_tests,
)
from app.scanner.php_classes import catalog_module_classes
from app.scanner.php_parse_cache import lookup_cached_entries, store_parsed_entries
from app.scanner.plugin_conflicts import PluginRow, detect_plugin_conflicts
from app.scanner.preference_conflicts import PreferenceRow, detect_preference_conflicts
from app.scanner.queue_config import parse_queue_config
from app.scanner.readme_check import has_readme
from app.scanner.route_conflicts import (
    RouteRow,
    detect_frontname_conflicts,
    detect_route_id_conflicts,
)
from app.scanner.routes_xml import parse_routes_xml
from app.scanner.secrets_scanner import scan_hardcoded_secrets
from app.scanner.security_advisories import check_security_advisories
from app.scanner.system_xml import parse_system_xml
from app.scanner.test_presence import has_tests
from app.scanner.undeclared_dependencies import (
    ClassDependencyRow,
    ModuleDeclarations,
    detect_undeclared_dependencies,
)
from app.scanner.virtual_type_conflicts import VirtualTypeRow, detect_virtual_type_conflicts
from app.scanner.webapi_conflicts import WebapiRouteRow, detect_webapi_route_conflicts
from app.scanner.webapi_xml import parse_webapi_xml
from app.scanner.widget_conflicts import WidgetRow, detect_widget_id_conflicts
from app.scanner.widget_xml import parse_widget_xml
from app.search.code_dependencies import NOT_TEST_CODE
from app.tasks.queue import analyze_job_id, get_arq_pool

logger = logging.getLogger(__name__)


class ScanAlreadyInProgressError(RuntimeError):
    """Raised when another scan of the same repo_root is already running."""


# check_types whose result depends only on this module's own files -- safe to
# skip recomputing when diff.is_empty() (see _persist_module). Every other
# check_type (security_advisory, abandoned_dependency, outdated_dependency,
# magento_php_incompatible, magento_version_blocker, plugin_conflict) depends
# on external/fleet-wide data that can change independently of this module's
# own code, so those are never skipped this way.
_FILE_HASH_DEPENDENT_CHECK_TYPES = (
    "composer_completeness",
    "deprecated_annotation",
    "phpstan_error",
    "phpmd_issue",
    "phpcs_violation",
    "php_compat_issue",
    # Added later than the other check_php_static_analysis findings above
    # (PhpMetrics shipped after this tuple did) and originally missed here --
    # see the "phpmetrics_issue findings silently wiped" regression note.
    "phpmetrics_issue",
    # Purely a function of composer.json's own license field, same as
    # composer_completeness above.
    "license_risk",
    # A module's own Test/Unit/ result is purely a function of its own code,
    # same as every check_php_static_analysis finding above -- same reason.
    "phpunit_failure",
)

# Replaced by _persist_conflict_findings once every module of the store is saved.
# Until then the old ones stay: a scan that ends early (a closed browser tab) would
# otherwise leave the store without them until the next complete scan.
_CROSS_MODULE_CHECK_TYPES = (
    "acl_resource_conflict",
    "cache_type_conflict",
    "circular_dependency",
    "composer_conflict",
    "cron_job_conflict",
    "db_schema_conflict",
    "email_template_id_conflict",
    "extension_attribute_type_conflict",
    "frontname_conflict",
    "graphql_field_conflict",
    "indexer_id_conflict",
    "layout_move_conflict",
    "layout_removed_element_used",
    "menu_item_id_conflict",
    "plugin_conflict",
    "preference_conflict",
    "route_id_conflict",
    "undeclared_dependency",
    "view_id_conflict",
    "virtual_type_conflict",
    "webapi_route_conflict",
    "widget_id_conflict",
)


@dataclass
class ModuleScanOutcome:
    name: str
    status: str  # "created" | "updated" | "error"
    state: str = "pending"
    classes: int = 0
    plugins: int = 0
    observers: int = 0
    files_added: int = 0
    files_changed: int = 0
    files_removed: int = 0
    warnings: list[str] = field(default_factory=list)
    module_id: int | None = None
    module_current_hash: str | None = None
    pending_file_count: int = 0
    rebuild_search_index: bool = False
    php_checks_not_run: list[str] = field(default_factory=list)
    unreadable_folders: list[str] = field(default_factory=list)
    packages_not_checked: set[str] = field(default_factory=set)
    magento_release_not_checked: bool = False


@dataclass
class ScanResult:
    repo_root: str
    modules_found: int = 0
    modules_created: int = 0
    modules_updated: int = 0
    classes_total: int = 0
    plugins_total: int = 0
    observers_total: int = 0
    tasks_enqueued: int = 0
    warnings: list[str] = field(default_factory=list)
    modules: list[ModuleScanOutcome] = field(default_factory=list)
    stores_scanned: int = 1


@dataclass
class _ParsedModule:
    discovered: DiscoveredModule
    module_xml: ModuleXmlResult
    composer: ComposerResult | None
    di: DiXmlResult
    events: list[EventObserverEntry]
    graphql: list[GraphQlFieldEntry]
    cron_jobs: list[CronJobEntry]
    webapi_routes: list[WebapiRouteEntry]
    config_fields: list[ConfigFieldEntry]
    db_tables: list[DbTableEntry]
    db_columns: list[DbColumnEntry]
    queue_bindings: list[QueueBindingEntry]
    acl_resources: list[AclResourceEntry]
    indexers: list[IndexerEntry]
    mviews: list[MviewEntry]
    routes: list[RouteEntry]
    widgets: list[WidgetEntry]
    layout_ops: list[LayoutOpEntry]
    extension_attributes: list[ExtensionAttributeEntry]
    menu_items: list[MenuItemEntry]
    cache_types: list[CacheTypeEntry]
    email_templates: list[EmailTemplateEntry]


def _composer_json_of(d: DiscoveredModule) -> Path:
    """The module's own composer.json, or its package's: a Composer package can keep
    one or more modules in a subfolder (vendor/smile/elasticsuite/src/module-*)."""
    own = d.root / "composer.json"
    parts = d.relative_path.parts
    if own.is_file() or parts[:1] != ("vendor",) or len(parts) <= 3:
        return own
    return d.root.parents[len(parts) - 4] / "composer.json"


def _parse_module(d: DiscoveredModule) -> _ParsedModule:
    """Phase A's per-module parsing: module.xml/composer.json/di.xml/etc., all
    synchronous lxml parses and small file reads. Run via asyncio.to_thread by
    the caller so one module's disk I/O doesn't stall every other concurrent
    coroutine (other modules' DB work, SSE progress streaming) -- the same
    reasoning Phase B already applies to its own blocking calls further down.
    """
    module_xml = parse_module_xml(d.root / "etc" / "module.xml")
    composer = parse_composer_json(_composer_json_of(d))
    di = parse_module_di(d.root / "etc")
    events = parse_module_events(d.root / "etc")
    graphql = parse_graphql_schema(d.root / "etc" / "schema.graphqls")
    cron_jobs = parse_crontab_xml(d.root / "etc" / "crontab.xml")
    webapi_routes = parse_webapi_xml(d.root / "etc" / "webapi.xml")
    config_fields = parse_system_xml(d.root / "etc" / "adminhtml" / "system.xml")
    db_tables, db_columns = parse_db_schema_xml(d.root / "etc" / "db_schema.xml")
    queue_bindings = parse_queue_config(
        d.root / "etc" / "communication.xml",
        d.root / "etc" / "queue_topology.xml",
        d.root / "etc" / "queue_consumer.xml",
    )
    acl_resources = parse_acl_xml(d.root / "etc" / "acl.xml")
    indexers = parse_indexer_xml(d.root / "etc" / "indexer.xml")
    mviews = parse_mview_xml(d.root / "etc" / "mview.xml")
    routes = [
        *parse_routes_xml(d.root / "etc" / "frontend" / "routes.xml", "frontend"),
        *parse_routes_xml(d.root / "etc" / "adminhtml" / "routes.xml", "adminhtml"),
    ]
    widgets = parse_widget_xml(d.root / "etc" / "widget.xml")
    layout_ops = parse_module_layouts(d.root)
    extension_attributes = parse_extension_attributes_xml(d.root / "etc" / "extension_attributes.xml")
    menu_items = parse_menu_xml(d.root / "etc" / "adminhtml" / "menu.xml")
    cache_types = parse_cache_xml(d.root / "etc" / "cache.xml")
    email_templates = parse_email_templates_xml(d.root / "etc" / "email_templates.xml")
    return _ParsedModule(
        discovered=d,
        module_xml=module_xml,
        composer=composer,
        di=di,
        events=events,
        graphql=graphql,
        cron_jobs=cron_jobs,
        webapi_routes=webapi_routes,
        config_fields=config_fields,
        db_tables=db_tables,
        db_columns=db_columns,
        queue_bindings=queue_bindings,
        acl_resources=acl_resources,
        indexers=indexers,
        mviews=mviews,
        routes=routes,
        widgets=widgets,
        layout_ops=layout_ops,
        extension_attributes=extension_attributes,
        menu_items=menu_items,
        cache_types=cache_types,
        email_templates=email_templates,
    )


async def scan_repository(repo_root: str, session: AsyncSession) -> ScanResult:
    """Non-streaming callers (cron, webhook, CLI, evaluation) — drains
    scan_repository_events() and returns just the final result, same contract
    as before this function grew live progress events.
    """
    result: ScanResult | None = None
    async for event in scan_repository_events(repo_root, session):
        if event["event"] == "done":
            result = event["result"]
    assert result is not None  # "done" is always the generator's last event  # noqa: S101
    return result


async def scan_paths(path: str, session: AsyncSession) -> ScanResult:
    """Non-streaming counterpart to scan_paths_events(), same drain pattern as
    scan_repository().
    """
    result: ScanResult | None = None
    async for event in scan_paths_events(path, session):
        if event["event"] == "done":
            result = event["result"]
    assert result is not None  # "done" is always the generator's last event  # noqa: S101
    return result


async def scan_paths_events(path: str, session: AsyncSession) -> AsyncIterator[dict[str, Any]]:
    """Expands `path` into one or more store/module roots (find_store_roots)
    and scans each in turn — a directory containing several stores side by
    side (e.g. /sites/store-a, /sites/store-b, ...) scans all of them in one
    operation instead of requiring one POST /scan per store. Delegates
    straight to scan_repository_events() unchanged whenever `path` resolves
    to zero or one roots, so every existing single-store call site (cron,
    webhook, CLI, evaluation — none of which call this new function anyway,
    only the interactive POST /scan[/stream] routes do) keeps behaving
    identically; this function is additive, not a replacement.
    """
    discovered_roots = find_store_roots(Path(path).resolve())

    # find_store_roots() enumerates path.iterdir() and follows symlinks (Path.is_dir()
    # resolves them) — a child that's a symlink to somewhere outside the configured
    # scan roots would otherwise bypass the one containment check the API layer makes
    # against the top-level requested `path`, since that check never sees these
    # dynamically-discovered children. Re-validate each one here, at the point they're
    # actually expanded, rather than trusting every call site to re-check.
    roots = [root for root in discovered_roots if settings.is_within_scan_roots(str(root))]
    skipped_roots = [root for root in discovered_roots if root not in roots]

    if len(roots) <= 1 and not skipped_roots:
        async for event in scan_repository_events(path, session):
            yield event
        return

    combined = ScanResult(repo_root=path, stores_scanned=len(roots))
    for root in skipped_roots:
        combined.warnings.append(
            f"skipped {root.name}: resolves outside the configured scan roots (possible symlink escape)"
        )
    for index, root in enumerate(roots, start=1):
        yield {"event": "store", "name": root.name, "index": index, "total": len(roots)}
        try:
            async for event in scan_repository_events(str(root), session):
                if event["event"] == "done":
                    store_result: ScanResult = event["result"]
                    combined.modules_found += store_result.modules_found
                    combined.modules_created += store_result.modules_created
                    combined.modules_updated += store_result.modules_updated
                    combined.classes_total += store_result.classes_total
                    combined.plugins_total += store_result.plugins_total
                    combined.observers_total += store_result.observers_total
                    combined.tasks_enqueued += store_result.tasks_enqueued
                    combined.warnings.extend(f"[{root.name}] {w}" for w in store_result.warnings)
                    combined.modules.extend(store_result.modules)
                else:
                    yield event
        except ScanAlreadyInProgressError:
            # Same "another trigger got there first, not a failure" treatment
            # every other caller of scan_repository_events/scan_repository
            # gives this exception (jobs.py, the API routes, the CLI) --
            # one locked store (e.g. a concurrent nightly cron run) must not
            # abort the stores that weren't locked and could scan fine.
            combined.warnings.append(f"skipped {root.name}: a scan of this store is already in progress")
    yield {"event": "done", "result": combined}


@asynccontextmanager
async def _store_lock(repo_root: str) -> AsyncIterator[None]:
    """One scan or removal of a store at a time, in every process."""
    # A session-level advisory lock is tied to one specific physical
    # connection — but AsyncSession checks out a *new* connection from the
    # pool for each transaction it begins (autobegin after every commit()),
    # and this generator commits once per module. Acquiring the lock through
    # `session` and releasing it through `session` later is therefore not
    # reliably the same connection: pg_advisory_unlock silently returns
    # false (lock not actually held by the caller) and the lock leaks onto
    # whatever connection originally acquired it, now idle in the pool.
    # Confirmed empirically (debug logging on a real failing test run) before
    # this fix. A connection obtained directly from the engine is pinned to
    # one physical connection for its whole scope, unlike a Session — use
    # that, dedicated solely to the lock, independent of whatever connections
    # `session` itself churns through for the actual scan work.
    async with engine.connect() as lock_connection:
        lock_key = {"repo_root": repo_root}
        lock_acquired = await lock_connection.scalar(
            text("SELECT pg_try_advisory_lock(hashtextextended(:repo_root, 0))"), lock_key
        )
        if not lock_acquired:
            raise ScanAlreadyInProgressError(f"a scan of {repo_root} is already in progress")

        try:
            yield
        finally:
            await lock_connection.scalar(
                text("SELECT pg_advisory_unlock(hashtextextended(:repo_root, 0))"), lock_key
            )


async def scan_repository_events(repo_root: str, session: AsyncSession) -> AsyncIterator[dict[str, Any]]:
    """The actual scan — a generator so a streaming caller (POST /scan/stream)
    can show live progress. Commits per module rather than once at the end
    specifically so that progress is real: a module is only visible to any
    other query (including the UI's own) once its own commit lands, not when
    the whole scan finishes. That rules out the transaction-scoped advisory
    lock this used before (pg_try_advisory_xact_lock releases at the first
    commit) — pg_try_advisory_lock/pg_advisory_unlock is session-scoped
    instead, held for the generator's whole lifetime regardless of how many
    commits happen in between, and auto-released by Postgres if the
    connection terminates uncleanly.
    """
    root = Path(repo_root).resolve()

    async with _store_lock(str(root)):
        async for event in _run_scan(root, session):
            yield event


async def remove_store(repo_root: str, session: AsyncSession) -> int:
    """Delete a store with everything known about it, and return how many modules
    it had. For one whose folder was moved or deleted: a scan can't tell that apart
    from a volume that isn't mounted, so it never does this by itself."""
    async with _store_lock(repo_root):
        # Every child table references modules.id with ON DELETE CASCADE.
        removed = await session.scalars(delete(Module).where(Module.repo_root == repo_root).returning(Module.id))
        module_count = len(removed.all())
        await session.execute(delete(ModuleRemoval).where(ModuleRemoval.repo_root == repo_root))
        await session.commit()
    return module_count


# A Postgres deadlock (SQLSTATE 40P01) is transient by construction -- see
# the retry loop in _run_scan below. 2 attempts, not more: a deadlock that
# survives one immediate retry is very unlikely to be transient contention
# and more likely a real, persistent lock-ordering problem worth surfacing
# as a real module failure rather than silently retried forever.
_MAX_MODULE_PERSIST_ATTEMPTS = 2


def _is_deadlock(exc: BaseException) -> bool:
    return getattr(getattr(exc, "orig", None), "sqlstate", None) == "40P01"


def _drop_duplicate_modules(
    parsed: list[_ParsedModule], installed_versions: dict[str, str]
) -> tuple[list[_ParsedModule], list[tuple[_ParsedModule, _ParsedModule]]]:
    """Keep one copy per module name; return the kept modules and (dropped, kept) pairs.

    A module is stored by its name, so two copies (e.g. a leftover directory in
    vendor/ after a package was renamed) would overwrite each other on every
    scan and be analyzed, and billed, again each time. The copy Composer
    installed is the one Magento loads, so it wins; otherwise the first path does,
    which only has to be the same on every scan.
    """

    def preference(pm: _ParsedModule) -> tuple[bool, str]:
        installed = pm.composer is not None and pm.composer.name in installed_versions
        return (not installed, str(pm.discovered.relative_path))

    kept: dict[str, _ParsedModule] = {}
    for pm in sorted(parsed, key=preference):
        kept.setdefault(pm.module_xml.name, pm)
    duplicates = [(pm, kept[pm.module_xml.name]) for pm in parsed if kept[pm.module_xml.name] is not pm]
    return [pm for pm in parsed if kept[pm.module_xml.name] is pm], duplicates


async def _run_scan(root: Path, session: AsyncSession) -> AsyncIterator[dict[str, Any]]:
    result = ScanResult(repo_root=str(root))

    discovered = find_modules(root)
    result.modules_found = len(discovered)
    yield {"event": "discovered", "total": len(discovered)}

    config_map = parse_config_php(root / "app" / "etc" / "config.php")
    installed_versions = parse_installed_versions(root)

    # Phase A: parse module.xml/composer.json/di.xml/events.xml/crontab.xml for every module,
    # and build global plugin/observer class sets — a plugin's class can live in
    # a different module than the one declaring it in di.xml. This has to finish
    # for every module before Phase B persists any of them, so it can't be folded
    # into one per-module pass.
    parsed: list[_ParsedModule] = []
    all_plugin_classes: set[str] = set()
    all_observer_classes: set[str] = set()
    unparsed_paths: set[str] = set()
    processed = 0

    for d in discovered:
        try:
            # Off the event loop: ~20 lxml parses and file reads per module,
            # strictly more blocking I/O than Phase B's single to_thread call
            # below, so it gets the same treatment for the same reason.
            pm = await asyncio.to_thread(_parse_module, d)
        except (InvalidModuleXmlError, OSError) as exc:
            # OSError: each parser already checks .is_file() before reading, but a
            # permission error or a race (file removed/replaced between that check
            # and the read) still raises OSError uncaught — without this, it would
            # abort scanning every remaining module in the store, not just this one.
            message = f"{d.relative_path}: {exc}"
            result.warnings.append(message)
            unparsed_paths.add(str(d.relative_path))
            processed += 1
            yield {
                "event": "module",
                "name": str(d.relative_path),
                "status": "error",
                "index": processed,
                "total": len(discovered),
                "warning": message,
            }
            continue

        parsed.append(pm)

    parsed, duplicates = _drop_duplicate_modules(parsed, installed_versions)
    for dropped, kept in duplicates:
        message = (
            f"{dropped.discovered.relative_path}: skipped, {dropped.module_xml.name} is also in "
            f"{kept.discovered.relative_path} — Magento can only load one copy"
        )
        result.warnings.append(message)
        processed += 1
        yield {
            "event": "module",
            "name": str(dropped.discovered.relative_path),
            "status": "error",
            "index": processed,
            "total": len(discovered),
            "warning": message,
        }

    for pm in parsed:
        all_plugin_classes.update(p.plugin_class for p in pm.di.plugins)
        all_observer_classes.update(e.observer_class for e in pm.events)

    # Phase B: catalog PHP classes, diff file hashes, and persist each module in
    # its own savepoint, committing immediately after — so it's visible to any
    # other query right away, and so one module's quality-check calls (real HTTP
    # to php-analyzer/Packagist/GitHub) don't gate visibility of every module
    # scanned before it.
    tasks_enqueued = 0

    for pm in parsed:
        outcome = ModuleScanOutcome(name=pm.module_xml.name, status="updated")
        module_job_specs: list[PendingAnalysisJob] = []
        for attempt in range(1, _MAX_MODULE_PERSIST_ATTEMPTS + 1):
            try:
                async with session.begin_nested():
                    await _persist_module(
                        session,
                        root,
                        pm,
                        config_map,
                        installed_versions,
                        all_plugin_classes,
                        all_observer_classes,
                        outcome,
                        module_job_specs,
                    )
                await session.commit()
                break
            except Exception as exc:
                # The savepoint's own __aexit__ already rolled back the
                # savepoint itself on the way out, but a DBAPI-level error
                # (a deadlock in particular -- confirmed directly against a
                # real 751-module store under concurrent scan activity) can
                # leave the session's outer transaction/connection unusable
                # for whatever runs next, surfacing later as an unrelated-
                # looking PendingRollbackError on the *next* module or on
                # Phase C's own advisory-lock release. An explicit
                # session-level rollback here, for every failure not just
                # deadlocks, is what actually clears that -- confirmed this
                # is what the retry below needs to even be able to succeed.
                await session.rollback()
                if _is_deadlock(exc) and attempt < _MAX_MODULE_PERSIST_ATTEMPTS:
                    # A Postgres deadlock is transient by nature -- one of
                    # the two transactions involved is always the one
                    # Postgres picks to abort, and it almost always succeeds
                    # on an immediate retry rather than needing to wait for
                    # the *next whole scan* to self-heal this one module.
                    logger.warning(
                        "scan_repository: deadlock persisting %s, retrying (attempt %d/%d)",
                        pm.module_xml.name,
                        attempt,
                        _MAX_MODULE_PERSIST_ATTEMPTS,
                    )
                    module_job_specs = []
                    continue
                outcome.status = "error"
                message = f"{pm.module_xml.name}: {exc}"
                outcome.warnings.append(message)
                # A per-module failure was previously only visible on
                # ModuleScanOutcome.warnings, which the UI doesn't list — only
                # the scan-level ScanResult.warnings list is shown, so a scan
                # where every module fails looked like a silent "0 created, 0
                # updated" success instead of a clear error. Surface it at both
                # levels, and log the full traceback server-side since str(exc)
                # alone can be uninformative for some exception types.
                result.warnings.append(message)
                logger.exception("scan_repository: failed to persist module %s", pm.module_xml.name)
                module_job_specs = []
                break

        if outcome.status == "created":
            result.modules_created += 1
        elif outcome.status == "updated":
            result.modules_updated += 1
        result.classes_total += outcome.classes
        result.plugins_total += outcome.plugins
        result.observers_total += outcome.observers
        result.modules.append(outcome)

        # Only enqueue jobs after this module's own commit has succeeded — a
        # job must never reference module/file state that didn't actually
        # get persisted.
        if module_job_specs:
            pool = await get_arq_pool()
            for job in module_job_specs:
                job_id = analyze_job_id(
                    job.module_id, job.module_current_hash, job.relative_path, job.content_hash
                )
                await pool.enqueue_job(
                    "analyze_file", job.module_id, job.relative_path, job.content_hash, job.module_current_hash,
                    _job_id=job_id,
                )
            tasks_enqueued += len(module_job_specs)

        # A removal-only diff (files deleted, nothing added/changed) leaves
        # pending_file_count at 0 with no analyze_file job to ever decrement
        # it to 0 and trigger synthesize_module — enqueue synthesize_module
        # directly so the module doc gets regenerated and stale chunks for
        # the deleted files get purged (embed_chunks rebuilds a module's
        # chunks from scratch every run) instead of the module staying stuck
        # in "pending" forever.
        if outcome.status != "error" and outcome.state == "pending" and outcome.pending_file_count == 0:
            pool = await get_arq_pool()
            await pool.enqueue_job(
                "synthesize_module",
                outcome.module_id,
                outcome.module_current_hash,
                _job_id=f"synthesize:{outcome.module_id}:{outcome.module_current_hash}",
            )

        if outcome.status != "error" and outcome.rebuild_search_index:
            pool = await get_arq_pool()
            await pool.enqueue_job(
                "embed_chunks",
                outcome.module_id,
                outcome.module_current_hash,
                _job_id=f"embed:{outcome.module_id}:{outcome.module_current_hash}",
            )
            tasks_enqueued += 1

        processed += 1
        yield {
            "event": "module",
            "name": outcome.name,
            "status": outcome.status,
            "index": processed,
            "total": len(discovered),
            "warning": outcome.warnings[0] if outcome.warnings else None,
        }

    removal_ids = await _remove_modules_gone_from_disk(
        session, root, {pm.module_xml.name for pm in parsed}, unparsed_paths, bool(discovered), result
    )

    # Phase C: cross-module plugin-conflict detection. Needs every scanned
    # module's di_plugins *and* php_class_methods already committed (a
    # plugin's class, and therefore which method(s) it actually hooks, can
    # live in a different module than the one declaring the plugin in
    # di.xml — same reason Phase A/B split exists for role-flagging), so
    # this can only run after the per-module loop above, not folded into it.
    # It also recomputes across the *whole* repo_root's already-persisted
    # modules, not just the ones in this scan, so a single-module scan still
    # catches a conflict against a module scanned previously.
    disabled_plugins = {
        plugin
        for pm in parsed
        if (config_map or {}).get(pm.module_xml.name) is not False
        for plugin in pm.di.disabled_plugins
    }
    await _detect_and_persist_plugin_conflicts(session, root, disabled_plugins)
    # Same reasoning as plugin-conflict detection above: needs every scanned
    # module's composer_package_requirements already committed, recomputes
    # across the whole repo_root's already-persisted modules.
    await _detect_and_persist_composer_conflicts(session, root)
    # Same reasoning again: needs every scanned module's webapi_routes
    # already committed, recomputes across the whole repo_root.
    await _detect_and_persist_webapi_route_conflicts(session, root)
    # Same reasoning again: needs every scanned module's db_columns already
    # committed, recomputes across the whole repo_root.
    await _detect_and_persist_db_schema_conflicts(session, root)
    # Same reasoning again: needs every scanned module's dependencies already
    # committed, recomputes across the whole repo_root.
    await _detect_and_persist_circular_dependencies(session, root)
    # Same reasoning again: needs every scanned module's di_preferences
    # already committed, recomputes across the whole repo_root.
    await _detect_and_persist_preference_conflicts(session, root)
    # Same reasoning again: needs every scanned module's cron_jobs already
    # committed, recomputes across the whole repo_root.
    await _detect_and_persist_cron_job_conflicts(session, root)
    # Same reasoning again: needs every scanned module's graphql_fields
    # already committed, recomputes across the whole repo_root.
    await _detect_and_persist_graphql_field_conflicts(session, root)
    # Same reasoning again: needs every scanned module's acl_resources
    # already committed, recomputes across the whole repo_root.
    await _detect_and_persist_acl_resource_conflicts(session, root)
    # Same reasoning again: needs every scanned module's indexers already
    # committed, recomputes across the whole repo_root.
    await _detect_and_persist_indexer_conflicts(session, root)
    # Same reasoning again: needs every scanned module's mviews already
    # committed, recomputes across the whole repo_root.
    await _detect_and_persist_mview_conflicts(session, root)
    # Same reasoning again: needs every scanned module's routes already
    # committed, recomputes across the whole repo_root.
    await _detect_and_persist_route_id_conflicts(session, root)
    await _detect_and_persist_frontname_conflicts(session, root)
    # Same reasoning again: needs every scanned module's di_virtual_types
    # already committed, recomputes across the whole repo_root.
    await _detect_and_persist_virtual_type_conflicts(session, root)
    # Same reasoning again: needs every scanned module's widgets already
    # committed, recomputes across the whole repo_root.
    await _detect_and_persist_widget_id_conflicts(session, root)
    # Same reasoning again: needs every scanned module's menu_items already
    # committed, recomputes across the whole repo_root.
    await _detect_and_persist_menu_item_id_conflicts(session, root)
    # Same reasoning again: needs every scanned module's cache_types already
    # committed, recomputes across the whole repo_root.
    await _detect_and_persist_cache_type_conflicts(session, root)
    # Same reasoning again: needs every scanned module's email_templates
    # already committed, recomputes across the whole repo_root.
    await _detect_and_persist_email_template_id_conflicts(session, root)
    # Same reasoning again: needs every scanned module's layout_ops already
    # committed, recomputes across the whole repo_root.
    await _detect_and_persist_layout_conflicts(session, root)
    # Same reasoning again: needs every scanned module's extension_attributes
    # already committed, recomputes across the whole repo_root.
    await _detect_and_persist_extension_attribute_conflicts(session, root)
    # Same reasoning again: needs every scanned module's php_classes and
    # dependency declarations already committed, recomputes across the repo.
    await _detect_and_persist_undeclared_dependencies(session, root)

    # Phase 16: module history. Runs last, after every conflict check above,
    # since a module's finding_counts aren't complete until cross-module
    # conflicts involving it have been detected and persisted. Phase 18: the
    # same before/after finding_counts comparison already happening there
    # is also exactly what an alert needs, so it returns any alert-worthy
    # increases found along the way instead of a second pass over the data.
    # In one transaction with the snapshots, so that they share a timestamp and the
    # fleet trend shows one point for this scan.
    await session.execute(
        update(ModuleRemoval).where(ModuleRemoval.id.in_(removal_ids)).values(removed_at=func.now())
    )
    module_alerts = await write_history_snapshots(session, root, settings.alert_check_type_tuple)
    await send_quality_alert(settings.alert_webhook_url, str(root), module_alerts)

    unchecked: dict[str, list[str]] = defaultdict(list)
    for m in result.modules:
        for tool in m.php_checks_not_run:
            unchecked[tool].append(m.name)
    # One line for all tools that failed on the same modules: an unreachable sidecar
    # affects every tool and every module.
    tools_by_modules: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for tool in sorted(unchecked):
        tools_by_modules[tuple(unchecked[tool])].append(tool)
    for module_names, tools in tools_by_modules.items():
        names = ", ".join(module_names[:3]) + (", ..." if len(module_names) > 3 else "")
        result.warnings.append(
            f"PHP checks ({', '.join(tools)}) gave no result for {len(module_names)} module(s): {names}. "
            "Their findings are incomplete; the next scan tries again."
        )

    result.warnings.extend(
        f"{m.name}: no permission to read {', '.join(m.unreadable_folders)}. The files there are left out."
        for m in result.modules
        if m.unreadable_folders
    )

    if any(m.magento_release_not_checked for m in result.modules):
        result.warnings.append(
            "GitHub gave no answer about the latest Magento release. Modules that don't support it may be "
            "missing from the findings; the next scan tries again."
        )

    if packages := sorted(set().union(*(m.packages_not_checked for m in result.modules))):
        result.warnings.append(
            f"Packagist gave no answer for {len(packages)} package(s): {', '.join(packages[:3])}"
            f"{', ...' if len(packages) > 3 else ''}. Known vulnerabilities in them may be missing; "
            "the next scan tries again."
        )

    result.tasks_enqueued = tasks_enqueued
    yield {"event": "done", "result": result}


async def _remove_modules_gone_from_disk(
    session: AsyncSession,
    root: Path,
    found_names: set[str],
    unparsed_paths: set[str],
    anything_discovered: bool,
    result: ScanResult,
) -> list[int]:
    """Delete this store's modules that are no longer on disk, so a removed module
    stops showing up in the catalog, chat and cross-module conflict checks.

    Skipped entirely when discovery found nothing: an empty result is far more
    likely an unmounted volume or a wrong path than a store with every module
    removed. A module whose module.xml failed to parse this time is still on disk
    and is kept.
    """
    if not anything_discovered:
        known = await session.scalar(select(func.count()).where(Module.repo_root == str(root)))
        if known:
            message = (
                f"no modules found in {root}: the {known} known from earlier scans are kept. "
                "If this store is gone, remove it on the Repos page."
            )
            result.warnings.append(message)
            logger.warning(message)  # nobody sees the result of a nightly scan
        return []
    gone = (
        await session.execute(
            select(Module.id, Module.name, Module.created_at).where(
                Module.repo_root == str(root),
                Module.name.notin_(found_names),
                Module.path.notin_(unparsed_paths),
            )
        )
    ).all()
    if not gone:
        return []
    result.warnings.extend(f"removed {name}: no longer found on disk" for _id, name, _created_at in gone)
    gone_ids = [module_id for module_id, _name, _created_at in gone]
    snapshots = await session.execute(
        select(ModuleHistorySnapshot.module_id, ModuleHistorySnapshot.scanned_at, ModuleHistorySnapshot.finding_counts)
        .where(ModuleHistorySnapshot.module_id.in_(gone_ids))
        .order_by(ModuleHistorySnapshot.id)
    )
    history: dict[int, list[Any]] = defaultdict(list)
    for module_id, scanned_at, finding_counts in snapshots:
        history[module_id].append([scanned_at.isoformat(), finding_counts])
    removals = [
        ModuleRemoval(
            repo_root=str(root),
            module_name=name,
            known_since=created_at,
            total_findings=sum(history[module_id][-1][1].values()) if history[module_id] else 0,
            history=history[module_id],
        )
        for module_id, name, created_at in gone
    ]
    session.add_all(removals)
    # Every child table references modules.id with ON DELETE CASCADE.
    await session.execute(delete(Module).where(Module.id.in_(gone_ids)))
    removal_ids = [removal.id for removal in removals]
    await session.commit()
    return removal_ids


def _loaded_by(root: Path) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    """The store's modules that Magento loads, for the cross-module checks: a
    module switched off in app/etc/config.php can't clash with anything. Unknown
    (no config.php, or the module isn't listed there) counts as loaded.
    """
    return Module.repo_root == str(root), Module.enabled.isnot(False)


async def _detect_and_persist_plugin_conflicts(
    session: AsyncSession, root: Path, disabled_plugins: set[tuple[str, str, str]]
) -> None:
    plugin_rows = (
        await session.execute(
            select(
                DiPlugin.module_id,
                Module.name,
                DiPlugin.intercepted_type,
                DiPlugin.plugin_name,
                DiPlugin.plugin_class,
                DiPlugin.sort_order,
                DiPlugin.disabled,
                DiPlugin.area,
            )
            .join(Module, Module.id == DiPlugin.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    plugins = [PluginRow(*row) for row in plugin_rows]

    method_rows = (
        await session.execute(
            select(PhpClass.fqcn, PhpClassMethod.name)
            .join(PhpClassMethod, PhpClassMethod.class_id == PhpClass.id)
            .join(Module, Module.id == PhpClass.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    class_methods: dict[str, set[str]] = defaultdict(set)
    for fqcn, method_name in method_rows:
        class_methods[fqcn].add(method_name)

    findings = detect_plugin_conflicts(plugins, class_methods, disabled_plugins)
    await _persist_conflict_findings(session, root, "plugin_conflict", findings)


async def _detect_and_persist_composer_conflicts(session: AsyncSession, root: Path) -> None:
    requirement_rows = (
        await session.execute(
            select(
                ComposerPackageRequirement.module_id,
                Module.name,
                ComposerPackageRequirement.package_name,
                ComposerPackageRequirement.constraint,
            )
            .join(Module, Module.id == ComposerPackageRequirement.module_id)
            # Composer installs the dev requirements of the store itself only, never those
            # of its modules, so two of them can't clash.
            .where(Module.repo_root == str(root), ComposerPackageRequirement.is_dev.is_(False))
        )
    ).all()
    requirements = [ComposerRequirementRow(*row) for row in requirement_rows]

    findings = detect_composer_conflicts(requirements)
    await _persist_conflict_findings(session, root, "composer_conflict", findings)


async def _detect_and_persist_webapi_route_conflicts(session: AsyncSession, root: Path) -> None:
    route_rows = (
        await session.execute(
            select(
                WebapiRoute.module_id,
                Module.name,
                WebapiRoute.url,
                WebapiRoute.http_method,
                WebapiRoute.service_class,
                WebapiRoute.service_method,
            )
            .join(Module, Module.id == WebapiRoute.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    routes = [WebapiRouteRow(*row) for row in route_rows]

    findings = detect_webapi_route_conflicts(routes)
    await _persist_conflict_findings(session, root, "webapi_route_conflict", findings)


async def _persist_conflict_findings(
    session: AsyncSession, root: Path, check_type: str, findings: list[tuple[int, Any]]
) -> None:
    """The persistence tail every cross-module conflict check shares: wipe
    this check_type's existing findings for `root`, then insert whatever
    (module_id, QualityFinding) pairs the check's own pure detect function
    returned. Every _detect_and_persist_* function's own fetch query/row
    dataclass/detect function differ; this part never does.
    """
    await session.execute(
        delete(ModuleQualityFinding).where(
            ModuleQualityFinding.check_type == check_type,
            ModuleQualityFinding.module_id.in_(select(Module.id).where(Module.repo_root == str(root))),
        )
    )
    for module_id, finding in findings:
        session.add(
            ModuleQualityFinding(
                module_id=module_id,
                check_type=finding.check_type,
                severity=finding.severity,
                file_path=finding.file_path,
                line=finding.line,
                message=finding.message,
            )
        )
    await session.commit()


async def _detect_and_persist_acl_resource_conflicts(session: AsyncSession, root: Path) -> None:
    resource_rows = (
        await session.execute(
            select(AclResource.module_id, Module.name, AclResource.resource_id, AclResource.title)
            .join(Module, Module.id == AclResource.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    resources = [AclResourceRow(*row) for row in resource_rows]
    findings = detect_acl_resource_conflicts(resources)
    await _persist_conflict_findings(session, root, "acl_resource_conflict", findings)


async def _detect_and_persist_indexer_conflicts(session: AsyncSession, root: Path) -> None:
    indexer_rows = (
        await session.execute(
            select(ModuleIndexer.module_id, Module.name, ModuleIndexer.indexer_id, ModuleIndexer.class_name)
            .join(Module, Module.id == ModuleIndexer.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    indexers = [IndexerRow(*row) for row in indexer_rows]
    findings = detect_indexer_conflicts(indexers)
    await _persist_conflict_findings(session, root, "indexer_id_conflict", findings)


async def _detect_and_persist_mview_conflicts(session: AsyncSession, root: Path) -> None:
    mview_rows = (
        await session.execute(
            select(ModuleMview.module_id, Module.name, ModuleMview.view_id, ModuleMview.class_name)
            .join(Module, Module.id == ModuleMview.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    mviews = [MviewRow(*row) for row in mview_rows]
    findings = detect_mview_conflicts(mviews)
    await _persist_conflict_findings(session, root, "view_id_conflict", findings)


async def _fetch_route_rows(session: AsyncSession, root: Path) -> list[RouteRow]:
    route_rows = (
        await session.execute(
            select(
                ModuleRoute.module_id, Module.name, ModuleRoute.area, ModuleRoute.route_id, ModuleRoute.front_name
            )
            .join(Module, Module.id == ModuleRoute.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    return [RouteRow(*row) for row in route_rows]


async def _detect_and_persist_route_id_conflicts(session: AsyncSession, root: Path) -> None:
    routes = await _fetch_route_rows(session, root)
    findings = detect_route_id_conflicts(routes)
    await _persist_conflict_findings(session, root, "route_id_conflict", findings)


async def _detect_and_persist_frontname_conflicts(session: AsyncSession, root: Path) -> None:
    routes = await _fetch_route_rows(session, root)
    findings = detect_frontname_conflicts(routes)
    await _persist_conflict_findings(session, root, "frontname_conflict", findings)


async def _detect_and_persist_db_schema_conflicts(session: AsyncSession, root: Path) -> None:
    column_rows = (
        await session.execute(
            select(
                DbColumn.module_id,
                Module.name,
                DbColumn.table_name,
                DbColumn.column_name,
                DbColumn.xsi_type,
                DbColumn.nullable,
            )
            .join(Module, Module.id == DbColumn.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    columns = [DbColumnRow(*row) for row in column_rows]

    findings = detect_db_schema_conflicts(columns)
    await _persist_conflict_findings(session, root, "db_schema_conflict", findings)


async def _detect_and_persist_circular_dependencies(session: AsyncSession, root: Path) -> None:
    dependency_rows = (
        await session.execute(
            select(ModuleDependency.module_id, Module.name, ModuleDependency.depends_on_name)
            .join(Module, Module.id == ModuleDependency.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    deps = [ModuleDependencyRow(*row) for row in dependency_rows]

    findings = detect_circular_dependencies(deps)
    await _persist_conflict_findings(session, root, "circular_dependency", findings)


async def _detect_and_persist_preference_conflicts(session: AsyncSession, root: Path) -> None:
    preference_rows = (
        await session.execute(
            select(
                DiPreference.module_id,
                Module.name,
                DiPreference.for_type,
                DiPreference.preference_type,
                DiPreference.area,
            )
            .join(Module, Module.id == DiPreference.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    preferences = [PreferenceRow(*row) for row in preference_rows]

    findings = detect_preference_conflicts(preferences)
    await _persist_conflict_findings(session, root, "preference_conflict", findings)


async def _detect_and_persist_virtual_type_conflicts(session: AsyncSession, root: Path) -> None:
    virtual_type_rows = (
        await session.execute(
            select(
                DiVirtualType.module_id,
                Module.name,
                DiVirtualType.name,
                DiVirtualType.virtual_type,
                DiVirtualType.area,
            )
            .join(Module, Module.id == DiVirtualType.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    virtual_types = [VirtualTypeRow(*row) for row in virtual_type_rows]

    findings = detect_virtual_type_conflicts(virtual_types)
    await _persist_conflict_findings(session, root, "virtual_type_conflict", findings)


async def _detect_and_persist_widget_id_conflicts(session: AsyncSession, root: Path) -> None:
    widget_rows = (
        await session.execute(
            select(ModuleWidget.module_id, Module.name, ModuleWidget.widget_id)
            .join(Module, Module.id == ModuleWidget.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    widgets = [WidgetRow(*row) for row in widget_rows]

    findings = detect_widget_id_conflicts(widgets)
    await _persist_conflict_findings(session, root, "widget_id_conflict", findings)


async def _detect_and_persist_layout_conflicts(session: AsyncSession, root: Path) -> None:
    # Declarations never take part in either check, and they are about two
    # thirds of all layout rows, so they aren't fetched.
    layout_rows = (
        await session.execute(
            select(
                ModuleLayoutOp.module_id,
                Module.name,
                ModuleLayoutOp.area,
                ModuleLayoutOp.handle,
                ModuleLayoutOp.op,
                ModuleLayoutOp.element_name,
                ModuleLayoutOp.target,
                ModuleLayoutOp.file_path,
                ModuleLayoutOp.line,
            )
            .join(Module, Module.id == ModuleLayoutOp.module_id)
            .where(*_loaded_by(root), ModuleLayoutOp.op.in_(("reference", "remove", "move")))
        )
    ).all()
    rows = [LayoutOpRow(*row) for row in layout_rows]

    await _persist_conflict_findings(
        session, root, "layout_removed_element_used", detect_layout_removed_element_used(rows)
    )
    await _persist_conflict_findings(session, root, "layout_move_conflict", detect_layout_move_conflicts(rows))


async def _detect_and_persist_extension_attribute_conflicts(session: AsyncSession, root: Path) -> None:
    attribute_rows = (
        await session.execute(
            select(
                ModuleExtensionAttribute.module_id,
                Module.name,
                ModuleExtensionAttribute.for_interface,
                ModuleExtensionAttribute.code,
                ModuleExtensionAttribute.attr_type,
                ModuleExtensionAttribute.line,
            )
            .join(Module, Module.id == ModuleExtensionAttribute.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    rows = [ExtensionAttributeRow(*row) for row in attribute_rows]

    findings = detect_extension_attribute_type_conflicts(rows)
    await _persist_conflict_findings(session, root, "extension_attribute_type_conflict", findings)


async def _detect_and_persist_undeclared_dependencies(session: AsyncSession, root: Path) -> None:
    class_rows = (
        await session.execute(
            select(
                PhpClass.module_id,
                PhpClass.fqcn,
                PhpClass.file_path,
                PhpClass.start_line,
                PhpClass.constructor_dependencies,
            )
            .join(Module, Module.id == PhpClass.module_id)
            .where(Module.repo_root == str(root), NOT_TEST_CODE)
        )
    ).all()
    module_rows = (
        await session.execute(
            select(Module.id, Module.name, Module.composer_name, Module.composer_declared_packages).where(
                Module.repo_root == str(root)
            )
        )
    ).all()
    sequence_rows = (
        await session.execute(
            select(ModuleDependency.module_id, ModuleDependency.depends_on_name)
            .join(Module, Module.id == ModuleDependency.module_id)
            .where(Module.repo_root == str(root))
        )
    ).all()
    sequences: dict[int, set[str]] = defaultdict(set)
    for module_id, depends_on_name in sequence_rows:
        sequences[module_id].add(depends_on_name)
    modules = {
        module_id: ModuleDeclarations(name, composer_name, declared, sequences[module_id])
        for module_id, name, composer_name, declared in module_rows
    }

    findings = detect_undeclared_dependencies([ClassDependencyRow(*row) for row in class_rows], modules)
    await _persist_conflict_findings(session, root, "undeclared_dependency", findings)


async def _detect_and_persist_menu_item_id_conflicts(session: AsyncSession, root: Path) -> None:
    menu_item_rows = (
        await session.execute(
            select(ModuleMenuItem.module_id, Module.name, ModuleMenuItem.menu_item_id)
            .join(Module, Module.id == ModuleMenuItem.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    menu_items = [MenuItemRow(*row) for row in menu_item_rows]

    findings = detect_menu_item_id_conflicts(menu_items)
    await _persist_conflict_findings(session, root, "menu_item_id_conflict", findings)


async def _detect_and_persist_cache_type_conflicts(session: AsyncSession, root: Path) -> None:
    cache_type_rows = (
        await session.execute(
            select(ModuleCacheType.module_id, Module.name, ModuleCacheType.cache_type_id, ModuleCacheType.instance)
            .join(Module, Module.id == ModuleCacheType.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    cache_types = [CacheTypeRow(*row) for row in cache_type_rows]

    findings = detect_cache_type_conflicts(cache_types)
    await _persist_conflict_findings(session, root, "cache_type_conflict", findings)


async def _detect_and_persist_email_template_id_conflicts(session: AsyncSession, root: Path) -> None:
    email_template_rows = (
        await session.execute(
            select(ModuleEmailTemplate.module_id, Module.name, ModuleEmailTemplate.template_id)
            .join(Module, Module.id == ModuleEmailTemplate.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    email_templates = [EmailTemplateRow(*row) for row in email_template_rows]

    findings = detect_email_template_id_conflicts(email_templates)
    await _persist_conflict_findings(session, root, "email_template_id_conflict", findings)


async def _detect_and_persist_cron_job_conflicts(session: AsyncSession, root: Path) -> None:
    job_rows = (
        await session.execute(
            select(CronJob.module_id, Module.name, CronJob.job_name, CronJob.instance_class, CronJob.method)
            .join(Module, Module.id == CronJob.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    jobs = [CronJobRow(*row) for row in job_rows]

    findings = detect_cron_job_conflicts(jobs)
    await _persist_conflict_findings(session, root, "cron_job_conflict", findings)


async def _detect_and_persist_graphql_field_conflicts(session: AsyncSession, root: Path) -> None:
    field_rows = (
        await session.execute(
            select(
                GraphQlField.module_id,
                Module.name,
                GraphQlField.operation_type,
                GraphQlField.type_name,
                GraphQlField.field_name,
                GraphQlField.resolver_class,
            )
            .join(Module, Module.id == GraphQlField.module_id)
            .where(*_loaded_by(root))
        )
    ).all()
    fields = [GraphQlFieldRow(*row) for row in field_rows]

    findings = detect_graphql_field_conflicts(fields)
    await _persist_conflict_findings(session, root, "graphql_field_conflict", findings)


_ModuleChildModel = (
    type[DiPreference]
    | type[DiPlugin]
    | type[DiVirtualType]
    | type[EventObserver]
    | type[GraphQlField]
    | type[CronJob]
    | type[WebapiRoute]
    | type[ConfigField]
    | type[DbTable]
    | type[DbColumn]
    | type[QueueBinding]
    | type[AclResource]
    | type[ModuleIndexer]
    | type[ModuleMview]
    | type[ModuleRoute]
    | type[ModuleWidget]
    | type[ModuleMenuItem]
    | type[ModuleCacheType]
    | type[ModuleEmailTemplate]
    | type[ModuleLayoutOp]
    | type[ModuleExtensionAttribute]
)


async def _sync_module_children(
    session: AsyncSession, module_id: int, model_cls: _ModuleChildModel, entries: list[Any]
) -> None:
    """Replace every row of model_cls for this module — delete, then reinsert from
    freshly parsed entries. Shared by every 1:N parsed-fact table whose DTO field
    names already match the model's column names exactly (DiPreference, DiPlugin,
    EventObserver, GraphQlField) — a single, always-correct code path instead of a
    hand-maintained delete() + insert-loop pair per entity type (4 near-identical
    copies before this), which can desync as new fact types are added. This
    project already hit exactly that class of bug once (e9ed07a's pending_file_count
    desync, caused by a forgotten reset in one of several hand-copied code paths).
    Safe to call for a brand-new module too — deleting from an empty set is a no-op.
    """
    await session.execute(delete(model_cls).where(model_cls.module_id == module_id))
    for entry in entries:
        session.add(model_cls(module_id=module_id, **asdict(entry)))


def _one_declaration_per_class(
    classes: list[PhpClassEntry],
) -> tuple[list[PhpClassEntry], list[PhpClassEntry]]:
    """The declaration to keep for each class name, and the ones dropped.

    Valid modules do declare a class twice: in the two branches of an if (one per
    Magento version) or once more under Test/. PHP only ever loads one of them,
    and the catalog has room for one, so without this the whole module failed to
    save. The module's own code wins over Test/, then the first declaration.
    """
    ordered = sorted(classes, key=lambda c: (c.file_path.startswith("Test/"), c.file_path, c.start_line))
    kept: dict[str, PhpClassEntry] = {}
    dropped = [entry for entry in ordered if kept.setdefault(entry.fqcn, entry) is not entry]
    return list(kept.values()), dropped


async def _persist_module(
    session: AsyncSession,
    repo_root: Path,
    pm: _ParsedModule,
    config_map: dict[str, bool] | None,
    installed_versions: dict[str, str],
    all_plugin_classes: set[str],
    all_observer_classes: set[str],
    outcome: ModuleScanOutcome,
    job_specs: list[PendingAnalysisJob],
) -> None:
    name = pm.module_xml.name
    existing = await session.scalar(
        select(Module).where(Module.repo_root == str(repo_root), Module.name == name)
    )

    if existing is not None:
        old_hash_rows = (await session.scalars(select(FileHash).where(FileHash.module_id == existing.id))).all()
        old_hashes = {fh.relative_path: fh.content_hash for fh in old_hash_rows}
        old_analyzed = {fh.relative_path: fh.analyzed for fh in old_hash_rows}
    else:
        old_hashes = {}
        old_analyzed = {}

    # Reads every .php/.phtml file's bytes once (shared below with
    # catalog_module_classes' tree-sitter parse, instead of each independently
    # reading every file from disk) and SHA256-hashes every file in the module
    # — genuinely blocking disk I/O and CPU work. Calling it directly here
    # would block the whole event loop for the duration, stalling every other
    # concurrent coroutine (other modules' DB work, SSE progress streaming)
    # for as long as this one module's files take to read and hash, defeating
    # the per-module-commit live-progress design.
    php_sources = await asyncio.to_thread(read_module_source_files, pm.discovered.root, outcome.unreadable_folders)
    new_hashes = await asyncio.to_thread(compute_module_file_hashes, pm.discovered.root, php_sources)
    diff = diff_file_hashes(old_hashes, new_hashes)
    new_current_hash = aggregate_hash(new_hashes)

    outcome.files_added = len(diff.added)
    outcome.files_changed = len(diff.changed)
    outcome.files_removed = len(diff.removed)

    enabled = config_map.get(name) if config_map is not None else None
    now = datetime.now(UTC)

    if existing is None:
        module = Module(
            repo_root=str(repo_root),
            name=name,
            path=str(pm.discovered.relative_path),
            source_type=pm.discovered.source_type,
        )
        session.add(module)
        outcome.status = "created"
    else:
        module = existing
        module.path = str(pm.discovered.relative_path)
        module.source_type = pm.discovered.source_type
        outcome.status = "updated"
        await session.execute(delete(ModuleDependency).where(ModuleDependency.module_id == module.id))
        await session.execute(delete(PhpClass).where(PhpClass.module_id == module.id))
        # DiPreference/DiPlugin/DiVirtualType/EventObserver/GraphQlField/CronJob are
        # deleted together with their reinsertion in _sync_module_children below,
        # not here.
        if diff.is_empty():
            # Nothing about this module's own files changed, so the checks
            # purely derived from them (composer-completeness, deprecated-
            # annotation, hardcoded-secret, and PHP static analysis) can't have
            # changed either -- leave their existing rows alone rather than
            # paying for a real round-trip to php-analyzer per tool per module
            # for a result that's guaranteed identical. Checks that depend on
            # *external* data (security advisories, abandoned/outdated
            # dependencies, Magento release compatibility) are deleted and
            # recomputed below regardless, since that data can change even
            # when this module's own code hasn't.
            await session.execute(
                delete(ModuleQualityFinding).where(
                    ModuleQualityFinding.module_id == module.id,
                    ModuleQualityFinding.check_type.notin_(
                        (*_FILE_HASH_DEPENDENT_CHECK_TYPES, *_CROSS_MODULE_CHECK_TYPES)
                    ),
                )
            )
        else:
            # The PHP tools' findings are replaced below, tool by tool, once each
            # has answered: dropping them during an outage would show up as an
            # improvement in the stats, the history and the digest.
            await session.execute(
                delete(ModuleQualityFinding).where(
                    ModuleQualityFinding.module_id == module.id,
                    ModuleQualityFinding.check_type.notin_(
                        (*PHP_TOOL_CHECK_TYPES.values(), *_CROSS_MODULE_CHECK_TYPES)
                    ),
                )
            )
        await session.execute(
            delete(ComposerPackageRequirement).where(ComposerPackageRequirement.module_id == module.id)
        )
        if diff.removed:
            await session.execute(
                delete(FileAnalysis).where(
                    FileAnalysis.module_id == module.id, FileAnalysis.relative_path.in_(diff.removed)
                )
            )

    # Composer's version wins over module.xml's setup_version, not just as a
    # fallback for when setup_version is absent — setup_version is an internal
    # Magento upgrade-script trigger, commonly left stale at its initial value
    # for a module's whole lifetime once declarative schema removes the need to
    # ever bump it again (confirmed against two real cases: Amasty_Base has no
    # setup_version attribute at all, and Ordo_Automation's says "0.1.0" even
    # though its composer.json says "1.0.0" — setup_version was simply never
    # touched after the module's very first release). Prefer composer.json's own
    # "version" field (present for both of those real cases) over the Composer-
    # resolved installed.json version (only present for genuinely Composer-
    # installed packages — absent for e.g. a manually vendor-src-synced module),
    # falling back to setup_version only when neither Composer source has one.
    composer_name = pm.composer.name if pm.composer else None
    module.setup_version = (
        (pm.composer.version if pm.composer else None)
        or (installed_versions.get(composer_name) if composer_name else None)
        or pm.module_xml.setup_version
    )
    module.composer_name = composer_name
    module.composer_type = pm.composer.type if pm.composer else None
    module.license = pm.composer.license if pm.composer else None
    module.homepage = pm.composer.homepage if pm.composer else None
    module.authors = pm.composer.authors if pm.composer else []
    module.php_extensions = pm.composer.php_extensions if pm.composer else []
    module.php_constraint = pm.composer.php_constraint if pm.composer else None
    module.composer_scripts = pm.composer.scripts if pm.composer else []
    module.composer_autoload_psr4 = pm.composer.autoload_psr4 if pm.composer else {}
    module.composer_allow_plugins = pm.composer.allow_plugins if pm.composer else {}
    # None (not []) without a composer.json: the undeclared-dependency check
    # then knows the module can only declare dependencies in module.xml.
    module.composer_declared_packages = pm.composer.declared_packages if pm.composer else None
    module.has_readme = has_readme(pm.discovered.root)
    module.has_tests = has_tests(pm.discovered.root)
    module.enabled = enabled
    module.last_scanned_at = now
    module.scan_warnings = list(outcome.warnings)
    module.current_hash = new_current_hash

    added_or_changed = set(diff.added) | set(diff.changed)
    # Files whose content didn't change but were never analyzed (a budget pause,
    # a failure, or a scan mid-analysis) must be queued again together with the
    # changed ones: the module's hash changes below, so their earlier jobs are
    # now stale and exit without running, and synthesis would otherwise mark the
    # module up_to_date without them.
    to_analyze = diff.added + diff.changed
    if not diff.is_empty():
        to_analyze += [p for p in new_hashes if p not in added_or_changed and not old_analyzed.get(p, False)]
        module.state = "pending"
        module.pending_file_count = len(to_analyze)
    outcome.state = module.state

    await session.flush()  # assign module.id for new rows
    outcome.module_id = module.id
    outcome.module_current_hash = new_current_hash
    outcome.pending_file_count = module.pending_file_count or 0

    # Only rows whose content actually changed are replaced. Unchanged files keep
    # their row, and with it their analyzed flag: analyze_file jobs may be
    # setting that flag while this scan runs, and rewriting the row from the
    # snapshot read above would undo their work. Done after the flush, which locks
    # the module row first -- the same order analyze_file takes its locks in.
    stale_paths = diff.changed + diff.removed
    if stale_paths:
        await session.execute(
            delete(FileHash).where(FileHash.module_id == module.id, FileHash.relative_path.in_(stale_paths))
        )
    for relative_path in diff.added + diff.changed:
        session.add(
            FileHash(
                module_id=module.id,
                relative_path=relative_path,
                content_hash=new_hashes[relative_path],
                analyzed=False,
            )
        )

    job_specs.extend(
        PendingAnalysisJob(
            module_id=module.id,
            relative_path=relative_path,
            content_hash=new_hashes[relative_path],
            module_current_hash=new_current_hash,
        )
        for relative_path in to_analyze
    )

    for dep_name in pm.module_xml.sequence:
        session.add(ModuleDependency(module_id=module.id, depends_on_name=dep_name))

    await _sync_module_children(session, module.id, DiPreference, pm.di.preferences)
    await _sync_module_children(session, module.id, DiPlugin, pm.di.plugins)
    outcome.plugins = len(pm.di.plugins)
    await _sync_module_children(session, module.id, DiVirtualType, pm.di.virtual_types)
    await _sync_module_children(session, module.id, EventObserver, pm.events)
    outcome.observers = len(pm.events)
    await _sync_module_children(session, module.id, GraphQlField, pm.graphql)
    await _sync_module_children(session, module.id, CronJob, pm.cron_jobs)
    await _sync_module_children(session, module.id, WebapiRoute, pm.webapi_routes)
    await _sync_module_children(session, module.id, ConfigField, pm.config_fields)
    await _sync_module_children(session, module.id, DbTable, pm.db_tables)
    await _sync_module_children(session, module.id, DbColumn, pm.db_columns)
    await _sync_module_children(session, module.id, QueueBinding, pm.queue_bindings)
    await _sync_module_children(session, module.id, AclResource, pm.acl_resources)
    await _sync_module_children(session, module.id, ModuleIndexer, pm.indexers)
    await _sync_module_children(session, module.id, ModuleMview, pm.mviews)
    await _sync_module_children(session, module.id, ModuleRoute, pm.routes)
    await _sync_module_children(session, module.id, ModuleWidget, pm.widgets)
    await _sync_module_children(session, module.id, ModuleLayoutOp, pm.layout_ops)
    await _sync_module_children(session, module.id, ModuleExtensionAttribute, pm.extension_attributes)
    await _sync_module_children(session, module.id, ModuleMenuItem, pm.menu_items)
    await _sync_module_children(session, module.id, ModuleCacheType, pm.cache_types)
    await _sync_module_children(session, module.id, ModuleEmailTemplate, pm.email_templates)

    # Reusing php_sources/new_hashes from above: a file whose content_hash
    # already has a cached tree-sitter parse (php_parse_cache, keyed by
    # content_hash alone -- anywhere, any module, any scan) never needs to be
    # reparsed, closing the other half of the double-work this module's files
    # used to pay every scan even when nothing in them had changed. A cache
    # hit's entries always get their file_path rewritten to *this* file's own
    # relative path -- the cached blob's file_path reflects whichever file
    # first produced that content_hash, which could be a different file with
    # byte-identical content.
    php_hashes_by_path = {rp: new_hashes[rp] for rp in php_sources}
    cached_entries_by_hash = await lookup_cached_entries(session, set(php_hashes_by_path.values()))

    classes: list[PhpClassEntry] = []
    miss_sources: dict[str, bytes] = {}
    for relative_path, content_hash in php_hashes_by_path.items():
        cached = cached_entries_by_hash.get(content_hash)
        if cached is not None:
            classes.extend(replace(entry, file_path=relative_path) for entry in cached)
        else:
            miss_sources[relative_path] = php_sources[relative_path]

    # Pure CPU work (tree-sitter parsing of already-in-memory bytes, no disk
    # I/O) -- same reasoning as the to_thread calls above: calling it directly
    # here would block the whole event loop for as long as this module's
    # cache-miss files take to parse, stalling every other concurrent
    # coroutine for the duration.
    freshly_parsed = await asyncio.to_thread(catalog_module_classes, pm.discovered.root, miss_sources)
    classes.extend(freshly_parsed)

    if miss_sources:
        freshly_parsed_by_path: dict[str, list[PhpClassEntry]] = {rp: [] for rp in miss_sources}
        for entry in freshly_parsed:
            freshly_parsed_by_path[entry.file_path].append(entry)
        await store_parsed_entries(
            session,
            {php_hashes_by_path[rp]: entries for rp, entries in freshly_parsed_by_path.items()},
        )

    classes, dropped = _one_declaration_per_class(classes)
    outcome.warnings.extend(
        f"class {entry.fqcn} is declared more than once; ignored the one in {entry.file_path}:{entry.start_line}"
        for entry in dropped
    )

    outcome.classes = len(classes)
    # phpmetrics (check_php_static_analysis below) reports class FQCNs, not
    # file paths like every other PHP-toolchain tool — resolved against this
    # module's own catalog rather than a DB round-trip, so that check can
    # stay genuinely independent of `session` and run concurrently with the
    # other quality checks.
    fqcn_to_file = {entry.fqcn: entry.file_path for entry in classes}

    files_with_hooks: set[str] = set()
    for entry in classes:
        top_level_dir = entry.file_path.split("/", 1)[0]
        in_plugin_dir = top_level_dir == "Plugin"
        in_observer_dir = top_level_dir == "Observer"
        xml_plugin = entry.fqcn in all_plugin_classes
        xml_observer = entry.fqcn in all_observer_classes

        role_signals = []
        if in_plugin_dir or in_observer_dir:
            role_signals.append("directory_convention")
        if xml_plugin:
            role_signals.append("di_xml_plugin")
        if xml_observer:
            role_signals.append("events_xml_observer")

        is_plugin = in_plugin_dir or xml_plugin
        is_observer = in_observer_dir or xml_observer

        php_class = PhpClass(
            module_id=module.id,
            fqcn=entry.fqcn,
            namespace=entry.namespace,
            class_name=entry.class_name,
            kind=entry.kind,
            extends=entry.extends or None,
            implements=entry.implements or None,
            file_path=entry.file_path,
            start_line=entry.start_line,
            end_line=entry.end_line,
            is_plugin=is_plugin,
            is_observer=is_observer,
            role_signals=role_signals,
            constructor_dependencies=entry.constructor_dependencies,
        )
        session.add(php_class)

        if is_plugin or is_observer:
            if entry.methods:
                files_with_hooks.add(entry.file_path)
            await session.flush()  # assign php_class.id
            for m in entry.methods:
                session.add(
                    PhpClassMethod(
                        class_id=php_class.id, name=m.name, start_line=m.start_line, end_line=m.end_line
                    )
                )

    # Another module's di.xml or events.xml can make a class here a plugin or an
    # observer, or stop doing so, while no file of this module changes. Only the
    # search index is rebuilt then: no LLM call, and known texts aren't embedded again.
    if module.state == "up_to_date":
        indexed = await session.scalars(
            select(Chunk.relative_path).where(Chunk.module_id == module.id, Chunk.chunk_type == "method").distinct()
        )
        if set(indexed) != files_with_hooks:
            module.state = outcome.state = "embedding"
            outcome.rebuild_search_index = True

    requirements = pm.composer.requirements if pm.composer else {}
    dev_requirements = pm.composer.dev_requirements if pm.composer else {}
    all_requirements = {**requirements, **dev_requirements}

    for package_name, package_constraint in requirements.items():
        session.add(
            ComposerPackageRequirement(
                module_id=module.id, package_name=package_name, constraint=package_constraint, is_dev=False
            )
        )
    for package_name, package_constraint in dev_requirements.items():
        session.add(
            ComposerPackageRequirement(
                module_id=module.id, package_name=package_name, constraint=package_constraint, is_dev=True
            )
        )

    async def _session_based_checks() -> list[QualityFinding]:
        # These three all read/write the same packagist_cache table through the
        # one shared `session` — AsyncSession doesn't support concurrent use
        # from multiple coroutines, so they must stay sequential relative to
        # each other (unlike check_php_static_analysis below, which never
        # touches `session` and is genuinely independent).
        packagist_findings = [
            *await check_security_advisories(session, all_requirements, outcome.packages_not_checked),
            *await check_abandoned_outdated(session, all_requirements, outcome.packages_not_checked),
        ]
        magento_findings = await check_magento_upgrade_readiness(
            session, pm.composer.php_constraint if pm.composer else None, all_requirements
        )
        outcome.magento_release_not_checked = magento_findings is None
        return [*packagist_findings, *(magento_findings or [])]

    skip_file_hash_dependent_checks = existing is not None and diff.is_empty()
    # An unchanged module's PHP findings are kept as they are, except for tools
    # that gave no result last time: those are due again.
    php_tools = set(module.php_checks_not_run) if skip_file_hash_dependent_checks else set(PHP_TOOL_CHECK_TYPES)
    rules_hash = phpcs_rules_hash(pm.discovered.root)
    if rules_hash != module.phpcs_rules_hash:
        php_tools.add("phpcs")
        module.phpcs_rules_hash = rules_hash

    async def _php_checks() -> tuple[list[QualityFinding], TestExecutionResult, list[str]]:
        if not php_tools:
            return [], TestExecutionResult(executed=False), []
        # One after another: the sidecar handles a single request at a time, so a
        # call waiting for another one would only use up its own timeout.
        php_constraint = pm.composer.php_constraint if pm.composer else None
        findings, not_run = await check_php_static_analysis(
            pm.discovered.root, repo_root, php_constraint, fqcn_to_file, php_tools
        )
        if "phpunit" not in php_tools:
            return findings, TestExecutionResult(executed=False), not_run
        phpunit_result, phpunit_findings = await check_php_unit_tests(pm.discovered.root, php_constraint)
        if phpunit_result.not_run:
            not_run = [*not_run, "phpunit"]
        return [*findings, *phpunit_findings], phpunit_result, not_run

    session_findings, (php_findings, phpunit_result, php_checks_not_run) = await asyncio.gather(
        _session_based_checks(), _php_checks()
    )
    module.php_checks_not_run = php_checks_not_run
    outcome.php_checks_not_run = php_checks_not_run
    # None/None/None (not 0/0/None) means "never executed" -- only
    # overwrite these when the check actually ran this time, same "leave
    # it alone when there's nothing new to say" principle as the
    # findings-preservation skip above. A module that loses its real
    # Test/Unit directory would keep showing its last real numbers until
    # a future check revisits this -- same accepted staleness as every
    # other file-hash-dependent check here.
    if phpunit_result.executed:
        module.phpunit_tests_run = phpunit_result.tests_run
        module.phpunit_tests_failed = phpunit_result.tests_failed
        module.phpunit_coverage_percent = phpunit_result.coverage_percent

    # On every scan, changed files or not: it only runs regexes over sources that
    # are already in memory, etc/config.xml isn't hashed, and an unchanged module
    # should benefit from a better pattern too.
    config_xml = pm.discovered.root / "etc" / "config.xml"
    secret_sources = dict(php_sources)
    if config_xml.is_file() and is_safe_to_read(config_xml):
        secret_sources["etc/config.xml"] = await asyncio.to_thread(config_xml.read_bytes)
    quality_findings = [*session_findings, *php_findings, *scan_hardcoded_secrets(secret_sources), *find_missing_acl(classes)]
    answered = [PHP_TOOL_CHECK_TYPES[tool] for tool in php_tools - set(php_checks_not_run)]
    await session.execute(
        delete(ModuleQualityFinding).where(
            ModuleQualityFinding.module_id == module.id, ModuleQualityFinding.check_type.in_(answered)
        )
    )
    if not skip_file_hash_dependent_checks:
        quality_findings += [
            *composer_completeness_findings(pm.composer),
            *check_license_risk(
                pm.composer.license if pm.composer else None, settings.license_risk_prefix_tuple
            ),
            *scan_deprecated_annotations(php_sources),
        ]
    for finding in quality_findings:
        session.add(
            ModuleQualityFinding(
                module_id=module.id,
                check_type=finding.check_type,
                severity=finding.severity,
                file_path=finding.file_path,
                line=finding.line,
                message=finding.message,
            )
        )
