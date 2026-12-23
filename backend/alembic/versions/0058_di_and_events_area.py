"""area on di_preferences, di_plugins, di_virtual_types and event_observers.

Only etc/di.xml and etc/events.xml used to be read, so everything a module
declares for one area (etc/frontend/di.xml, etc/adminhtml/events.xml, ...) was
missing. Existing rows all come from the global files; the next scan adds the
rest without any file hash changing, so no LLM re-analysis.

Revision ID: 0058
Revises: 0057
Create Date: 2026-12-23

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0058"
down_revision: str | None = "0057"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("di_preferences", "di_plugins", "di_virtual_types", "event_observers")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(table, sa.Column("area", sa.Text, server_default="global", nullable=False))


def downgrade() -> None:
    for table in _TABLES:
        # An older version knows only the global files and would show these as such.
        op.execute(f"DELETE FROM {table} WHERE area <> 'global'")  # noqa: S608 - constant table names
        op.drop_column(table, "area")
