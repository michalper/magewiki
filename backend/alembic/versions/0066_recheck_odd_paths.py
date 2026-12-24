"""Run PHPStan, phpcs and Rector once more on stores with "[", "]" or "*" in the path.

They also analysed the nested vendor/ and Test/ of each module there. An unchanged
module is otherwise never re-checked.

Revision ID: 0066
Revises: 0065
Create Date: 2026-12-24

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0066"
down_revision: str | None = "0065"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for tool in ("phpstan", "phpcs", "rector"):
        op.execute(
            sa.text(
                "UPDATE modules SET php_checks_not_run = array_append(php_checks_not_run, CAST(:tool AS text)) "
                "WHERE NOT CAST(:tool AS text) = ANY(php_checks_not_run) AND repo_root || '/' || path ~ '[][*]'"
            ).bindparams(tool=tool)
        )


def downgrade() -> None:
    pass
