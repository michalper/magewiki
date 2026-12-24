from datetime import datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    ARRAY,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.config import settings
from app.db import Base


class Module(Base):
    __tablename__ = "modules"
    __table_args__ = (
        UniqueConstraint("repo_root", "name", name="uq_modules_repo_root_name"),
        CheckConstraint(
            "state IN ('pending','scanning','analyzing','embedding','up_to_date','failed','paused_budget')",
            name="ck_modules_state",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    repo_root: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    path: Mapped[str] = mapped_column(Text)
    source_type: Mapped[str] = mapped_column(Text)
    setup_version: Mapped[str | None] = mapped_column(Text)
    composer_name: Mapped[str | None] = mapped_column(Text)
    composer_type: Mapped[str | None] = mapped_column(Text)
    license: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    homepage: Mapped[str | None] = mapped_column(Text)
    authors: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    php_extensions: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    # Phase 27: composer.json's own require.php constraint, persisted so the
    # upgrade-impact "what if I upgrade to Magento X" query can compare an
    # arbitrary chosen release against every already-scanned module without
    # re-reading composer.json from disk -- previously only a transient
    # scan-time local (pm.composer.php_constraint), fed straight into
    # check_magento_upgrade_readiness and discarded.
    php_constraint: Mapped[str | None] = mapped_column(Text)
    # composer.json facts parsed from the start but never surfaced anywhere --
    # deliberately deferred per CLAUDE.md's "lower-value, more niche fields"
    # note next to the homepage/authors/php_extensions decision above, added
    # once actually asked for. scripts: just the defined script *names* (not
    # their command content -- not useful for a read-only catalog without
    # execution, and composer.json is third-party, untrusted input). autoload
    # map of the real PSR-4 namespace roots. allow_plugins: package name ->
    # whether composer.json explicitly allows it to run as a plugin.
    composer_scripts: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    composer_autoload_psr4: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    composer_allow_plugins: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Package names under composer.json's "require" and "suggest" -- see
    # ComposerResult.declared_packages.
    composer_declared_packages: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    enabled: Mapped[bool | None] = mapped_column(Boolean)
    last_scanned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    scan_warnings: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")

    # Phase 2: hash/diff + state machine
    state: Mapped[str] = mapped_column(Text, server_default="pending")
    analyzed_hash: Mapped[str | None] = mapped_column(Text)
    current_hash: Mapped[str] = mapped_column(Text, server_default="")
    retry_count: Mapped[int] = mapped_column(Integer, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)
    pending_file_count: Mapped[int] = mapped_column(Integer, server_default="0")

    # Phase 9: parser-only quality checks
    has_readme: Mapped[bool] = mapped_column(Boolean, server_default="false")
    has_tests: Mapped[bool] = mapped_column(Boolean, server_default="false")

    # Real PHPUnit execution (see check_php_unit_tests) -- None/None/None
    # means "never executed" (no real Test/Unit + own vendor/bin/phpunit),
    # not "0 tests, 0% coverage".
    phpunit_tests_run: Mapped[int | None] = mapped_column(Integer)
    phpunit_tests_failed: Mapped[int | None] = mapped_column(Integer)
    phpunit_coverage_percent: Mapped[float | None] = mapped_column(Float)
    # PHP tools (see PHP_TOOL_CHECK_TYPES) that gave no result the last time they
    # were due. Their findings may be missing or out of date; the next scan runs
    # them again even if the module hasn't changed.
    php_checks_not_run: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    # Hash of the module's own phpcs rules, NULL without any. A change makes phpcs
    # run again although no PHP file changed.
    phpcs_rules_hash: Mapped[str | None] = mapped_column(Text)

    dependencies: Mapped[list["ModuleDependency"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    php_classes: Mapped[list["PhpClass"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    di_preferences: Mapped[list["DiPreference"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    di_plugins: Mapped[list["DiPlugin"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    di_virtual_types: Mapped[list["DiVirtualType"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    event_observers: Mapped[list["EventObserver"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    graphql_fields: Mapped[list["GraphQlField"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    cron_jobs: Mapped[list["CronJob"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    webapi_routes: Mapped[list["WebapiRoute"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    config_fields: Mapped[list["ConfigField"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    db_tables: Mapped[list["DbTable"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    db_columns: Mapped[list["DbColumn"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    acl_resources: Mapped[list["AclResource"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    indexers: Mapped[list["ModuleIndexer"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    mviews: Mapped[list["ModuleMview"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    routes: Mapped[list["ModuleRoute"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    widgets: Mapped[list["ModuleWidget"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    menu_items: Mapped[list["ModuleMenuItem"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    layout_ops: Mapped[list["ModuleLayoutOp"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    extension_attributes: Mapped[list["ModuleExtensionAttribute"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    cache_types: Mapped[list["ModuleCacheType"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    email_templates: Mapped[list["ModuleEmailTemplate"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    queue_bindings: Mapped[list["QueueBinding"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    history_snapshots: Mapped[list["ModuleHistorySnapshot"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    file_hashes: Mapped[list["FileHash"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    chunks: Mapped[list["Chunk"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    quality_findings: Mapped[list["ModuleQualityFinding"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )
    composer_requirements: Mapped[list["ComposerPackageRequirement"]] = relationship(
        back_populates="module", cascade="all, delete-orphan"
    )


class ModuleDependency(Base):
    __tablename__ = "module_dependencies"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    depends_on_name: Mapped[str] = mapped_column(Text)

    module: Mapped[Module] = relationship(back_populates="dependencies")


class PhpClass(Base):
    __tablename__ = "php_classes"
    __table_args__ = (
        UniqueConstraint("module_id", "fqcn", name="uq_php_classes_module_fqcn"),
        Index("ix_php_classes_constructor_dependencies", "constructor_dependencies", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"))
    fqcn: Mapped[str] = mapped_column(Text, index=True)
    namespace: Mapped[str | None] = mapped_column(Text)
    class_name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    extends: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    implements: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    file_path: Mapped[str] = mapped_column(Text)
    start_line: Mapped[int | None] = mapped_column(Integer)
    end_line: Mapped[int | None] = mapped_column(Integer)
    is_plugin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_observer: Mapped[bool] = mapped_column(Boolean, default=False)
    role_signals: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    # Full class names typed on __construct's parameters (PhpClassEntry.constructor_dependencies).
    # The Postgres ARRAY (not the generic one above) for its && overlap
    # operator, which app/search/code_dependencies.py filters on via the GIN index.
    constructor_dependencies: Mapped[list[str]] = mapped_column(PG_ARRAY(Text), server_default="{}")

    module: Mapped[Module] = relationship(back_populates="php_classes")
    methods: Mapped[list["PhpClassMethod"]] = relationship(
        back_populates="php_class", cascade="all, delete-orphan"
    )


class PhpClassMethod(Base):
    __tablename__ = "php_class_methods"

    id: Mapped[int] = mapped_column(primary_key=True)
    class_id: Mapped[int] = mapped_column(ForeignKey("php_classes.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(Text)
    start_line: Mapped[int | None] = mapped_column(Integer)
    end_line: Mapped[int | None] = mapped_column(Integer)

    php_class: Mapped[PhpClass] = relationship(back_populates="methods")


class PhpParseCache(Base):
    """Caches catalog_module_classes' tree-sitter parse of one PHP/phtml file's
    bytes, keyed by that file's own content_hash (the same hash
    compute_module_file_hashes already computes for it). `entries` is the full,
    role-agnostic parse result — every class/interface/trait the file declares,
    and ALL of their methods, not just the ones that happen to be plugins/
    observers right now — so a cache hit never needs tree-sitter to reparse a
    file whose content is byte-identical to one already parsed, anywhere, ever.

    Deliberately does NOT cache is_plugin/is_observer/role_signals — those
    depend on the *global* plugin/observer class sets built from every
    module's di.xml/events.xml in orchestrator.py's Phase A, which can change
    even when this one file's own content doesn't. Role flagging is always
    recomputed fresh from these cached entries plus the current scan's global
    sets, exactly as if the file had just been reparsed.
    """

    __tablename__ = "php_parse_cache"

    content_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    entries: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DiPreference(Base):
    __tablename__ = "di_preferences"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    for_type: Mapped[str] = mapped_column(Text)
    preference_type: Mapped[str] = mapped_column(Text)
    # "global" (etc/di.xml) or the area whose own file declares it, e.g.
    # "frontend" (etc/frontend/di.xml). Same on the three tables below.
    area: Mapped[str] = mapped_column(Text, server_default="global")

    module: Mapped[Module] = relationship(back_populates="di_preferences")


class DiPlugin(Base):
    __tablename__ = "di_plugins"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    intercepted_type: Mapped[str] = mapped_column(Text, index=True)
    plugin_name: Mapped[str] = mapped_column(Text)
    plugin_class: Mapped[str] = mapped_column(Text, index=True)
    sort_order: Mapped[int | None] = mapped_column(Integer)
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    area: Mapped[str] = mapped_column(Text, server_default="global")

    module: Mapped[Module] = relationship(back_populates="di_plugins")


class DiVirtualType(Base):
    __tablename__ = "di_virtual_types"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(Text, index=True)
    virtual_type: Mapped[str] = mapped_column(Text)
    area: Mapped[str] = mapped_column(Text, server_default="global")

    module: Mapped[Module] = relationship(back_populates="di_virtual_types")


class EventObserver(Base):
    __tablename__ = "event_observers"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    event_name: Mapped[str] = mapped_column(Text, index=True)
    observer_name: Mapped[str] = mapped_column(Text)
    observer_class: Mapped[str] = mapped_column(Text, index=True)
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    area: Mapped[str] = mapped_column(Text, server_default="global")

    module: Mapped[Module] = relationship(back_populates="event_observers")


class GraphQlField(Base):
    __tablename__ = "graphql_fields"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    operation_type: Mapped[str] = mapped_column(Text)
    type_name: Mapped[str] = mapped_column(Text, index=True)
    field_name: Mapped[str] = mapped_column(Text)
    resolver_class: Mapped[str | None] = mapped_column(Text, index=True)

    module: Mapped[Module] = relationship(back_populates="graphql_fields")


class CronJob(Base):
    __tablename__ = "cron_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    job_name: Mapped[str] = mapped_column(Text, index=True)
    instance_class: Mapped[str] = mapped_column(Text)
    method: Mapped[str] = mapped_column(Text)
    schedule: Mapped[str | None] = mapped_column(Text)

    module: Mapped[Module] = relationship(back_populates="cron_jobs")


class WebapiRoute(Base):
    __tablename__ = "webapi_routes"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    url: Mapped[str] = mapped_column(Text, index=True)
    http_method: Mapped[str] = mapped_column(Text)
    service_class: Mapped[str] = mapped_column(Text)
    service_method: Mapped[str] = mapped_column(Text)
    acl_resource: Mapped[str | None] = mapped_column(Text)

    module: Mapped[Module] = relationship(back_populates="webapi_routes")


class ConfigField(Base):
    __tablename__ = "config_fields"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    section_id: Mapped[str] = mapped_column(Text, index=True)
    group_id: Mapped[str] = mapped_column(Text)
    field_id: Mapped[str] = mapped_column(Text)
    label: Mapped[str | None] = mapped_column(Text)
    field_type: Mapped[str | None] = mapped_column(Text)

    module: Mapped[Module] = relationship(back_populates="config_fields")


class DbTable(Base):
    __tablename__ = "db_tables"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    table_name: Mapped[str] = mapped_column(Text, index=True)
    comment: Mapped[str | None] = mapped_column(Text)
    column_count: Mapped[int] = mapped_column(Integer, default=0)

    module: Mapped[Module] = relationship(back_populates="db_tables")


class AclResource(Base):
    __tablename__ = "acl_resources"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    resource_id: Mapped[str] = mapped_column(Text, index=True)
    title: Mapped[str | None] = mapped_column(Text)
    parent_id: Mapped[str | None] = mapped_column(Text)

    module: Mapped[Module] = relationship(back_populates="acl_resources")


class ModuleIndexer(Base):
    __tablename__ = "module_indexers"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    indexer_id: Mapped[str] = mapped_column(Text, index=True)
    view_id: Mapped[str | None] = mapped_column(Text)
    class_name: Mapped[str | None] = mapped_column(Text)

    module: Mapped[Module] = relationship(back_populates="indexers")


class ModuleMview(Base):
    __tablename__ = "module_mviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    view_id: Mapped[str] = mapped_column(Text, index=True)
    class_name: Mapped[str | None] = mapped_column(Text)
    group_name: Mapped[str | None] = mapped_column(Text)

    module: Mapped[Module] = relationship(back_populates="mviews")


class ModuleRoute(Base):
    __tablename__ = "module_routes"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    # "frontend" or "adminhtml" -- Magento's own route id/frontName
    # uniqueness is scoped per area, not global, so area is part of every
    # conflict-detection key, not just stored for display.
    area: Mapped[str] = mapped_column(Text)
    route_id: Mapped[str] = mapped_column(Text, index=True)
    front_name: Mapped[str] = mapped_column(Text, index=True)

    module: Mapped[Module] = relationship(back_populates="routes")


class ModuleWidget(Base):
    __tablename__ = "module_widgets"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    # No area column, unlike ModuleRoute -- Magento merges every etc/widget.xml
    # into one global id namespace.
    widget_id: Mapped[str] = mapped_column(Text, index=True)
    class_name: Mapped[str] = mapped_column(Text)

    module: Mapped[Module] = relationship(back_populates="widgets")


class ModuleLayoutOp(Base):
    """One operation from a module's view/{area}/layout/{handle}.xml: a block or
    container it declares, references, removes or moves. `target` is the block
    class for declare_block and the destination for move, otherwise None.
    """

    __tablename__ = "module_layout_ops"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    area: Mapped[str] = mapped_column(Text)
    handle: Mapped[str] = mapped_column(Text, index=True)
    op: Mapped[str] = mapped_column(Text)
    element_name: Mapped[str] = mapped_column(Text, index=True)
    target: Mapped[str | None] = mapped_column(Text)
    file_path: Mapped[str] = mapped_column(Text)
    line: Mapped[int | None] = mapped_column(Integer)

    module: Mapped[Module] = relationship(back_populates="layout_ops")


class ModuleExtensionAttribute(Base):
    """One field a module adds to a data interface in etc/extension_attributes.xml."""

    __tablename__ = "module_extension_attributes"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    for_interface: Mapped[str] = mapped_column(Text, index=True)
    code: Mapped[str] = mapped_column(Text, index=True)
    attr_type: Mapped[str] = mapped_column(Text)
    line: Mapped[int | None] = mapped_column(Integer)

    module: Mapped[Module] = relationship(back_populates="extension_attributes")


class ModuleMenuItem(Base):
    __tablename__ = "module_menu_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    menu_item_id: Mapped[str] = mapped_column(Text, index=True)
    title: Mapped[str | None] = mapped_column(Text)

    module: Mapped[Module] = relationship(back_populates="menu_items")


class ModuleCacheType(Base):
    __tablename__ = "module_cache_types"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    cache_type_id: Mapped[str] = mapped_column(Text, index=True)
    instance: Mapped[str | None] = mapped_column(Text)

    module: Mapped[Module] = relationship(back_populates="cache_types")


class ModuleEmailTemplate(Base):
    __tablename__ = "module_email_templates"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    template_id: Mapped[str] = mapped_column(Text, index=True)
    label: Mapped[str | None] = mapped_column(Text)
    file: Mapped[str | None] = mapped_column(Text)
    type: Mapped[str | None] = mapped_column(Text)
    area: Mapped[str | None] = mapped_column(Text)

    module: Mapped[Module] = relationship(back_populates="email_templates")


class DbColumn(Base):
    __tablename__ = "db_columns"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    table_name: Mapped[str] = mapped_column(Text, index=True)
    column_name: Mapped[str] = mapped_column(Text)
    xsi_type: Mapped[str] = mapped_column(Text)
    nullable: Mapped[bool | None] = mapped_column(Boolean)

    module: Mapped[Module] = relationship(back_populates="db_columns")


class QueueBinding(Base):
    __tablename__ = "queue_bindings"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    topic: Mapped[str] = mapped_column(Text, index=True)
    destination: Mapped[str | None] = mapped_column(Text)
    consumer_name: Mapped[str | None] = mapped_column(Text)
    handler_class: Mapped[str | None] = mapped_column(Text)
    handler_method: Mapped[str | None] = mapped_column(Text)

    module: Mapped[Module] = relationship(back_populates="queue_bindings")


class FileHash(Base):
    __tablename__ = "file_hashes"
    __table_args__ = (UniqueConstraint("module_id", "relative_path", name="uq_file_hashes_module_relpath"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"))
    relative_path: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(Text)
    analyzed: Mapped[bool] = mapped_column(Boolean, default=False)

    module: Mapped[Module] = relationship(back_populates="file_hashes")


class ModuleQualityFinding(Base):
    """One parser-only quality-check finding (Phase 9). Facts come from
    parsers, never AI — see CLAUDE.md anti-hallucination rules. Full-replace
    per scan, same as PhpClass/DiPlugin/EventObserver.
    """

    __tablename__ = "module_quality_findings"
    __table_args__ = (
        # Kept in sync with the cumulative effect of every
        # ck_module_quality_findings_check_type migration (0009 through the
        # latest) -- this text is never applied directly (the real schema
        # always comes from `alembic upgrade head`, confirmed by
        # tests/conftest.py), but it drifted out of sync with the real
        # constraint for a long stretch before this comment was added, so
        # keep it current rather than letting it mislead a future reader.
        CheckConstraint(
            "check_type IN ('composer_completeness','deprecated_annotation','hardcoded_secret',"
            "'security_advisory','abandoned_dependency','outdated_dependency',"
            "'phpstan_error','phpmd_issue','phpcs_violation','php_compat_issue',"
            "'magento_php_incompatible','magento_version_blocker','plugin_conflict','phpmetrics_issue',"
            "'composer_conflict','webapi_route_conflict','db_schema_conflict','circular_dependency',"
            "'license_risk','phpunit_failure','preference_conflict','cron_job_conflict',"
            "'graphql_field_conflict','acl_resource_conflict','missing_acl',"
            "'indexer_id_conflict','view_id_conflict','route_id_conflict','frontname_conflict',"
            "'virtual_type_conflict','widget_id_conflict','menu_item_id_conflict','cache_type_conflict',"
            "'email_template_id_conflict','layout_removed_element_used','layout_move_conflict',"
            "'extension_attribute_type_conflict','undeclared_dependency')",
            name="ck_module_quality_findings_check_type",
        ),
        CheckConstraint(
            "severity IN ('blocking','warning','info')", name="ck_module_quality_findings_severity"
        ),
        Index("ix_module_quality_findings_module_id", "module_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"))
    check_type: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(Text)
    file_path: Mapped[str | None] = mapped_column(Text)
    line: Mapped[int | None] = mapped_column(Integer)
    message: Mapped[str] = mapped_column(Text)

    module: Mapped[Module] = relationship(back_populates="quality_findings")


class ComposerPackageRequirement(Base):
    """One third-party `require`/`require-dev` entry from a module's
    composer.json (Phase 10). Separate from `ModuleDependency`, which is
    Magento's own `module.xml` `<sequence>` concept, not a Composer package.
    Full-replace per scan, same pattern as `ModuleQualityFinding`.
    """

    __tablename__ = "composer_package_requirements"
    __table_args__ = (Index("ix_composer_package_requirements_module_id", "module_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"))
    package_name: Mapped[str] = mapped_column(Text)
    constraint: Mapped[str] = mapped_column(Text)
    is_dev: Mapped[bool] = mapped_column(Boolean, default=False)

    module: Mapped[Module] = relationship(back_populates="composer_requirements")


class PackagistCache(Base):
    """A single shared TTL cache for every Packagist-backed check (security
    advisories, abandoned/outdated dependencies) — one table, not one per
    scanner. TTL is enforced at read time by the caller comparing
    `fetched_at` to now, not stored here. Mirrors v1's own `packagist_cache`
    table, confirmed to be shared the same way (see docs/v1-port-roadmap.md).
    """

    __tablename__ = "packagist_cache"

    cache_key: Mapped[str] = mapped_column(Text, primary_key=True)
    response_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AnalysisCache(Base):
    __tablename__ = "analysis_cache"
    __table_args__ = (
        UniqueConstraint("content_hash", "model", "prompt_version", "kind", name="uq_analysis_cache_key"),
        # Kept in sync with the cumulative effect of every ck_analysis_cache_kind
        # migration (0004 through the latest) for the same reason as
        # ModuleQualityFinding's own CheckConstraint comment above -- this text
        # is never applied directly (alembic upgrade head is the real schema
        # source), but had already drifted out of sync once (missing 'rerank')
        # before this comment was added.
        CheckConstraint(
            "kind IN ('file_summary','module_synthesis','embedding','chat','rerank','query_rewrite','remediation')",
            name="ck_analysis_cache_kind",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    content_hash: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    response: Mapped[dict[str, Any]] = mapped_column(JSONB)
    tokens_in: Mapped[int] = mapped_column(Integer)
    tokens_out: Mapped[int] = mapped_column(Integer)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 6))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FileAnalysis(Base):
    __tablename__ = "file_analyses"
    __table_args__ = (UniqueConstraint("module_id", "relative_path", name="uq_file_analyses_module_relpath"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"))
    relative_path: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(Text)
    cache_id: Mapped[int] = mapped_column(ForeignKey("analysis_cache.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ModuleDocument(Base):
    """AI-synthesized module documentation (jsonb). See app.analyzer.schemas.ModuleDoc for the shape."""

    __tablename__ = "module_docs"

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), unique=True)
    content_hash: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(Text)
    cache_id: Mapped[int] = mapped_column(ForeignKey("analysis_cache.id"), index=True)
    doc: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Chunk(Base):
    """A unit of the hybrid-search index: one module summary, one file summary, or
    one plugin/observer method's extracted source. See CLAUDE.md "Multi-level index".
    """

    __tablename__ = "chunks"
    __table_args__ = (
        CheckConstraint("chunk_type IN ('module','file','method')", name="ck_chunks_chunk_type"),
        Index("ix_chunks_module_id", "module_id"),
        Index("ix_chunks_method_id", "method_id"),
        Index("ix_chunks_module_chunk_type", "module_id", "chunk_type"),
        Index("ix_chunks_relative_path", "relative_path"),
        Index(
            "ix_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_chunks_tsv_gin", "tsv", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"))
    chunk_type: Mapped[str] = mapped_column(Text)
    relative_path: Mapped[str | None] = mapped_column(Text)
    method_id: Mapped[int | None] = mapped_column(ForeignKey("php_class_methods.id", ondelete="SET NULL"))
    content_hash: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    # Must match EMBEDDING_DIMENSIONS / the migrations (see
    # alembic/versions/0013_configurable_embedding_dimension.py) — this is the
    # Python-side type SQLAlchemy uses to build bound-parameter casts, independent of
    # the actual DB column type, so it has to track the same setting or inserts fail
    # with "expected N dimensions" regardless of what the real column accepts.
    embedding: Mapped[list[float]] = mapped_column(Vector(settings.embedding_dimensions))
    tsv: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english', text)", persisted=True)
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    module: Mapped[Module] = relationship(back_populates="chunks")


class RuntimeLlmConfig(Base):
    """BYOK override for the LLM/embedding model+key, settable via the /settings
    UI without editing .env or restarting containers. Single-row table (id=1) —
    absence of a row, or a null field, means "use the .env default" (see
    app/runtime_config.py). See CLAUDE.md "LLM" row: BYOK.
    """

    __tablename__ = "runtime_llm_config"

    id: Mapped[int] = mapped_column(primary_key=True)
    llm_model: Mapped[str | None] = mapped_column(Text)
    llm_api_key: Mapped[str | None] = mapped_column(Text)
    llm_api_base: Mapped[str | None] = mapped_column(Text)
    embedding_model: Mapped[str | None] = mapped_column(Text)
    embedding_api_key: Mapped[str | None] = mapped_column(Text)
    embedding_api_base: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ModuleRemoval(Base):
    """A module a scan found gone from disk. Its own row and history are deleted
    then, so this is what the weekly digest and the fleet trend know about it."""

    __tablename__ = "module_removals"

    id: Mapped[int] = mapped_column(primary_key=True)
    repo_root: Mapped[str] = mapped_column(Text)
    module_name: Mapped[str] = mapped_column(Text)
    # When the module was first scanned.
    known_since: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    removed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    # Its findings in the last history snapshot. A change earlier in the same week
    # is therefore not told apart in the digest's fleet-wide delta.
    total_findings: Mapped[int] = mapped_column(Integer)
    # Its history snapshots, oldest first, as [scanned_at, finding_counts] pairs: the
    # fleet trend still needs them. Empty for removals recorded before this column.
    history: Mapped[list[Any]] = mapped_column(JSONB, server_default="[]")


class ModuleHistorySnapshot(Base):
    """Phase 16: one row per module per *change* (not per scan — see
    app/scanner/history.py's dedup logic) so a module/repo page can answer
    "what got better or worse since last scan," not just "what's true right
    now." Written after Phase C's cross-module conflict detection, since
    that's when a module's finding_counts are actually complete for this
    scan. finding_counts mirrors the same dict[check_type, count] shape
    ModuleSummary/RepoSummary already expose, not a full copy of the
    findings themselves.
    """

    __tablename__ = "module_history_snapshots"
    __table_args__ = (Index("ix_module_history_snapshots_module_id", "module_id", "scanned_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"))
    scanned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    current_hash: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool | None] = mapped_column(Boolean)
    finding_counts: Mapped[dict[str, Any]] = mapped_column(JSONB)

    module: Mapped[Module] = relationship(back_populates="history_snapshots")
