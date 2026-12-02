"""Remove research briefs and saved checks.

An earlier build of d7a1c3e5f9b2 created these four tables; the features were
removed, so any database that already has them drops them here. On a fresh
database they never existed and this is a no-op.

Revision ID: e3b8d1f4a6c7
Revises: d7a1c3e5f9b2
"""
from typing import Sequence, Union

from alembic import op


revision: str = 'e3b8d1f4a6c7'
down_revision: Union[str, Sequence[str], None] = 'd7a1c3e5f9b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    for table in ("check_runs", "saved_checks", "brief_versions", "research_briefs"):
        op.execute(f"DROP TABLE IF EXISTS {table}")


def downgrade() -> None:
    pass
