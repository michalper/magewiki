"""Keep method chunks when a rescan replaces a module's PHP classes.

Every rescan deletes and reinserts the module's php_classes rows, and that
delete cascaded through php_class_methods into chunks. embed_chunks only
re-runs when files changed, so an unchanged module lost its method chunks on
every scan. SET NULL keeps the chunk; the next embed_chunks rebuilds it with
the new method id anyway.

Revision ID: 0052
Revises: 0051
Create Date: 2026-12-19

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0052"
down_revision: str | None = "0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("chunks_method_id_fkey", "chunks", type_="foreignkey")
    op.create_foreign_key(
        "chunks_method_id_fkey", "chunks", "php_class_methods", ["method_id"], ["id"], ondelete="SET NULL"
    )


def downgrade() -> None:
    op.drop_constraint("chunks_method_id_fkey", "chunks", type_="foreignkey")
    op.create_foreign_key(
        "chunks_method_id_fkey", "chunks", "php_class_methods", ["method_id"], ["id"], ondelete="CASCADE"
    )
