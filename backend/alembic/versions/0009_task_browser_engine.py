"""Add tasks.browser_engine column for optional Browser Use engine selection.

Revision ID: 0009_task_browser_engine
Revises: 0008_users_and_generated_files
Create Date: 2026-12-28 18:50:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0009_task_browser_engine"
down_revision: Union[str, None] = "0008_users_and_generated_files"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("tasks") as batch_op:
        batch_op.add_column(
            sa.Column(
                "browser_engine",
                sa.String(length=32),
                nullable=False,
                server_default="playwright",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("tasks") as batch_op:
        batch_op.drop_column("browser_engine")
