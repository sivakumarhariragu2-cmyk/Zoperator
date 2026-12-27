from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, List, Optional
import uuid

from sqlalchemy import DateTime, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.task import Task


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
    execution_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="ai_plan")
    parameters_json: Mapped[List[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    source_task_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    run_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    tasks: Mapped[List["Task"]] = relationship(back_populates="workflow")
