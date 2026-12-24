"""Remember which phpcs rules of its own a module was checked with.

NULL also stands for "not known yet", so the next scan runs phpcs once more on
every module that has its own rules.

Revision ID: 0063
Revises: 0062
Create Date: 2026-12-24

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0063"
down_revision: str | None = "0062"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("modules", sa.Column("phpcs_rules_hash", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("modules", "phpcs_rules_hash")
