"""Add nullable tasks.parent_task_id column for deterministic task replay lineage.

Revision ID: 0006_task_replay_lineage
Revises: 0005_workflow_metadata
Create Date: 2026-12-26 13:40:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0006_task_replay_lineage"
down_revision: Union[str, None] = "0005_workflow_metadata"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("tasks") as batch_op:
        batch_op.add_column(
            sa.Column("parent_task_id", sa.String(length=64), nullable=True)
        )
        batch_op.create_index("ix_tasks_parent_task_id", ["parent_task_id"], unique=False)
        batch_op.create_foreign_key(
            "fk_tasks_parent_task_id_tasks",
            "tasks",
            ["parent_task_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("tasks") as batch_op:
        batch_op.drop_constraint("fk_tasks_parent_task_id_tasks", type_="foreignkey")
        batch_op.drop_index("ix_tasks_parent_task_id")
        batch_op.drop_column("parent_task_id")
