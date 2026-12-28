from datetime import datetime, timezone
from typing import TYPE_CHECKING, List, Optional
import uuid

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.browser_session import BrowserSession
    from app.models.execution_log import ExecutionLog
    from app.models.workflow import Workflow


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Task(Base):
    """Represents a user-submitted automation task."""

    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: f"task-{uuid.uuid4().hex[:12]}",
    )
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(String(32), nullable=False, default="autonomous")
    browser_engine: Mapped[str] = mapped_column(String(32), nullable=False, default="playwright")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued", index=True)

    headless: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    max_steps: Mapped[int] = mapped_column(Integer, nullable=False, default=25)
    strict_verification: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    session_id: Mapped[Optional[str]] = mapped_column(
        String(64),
        ForeignKey("browser_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )
    workflow_id: Mapped[Optional[str]] = mapped_column(
        String(64),
        ForeignKey("workflows.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    parent_task_id: Mapped[Optional[str]] = mapped_column(
        String(64),
        ForeignKey("tasks.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    user_id: Mapped[Optional[str]] = mapped_column(
        String(64),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    target_url: Mapped[Optional[str]] = mapped_column(String(2048), nullable=True)
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    plan_json: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    extracted_data_json: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    structured_results_json: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    verifications_json: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    pending_approval_step: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    approved_steps_json: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    steps: Mapped[List["TaskExecutionStep"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="TaskExecutionStep.step_index",
    )
    logs: Mapped[List["ExecutionLog"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="ExecutionLog.created_at",
    )
    session: Mapped[Optional["BrowserSession"]] = relationship(back_populates="tasks")
    workflow: Mapped[Optional["Workflow"]] = relationship(back_populates="tasks")


class TaskExecutionStep(Base):
    """Represents a discrete step within a task execution trace."""

    __tablename__ = "task_execution_steps"

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: f"step-{uuid.uuid4().hex[:12]}",
    )
    task_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("tasks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    step_index: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(255), nullable=False)
    target: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    selector: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    task: Mapped["Task"] = relationship(back_populates="steps")
