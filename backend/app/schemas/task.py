from datetime import datetime
from typing import Any, Dict, List, Literal, Optional, Set

from pydantic import BaseModel, Field, field_validator

from app.schemas.common import CamelModel
from app.schemas.extraction import StructuredExtractionResult
from app.schemas.plan import TaskExecutionPlan

ExecutionMode = Literal["autonomous", "supervised", "verify-only"]
TaskStatus = Literal[
    "queued",
    "planning",
    "awaiting_approval",
    "running",
    "paused",
    "completed",
    "failed",
    "cancelled",
]


class TaskCreate(BaseModel):
    """Request payload for POST /api/tasks."""

    prompt: str = Field(..., min_length=1, max_length=4000)
    mode: ExecutionMode = "autonomous"
    headless: bool = True
    max_steps: int = Field(default=25, ge=1, le=200)
    strict_verification: bool = True
    target_url: Optional[str] = Field(default=None, max_length=2048)
    auto_run: bool = False


class TaskStepResponse(CamelModel):
    """Serialized task execution step."""

    id: str
    index: int = Field(validation_alias="step_index")
    action: str
    target: Optional[str] = None
    selector: Optional[str] = None
    status: str
    duration_ms: Optional[int] = None
    timestamp: datetime
    note: Optional[str] = None


class VerificationCheckSchema(CamelModel):
    """Serialized verification check."""

    id: str
    label: str
    type: Literal["dom", "visual", "network", "assertion"]
    status: Literal["passed", "pending", "failed"]
    detail: str
    confidence: Optional[float] = None
    timestamp: datetime


class TaskResponse(CamelModel):
    """Serialized task record matching the frontend TaskRun contract."""

    id: str
    prompt: str
    mode: str
    status: str
    created_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    duration_ms: Optional[int] = None
    session_id: Optional[str] = None
    target_url: Optional[str] = None
    steps: List[TaskStepResponse] = Field(default_factory=list)
    verifications: List[VerificationCheckSchema] = Field(
        default_factory=list,
        validation_alias="verifications_json",
    )
    plan: Optional[Dict[str, Any]] = Field(
        default=None,
        validation_alias="plan_json",
    )
    extracted_data: List[Any] = Field(
        default_factory=list,
        validation_alias="extracted_data_json",
    )
    structured_results: Optional[StructuredExtractionResult] = Field(
        default=None,
        validation_alias="structured_results_json",
    )
    pending_approval_step: Optional[int] = None
    error_message: Optional[str] = None

    @field_validator("verifications", "extracted_data", mode="before")
    @classmethod
    def coerce_none_to_list(cls, value: Any) -> Any:
        return [] if value is None else value


class TaskExecuteRequest(BaseModel):
    """Request payload for POST /api/tasks/{task_id}/execute."""

    plan: TaskExecutionPlan
    session_id: Optional[str] = None
    approved_steps: Set[int] = Field(default_factory=set)
    headless: Optional[bool] = None


class TaskApprovalRequest(BaseModel):
    """Request payload for POST /api/tasks/{task_id}/approve."""

    approve: bool = True
    step_number: Optional[int] = Field(default=None, ge=1)


class TaskAnswersRequest(BaseModel):
    """Request payload for POST /api/tasks/{task_id}/answers."""

    answers: Dict[str, Any] = Field(..., min_length=1)
