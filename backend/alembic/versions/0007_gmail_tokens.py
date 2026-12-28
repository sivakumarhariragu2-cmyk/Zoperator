"""Add gmail_tokens table for durable production Gmail OAuth token persistence.

Revision ID: 0007_gmail_tokens
Revises: 0006_task_replay_lineage
Create Date: 2026-12-28 12:25:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0007_gmail_tokens"
down_revision: Union[str, None] = "0006_task_replay_lineage"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "gmail_tokens",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("token_json", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("gmail_tokens")
