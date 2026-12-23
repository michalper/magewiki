"""PHP enums are cataloged like classes. php_parse_cache is keyed by file content
alone and its entries lack them, so it is cleared once; the next scan parses
again with tree-sitter. No file hash changes, so no LLM re-analysis.

Revision ID: 0059
Revises: 0058
Create Date: 2026-12-23

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0059"
down_revision: str | None = "0058"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DELETE FROM php_parse_cache")


def downgrade() -> None:
    op.execute("DELETE FROM php_parse_cache")
