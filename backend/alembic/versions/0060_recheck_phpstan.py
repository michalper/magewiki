"""Run PHPStan once more on every module.

Empty stand-ins for Magento's classes used to replace the real ones, which
reported errors that don't exist and hid real ones. An unchanged module is
otherwise never re-checked. This costs one PHPStan run per module on the next
scan, no LLM calls.

Revision ID: 0060
Revises: 0059
Create Date: 2026-12-23

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0060"
down_revision: str | None = "0059"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE modules SET php_checks_not_run = array_append(php_checks_not_run, 'phpstan') "
        "WHERE NOT 'phpstan' = ANY(php_checks_not_run)"
    )


def downgrade() -> None:
    pass
