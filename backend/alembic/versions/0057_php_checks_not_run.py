"""modules.php_checks_not_run: the PHP tools whose last run on a module gave no
result (sidecar down, timeout, crash), so that this isn't mistaken for clean
code and the next scan runs them again.

Existing modules can already hold such false "clean" results, and an unchanged
module is otherwise never re-checked, so they are marked here:
- modules in a store's vendor/: PHPStan and Rector used to skip them entirely;
- standalone modules and modules without a single finding from these tools:
  every tool, as there is no telling whether it ever ran.
This costs one PHP analysis per marked module on the next scan, no LLM calls.

Revision ID: 0057
Revises: 0056
Create Date: 2026-12-23

"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0057"
down_revision: str | None = "0056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "modules",
        sa.Column("php_checks_not_run", postgresql.ARRAY(sa.Text), server_default="{}", nullable=False),
    )
    op.execute("UPDATE modules SET php_checks_not_run = '{phpstan,rector}' WHERE path LIKE 'vendor/%'")
    op.execute(
        "UPDATE modules SET php_checks_not_run = '{phpstan,phpmd,phpcs,rector,phpmetrics,phpunit}' "
        "WHERE path = '.' OR NOT EXISTS (SELECT 1 FROM module_quality_findings f WHERE f.module_id = modules.id "
        "AND f.check_type IN ('phpstan_error','phpmd_issue','phpcs_violation','php_compat_issue','phpmetrics_issue'))"
    )


def downgrade() -> None:
    op.drop_column("modules", "php_checks_not_run")
