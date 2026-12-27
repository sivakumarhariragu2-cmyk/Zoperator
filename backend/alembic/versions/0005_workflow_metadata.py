"""Add workflow metadata columns and nullable tasks.workflow_id relationship.

Revision ID: 0005_workflow_metadata
Revises: 0004_documents
Create Date: 2026-12-25 12:40:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0005_workflow_metadata"
down_revision: Union[str, None] = "0004_documents"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("workflows") as batch_op:
        batch_op.add_column(
            sa.Column(
                "execution_mode",
                sa.String(length=32),
                nullable=False,
                server_default="ai_plan",
            )
        )
        batch_op.add_column(
            sa.Column(
                "parameters_json",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'[]'"),
            )
        )
        batch_op.add_column(
            sa.Column("source_task_id", sa.String(length=64), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "run_count",
                sa.Integer(),
                nullable=False,
                server_default="0",
            )
        )
        batch_op.add_column(
            sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True)
        )

    with op.batch_alter_table("tasks") as batch_op:
        batch_op.add_column(
            sa.Column("workflow_id", sa.String(length=64), nullable=True)
        )
        batch_op.create_index("ix_tasks_workflow_id", ["workflow_id"], unique=False)
        batch_op.create_foreign_key(
            "fk_tasks_workflow_id_workflows",
            "workflows",
            ["workflow_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("tasks") as batch_op:
        batch_op.drop_constraint("fk_tasks_workflow_id_workflows", type_="foreignkey")
        batch_op.drop_index("ix_tasks_workflow_id")
        batch_op.drop_column("workflow_id")

    with op.batch_alter_table("workflows") as batch_op:
        batch_op.drop_column("last_run_at")
        batch_op.drop_column("run_count")
        batch_op.drop_column("source_task_id")
        batch_op.drop_column("parameters_json")
        batch_op.drop_column("execution_mode")
