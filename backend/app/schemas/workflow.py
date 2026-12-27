from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import Field, field_validator

from app.schemas.common import CamelModel
from app.schemas.task import ExecutionMode, TaskResponse

WorkflowExecutionMode = Literal["ai_plan", "replay_steps"]


class WorkflowStepSchema(CamelModel):
    """Single step definition inside a workflow template."""

    id: str = Field(..., min_length=1, max_length=64)
    title: str = Field(..., min_length=1, max_length=255)
    action_type: str = Field(..., min_length=1, max_length=64)
    instruction: str = Field(..., min_length=1, max_length=2000)
    target: Optional[str] = Field(default=None, max_length=1024)
    selector: Optional[str] = Field(default=None, max_length=512)
    value: Optional[str] = Field(default=None, max_length=2000)
    requires_approval: bool = False

    @field_validator("id", "title", "action_type", "instruction")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be blank.")
        return cleaned


class WorkflowParameterSchema(CamelModel):
    """Parameterized input definition for a reusable workflow."""

    name: str = Field(..., min_length=1, max_length=64)
    label: str = Field(..., min_length=1, max_length=128)
    default_value: Optional[str] = Field(default=None, max_length=1000)
    required: bool = False

    @field_validator("name", "label")
    @classmethod
    def _strip_required_param(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Parameter field must not be blank.")
        return cleaned


class WorkflowCreate(CamelModel):
    """Request payload for POST /api/workflows."""

    name: str = Field(..., min_length=1, max_length=255)
    description: str = Field(default="", max_length=2000)
    category: str = Field(default="Operations", min_length=1, max_length=64)
    schedule: Optional[str] = Field(default="On-Demand", max_length=128)
    estimated_duration: str = Field(default="~45s", min_length=1, max_length=64)
    prompt_template: str = Field(..., min_length=1, max_length=4000)
    steps: List[WorkflowStepSchema] = Field(default_factory=list)
    execution_mode: WorkflowExecutionMode = "ai_plan"
    parameters: List[WorkflowParameterSchema] = Field(default_factory=list)
    source_task_id: Optional[str] = Field(default=None, max_length=64)

    @field_validator("name", "category", "estimated_duration", "prompt_template")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be blank.")
        return cleaned


class WorkflowUpdate(CamelModel):
    """Request payload for PUT /api/workflows/{workflow_id}."""

    name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    description: Optional[str] = Field(default=None, max_length=2000)
    category: Optional[str] = Field(default=None, min_length=1, max_length=64)
    schedule: Optional[str] = Field(default=None, max_length=128)
    estimated_duration: Optional[str] = Field(default=None, min_length=1, max_length=64)
    prompt_template: Optional[str] = Field(default=None, min_length=1, max_length=4000)
    steps: Optional[List[WorkflowStepSchema]] = None
    execution_mode: Optional[WorkflowExecutionMode] = None
    parameters: Optional[List[WorkflowParameterSchema]] = None
    source_task_id: Optional[str] = Field(default=None, max_length=64)

    @field_validator("name", "category", "estimated_duration", "prompt_template")
    @classmethod
    def _strip_optional_non_empty(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be blank.")
        return cleaned


class WorkflowResponse(CamelModel):
    """Serialized workflow template matching the frontend contract."""

    id: str
    name: str
    description: str
    category: str
    schedule: Optional[str] = None
    estimated_duration: str
    prompt_template: str
    steps: List[WorkflowStepSchema] = Field(default_factory=list, validation_alias="steps_json")
    execution_mode: str = "ai_plan"
    parameters: List[WorkflowParameterSchema] = Field(
        default_factory=list, validation_alias="parameters_json"
    )
    source_task_id: Optional[str] = None
    run_count: int = 0
    last_run_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class WorkflowRunRequest(CamelModel):
    """Request payload for POST /api/workflows/{workflow_id}/run."""

    parameters: Dict[str, Any] = Field(default_factory=dict)
    mode: ExecutionMode = "autonomous"
    headless: bool = True
    max_steps: int = Field(default=25, ge=1, le=200)
    strict_verification: bool = True
    target_url: Optional[str] = Field(default=None, max_length=2048)
    auto_run: bool = True


class WorkflowRunResponse(CamelModel):
    """Response payload for POST /api/workflows/{workflow_id}/run."""

    workflow_id: str
    task_id: str
    status: str
    rendered_prompt: str
    run_count: int
    last_run_at: Optional[datetime] = None
    task: TaskResponse


class SaveTaskAsWorkflowRequest(CamelModel):
    """Request payload for POST /api/tasks/{task_id}/save-workflow."""

    name: str = Field(..., min_length=1, max_length=255)
    description: str = Field(default="", max_length=2000)
    category: str = Field(default="Operations", min_length=1, max_length=64)
    schedule: Optional[str] = Field(default="On-Demand", max_length=128)
    estimated_duration: Optional[str] = Field(default=None, max_length=64)
    execution_mode: WorkflowExecutionMode = "ai_plan"

    @field_validator("name", "category")
    @classmethod
    def _strip_save_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be blank.")
        return cleaned


class WorkflowRunHistoryItem(CamelModel):
    """Single execution record linked to a workflow via tasks.workflow_id."""

    task_id: str = Field(validation_alias="id")
    status: str
    prompt: str
    mode: str
    created_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    duration_ms: Optional[int] = None
    error_message: Optional[str] = None


class WorkflowRunStats(CamelModel):
    """Aggregated workflow execution statistics derived from real task rows."""

    total_runs: int
    successful_runs: int
    failed_runs: int
    success_rate: Optional[float] = None
    last_run_at: Optional[datetime] = None


class WorkflowRunHistoryResponse(CamelModel):
    """Paginated run history and analytics for a saved workflow."""

    workflow_id: str
    workflow_name: str
    limit: int
    offset: int
    total: int
    has_more: bool
    stats: WorkflowRunStats
    runs: List[WorkflowRunHistoryItem]
