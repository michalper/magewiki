"""Layout XML facts: every block/container a module declares, references,
removes or moves in its view/{base,frontend,adminhtml}/layout/*.xml. Feeds
the layout_removed_element_used and layout_move_conflict cross-module checks
and the layout_handle/layout_element kinds of the chat's find_by_fact tool.

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-19

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0054"
down_revision: str | None = "0053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "module_layout_ops",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("module_id", sa.Integer, sa.ForeignKey("modules.id", ondelete="CASCADE"), nullable=False),
        sa.Column("area", sa.Text, nullable=False),
        sa.Column("handle", sa.Text, nullable=False),
        sa.Column("op", sa.Text, nullable=False),
        sa.Column("element_name", sa.Text, nullable=False),
        sa.Column("target", sa.Text, nullable=True),
        sa.Column("file_path", sa.Text, nullable=False),
        sa.Column("line", sa.Integer, nullable=True),
    )
    op.create_index("ix_module_layout_ops_module_id", "module_layout_ops", ["module_id"])
    op.create_index("ix_module_layout_ops_handle", "module_layout_ops", ["handle"])
    op.create_index("ix_module_layout_ops_element_name", "module_layout_ops", ["element_name"])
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
        "'email_template_id_conflict','layout_removed_element_used','layout_move_conflict')",
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM module_quality_findings "
        "WHERE check_type IN ('layout_removed_element_used', 'layout_move_conflict')"
    )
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
        "'email_template_id_conflict')",
    )
    op.drop_table("module_layout_ops")
