"""Remember modules that are gone from disk, for the weekly digest.

Revision ID: 0064
Revises: 0063
Create Date: 2026-12-24

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0064"
down_revision: str | None = "0063"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "module_removals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("repo_root", sa.Text(), nullable=False),
        sa.Column("module_name", sa.Text(), nullable=False),
        sa.Column("known_since", sa.DateTime(timezone=True), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("total_findings", sa.Integer(), nullable=False),
    )
    op.create_index("ix_module_removals_removed_at", "module_removals", ["removed_at"])


def downgrade() -> None:
    op.drop_table("module_removals")
