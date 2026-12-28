from datetime import datetime, timezone
from typing import Any, Dict

from sqlalchemy import DateTime, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class GmailTokenRecord(Base):
    """Durable database-backed Gmail OAuth token store for production deployments."""

    __tablename__ = "gmail_tokens"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default="default")
    token_json: Mapped[Dict[str, Any]] = mapped_column(JSON, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
