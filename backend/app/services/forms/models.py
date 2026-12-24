from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

FormQuestionType = Literal[
    "short_answer",
    "paragraph",
    "multiple_choice",
    "checkboxes",
    "dropdown",
    "linear_scale",
    "multiple_choice_grid",
    "checkbox_grid",
    "date",
    "time",
    "file_upload",
    "unknown",
]


class FormOption(BaseModel):
    label: str
    value: Optional[str] = None
    selected: bool = False


class FormGridRow(BaseModel):
    row_label: str
    columns: List[str] = Field(default_factory=list)


class FormQuestion(BaseModel):
    question_id: str
    index: int
    label: str
    question_type: FormQuestionType
    required: bool = False
    options: List[FormOption] = Field(default_factory=list)
    grid_rows: List[FormGridRow] = Field(default_factory=list)
    grid_columns: List[str] = Field(default_factory=list)
    control_hint: Optional[str] = None
    supported: bool = True
    unsupported_reason: Optional[str] = None
    confidence: float = 1.0


class FormInspectionResult(BaseModel):
    platform: str
    url: str
    title: Optional[str] = None
    questions: List[FormQuestion] = Field(default_factory=list)
    has_submit_button: bool = False
    submit_label: Optional[str] = None
    confidence: float = 0.0
    warnings: List[str] = Field(default_factory=list)
    accessibility_summary: Optional[Dict[str, Any]] = None


class FormActionResult(BaseModel):
    question_id: str
    label: str
    question_type: FormQuestionType
    requested_value: Any = None
    status: Literal["filled", "skipped", "unsupported", "failed"]
    actual_value: Any = None
    note: Optional[str] = None


class FormFieldVerification(BaseModel):
    question_id: str
    label: str
    question_type: FormQuestionType
    expected_value: Any = None
    actual_value: Any = None
    passed: bool
    status: Literal["verified", "skipped", "unsupported", "failed"]
    note: Optional[str] = None


class FormSubmitResult(BaseModel):
    submitted: bool = False
    confirmed: bool = False
    confirmation_message: Optional[str] = None
    confirmation_url: Optional[str] = None
    error: Optional[str] = None


class FormExecutionReport(BaseModel):
    platform: str
    url: str
    form_title: Optional[str] = None
    inspection: FormInspectionResult
    actions: List[FormActionResult] = Field(default_factory=list)
    verifications: List[FormFieldVerification] = Field(default_factory=list)
    unsupported_controls: List[str] = Field(default_factory=list)
    paused_for_human: bool = False
    pause_reason: Optional[str] = None
    awaiting_submit_approval: bool = False
    submit_button_found: bool = False
    all_verifications_passed: bool = False
