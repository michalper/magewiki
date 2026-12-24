"""Run PhpMetrics once more on every module, and phpcs on paths with a comma.

PhpMetrics skipped files with e.g. "test" in their name, and phpcs reported no
problems at all for a module whose path has a comma. An unchanged module is
otherwise never re-checked.

Revision ID: 0062
Revises: 0061
Create Date: 2026-12-24

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0062"
down_revision: str | None = "0061"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE modules SET php_checks_not_run = array_append(php_checks_not_run, 'phpmetrics') "
        "WHERE NOT 'phpmetrics' = ANY(php_checks_not_run)"
    )
    op.execute(
        "UPDATE modules SET php_checks_not_run = array_append(php_checks_not_run, 'phpcs') "
        "WHERE NOT 'phpcs' = ANY(php_checks_not_run) AND repo_root || '/' || path LIKE '%,%'"
    )


def downgrade() -> None:
    pass
