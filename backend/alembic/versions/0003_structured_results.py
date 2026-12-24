"""Add structured_results_json column to tasks table.

Revision ID: 0003_structured_results
Revises: 0002_task_pipeline_fields
Create Date: 2026-12-23 15:45:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0003_structured_results"
down_revision: Union[str, None] = "0002_task_pipeline_fields"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("tasks") as batch_op:
        batch_op.add_column(sa.Column("structured_results_json", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("tasks") as batch_op:
        batch_op.drop_column("structured_results_json")
