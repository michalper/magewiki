"""Run the unit tests once more on every module that has any.

A test suite that crashed used to count as "no tests", with the numbers of an
earlier run kept. An unchanged module is otherwise never re-checked.

Revision ID: 0061
Revises: 0060
Create Date: 2026-12-24

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0061"
down_revision: str | None = "0060"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE modules SET php_checks_not_run = array_append(php_checks_not_run, 'phpunit') "
        "WHERE has_tests AND NOT 'phpunit' = ANY(php_checks_not_run)"
    )


def downgrade() -> None:
    pass
