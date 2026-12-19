"""Index foreign-key columns that had no index.

Every scan deletes and reinserts each module's parsed facts with
DELETE ... WHERE module_id = :id on about twenty child tables, and deleting a
module or a PHP class cascades through the same columns. Without an index on
the referencing column each of those is a full table scan, repeated per module.

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-19

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0053"
down_revision: str | None = "0052"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = [
    ("acl_resources", "module_id"),
    ("chunks", "method_id"),
    ("config_fields", "module_id"),
    ("cron_jobs", "module_id"),
    ("db_columns", "module_id"),
    ("db_tables", "module_id"),
    ("di_plugins", "module_id"),
    ("di_preferences", "module_id"),
    ("di_virtual_types", "module_id"),
    ("event_observers", "module_id"),
    ("file_analyses", "cache_id"),
    ("graphql_fields", "module_id"),
    ("module_cache_types", "module_id"),
    ("module_dependencies", "module_id"),
    ("module_docs", "cache_id"),
    ("module_email_templates", "module_id"),
    ("module_indexers", "module_id"),
    ("module_menu_items", "module_id"),
    ("module_mviews", "module_id"),
    ("module_routes", "module_id"),
    ("module_widgets", "module_id"),
    ("php_class_methods", "class_id"),
    ("queue_bindings", "module_id"),
    ("webapi_routes", "module_id"),
]


def upgrade() -> None:
    for table, column in _COLUMNS:
        op.create_index(f"ix_{table}_{column}", table, [column])


def downgrade() -> None:
    for table, column in _COLUMNS:
        op.drop_index(f"ix_{table}_{column}", table_name=table)
