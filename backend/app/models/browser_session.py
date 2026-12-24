from datetime import datetime, timezone
from typing import TYPE_CHECKING, List, Optional
import uuid

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.task import Task


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class BrowserSession(Base):
    """Represents a managed browser session context."""

    __tablename__ = "browser_sessions"

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: f"sess-{uuid.uuid4().hex[:12]}",
    )
    label: Mapped[str] = mapped_column(String(255), nullable=False)
    engine: Mapped[str] = mapped_column(String(64), nullable=False, default="Chromium")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="idle", index=True)
    current_url: Mapped[str] = mapped_column(String(2048), nullable=False, default="")
    page_title: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    viewport: Mapped[str] = mapped_column(String(64), nullable=False, default="1440x900")
    latency_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    memory_mb: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_heartbeat: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    tasks: Mapped[List["Task"]] = relationship(back_populates="session")
