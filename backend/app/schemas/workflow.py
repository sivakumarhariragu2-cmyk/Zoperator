from typing import List, Optional

from pydantic import Field

from app.schemas.common import CamelModel


class WorkflowStepSchema(CamelModel):
    """Single step definition inside a workflow template."""

    id: str
    title: str
    action_type: str
    instruction: str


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
