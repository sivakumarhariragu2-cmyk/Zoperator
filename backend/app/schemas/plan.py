from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

PlannedActionType = Literal[
    "navigate",
    "click",
    "type",
    "select",
    "extract",
    "wait",
    "scroll",
    "verify",
    "assert",
    "excel_create",
    "excel_open",
    "excel_write",
    "excel_read",
    "excel_format",
    "excel_save",
    "excel_verify",
]


class PlannedStep(BaseModel):
    """Single structured step in an AI-generated browser execution plan."""

    step_number: int = Field(..., ge=1)
    action_type: PlannedActionType
    target_description: str = Field(..., min_length=1, max_length=1000)
    expected_outcome: str = Field(..., min_length=1, max_length=1000)
    verification_criteria: str = Field(..., min_length=1, max_length=1000)
    input_value: Optional[str] = Field(default=None, max_length=2000)

    @field_validator("target_description", "expected_outcome", "verification_criteria")
    @classmethod
    def strip_and_require_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be blank")
        return cleaned


class TaskExecutionPlan(BaseModel):
    """Validated structured execution plan returned by an AI provider."""

    task_objective: str = Field(..., min_length=1, max_length=2000)
    ordered_steps: List[PlannedStep] = Field(..., min_length=1)
    verification_criteria: List[str] = Field(..., min_length=1)
    provider: str = Field(default="gemini")
    model: Optional[str] = None

    @field_validator("task_objective")
    @classmethod
    def clean_objective(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("task_objective must not be blank")
        return cleaned

    @field_validator("ordered_steps")
    @classmethod
    def validate_step_ordering(cls, steps: List[PlannedStep]) -> List[PlannedStep]:
        expected = list(range(1, len(steps) + 1))
        actual = [step.step_number for step in steps]
        if actual != expected:
            raise ValueError(
                f"ordered_steps step_number must be sequential starting at 1 (got {actual})"
            )
        return steps

    @field_validator("verification_criteria")
    @classmethod
    def validate_criteria_non_empty(cls, items: List[str]) -> List[str]:
        cleaned = [item.strip() for item in items if item and item.strip()]
        if not cleaned:
            raise ValueError("verification_criteria must contain at least one criterion")
        return cleaned
