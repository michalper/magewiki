"""Constructor dependencies: the classes each PHP class takes in __construct,
plus the packages each module declares in composer.json require/suggest.
Feeds find_by_class's injected_by, get_removal_impact's direct_code_dependents
and the undeclared_dependency check.

php_parse_cache is cleared once: it is keyed by file content alone, and
entries cached before this revision have no constructor dependencies. The next
scan re-parses with tree-sitter -- no file hash changes, so no LLM re-analysis.

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-19

"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0056"
down_revision: str | None = "0055"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "php_classes",
        sa.Column("constructor_dependencies", postgresql.ARRAY(sa.Text), server_default="{}", nullable=False),
    )
    op.create_index(
        "ix_php_classes_constructor_dependencies",
        "php_classes",
        ["constructor_dependencies"],
        postgresql_using="gin",
    )
    op.add_column("modules", sa.Column("composer_declared_packages", postgresql.ARRAY(sa.Text), nullable=True))
    op.execute("DELETE FROM php_parse_cache")
    op.drop_constraint("ck_module_quality_findings_check_type", "module_quality_findings", type_="check")
    op.create_check_constraint(
        "ck_module_quality_findings_check_type",
        "module_quality_findings",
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
    )


def downgrade() -> None:
    op.execute("DELETE FROM module_quality_findings WHERE check_type = 'undeclared_dependency'")
    op.drop_constraint("ck_module_quality_findings_check_type", "module_quality_findings", type_="check")
    op.create_check_constraint(
        "ck_module_quality_findings_check_type",
        "module_quality_findings",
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
        "'extension_attribute_type_conflict')",
    )
    op.drop_column("modules", "composer_declared_packages")
    op.drop_index("ix_php_classes_constructor_dependencies", table_name="php_classes")
    op.drop_column("php_classes", "constructor_dependencies")
    # Cached entries written by this revision carry the extra field; harmless
    # to an older reader, but cleared for symmetry.
    op.execute("DELETE FROM php_parse_cache")
