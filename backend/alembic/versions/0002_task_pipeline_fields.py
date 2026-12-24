"""Add task pipeline persistence columns (plan, extracted data, verifications, approvals).

Revision ID: 0002_task_pipeline_fields
Revises: 0001_initial_schema
Create Date: 2026-12-23 14:05:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002_task_pipeline_fields"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("tasks") as batch_op:
        batch_op.add_column(sa.Column("plan_json", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("extracted_data_json", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("verifications_json", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("pending_approval_step", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("approved_steps_json", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("tasks") as batch_op:
        batch_op.drop_column("approved_steps_json")
        batch_op.drop_column("pending_approval_step")
        batch_op.drop_column("verifications_json")
        batch_op.drop_column("extracted_data_json")
        batch_op.drop_column("plan_json")
