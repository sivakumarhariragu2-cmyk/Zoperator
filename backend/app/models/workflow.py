from datetime import datetime, timezone
from typing import Any, List, Optional
import uuid

from sqlalchemy import DateTime, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Workflow(Base):
    """Represents a reusable browser automation workflow template."""

    __tablename__ = "workflows"

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: f"wf-{uuid.uuid4().hex[:12]}",
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="Operations")
    schedule: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    estimated_duration: Mapped[str] = mapped_column(String(64), nullable=False, default="~45s")
    prompt_template: Mapped[str] = mapped_column(Text, nullable=False)
    steps_json: Mapped[List[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )
