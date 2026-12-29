from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from app.schemas.common import CamelModel


class ExtensionPairStartResponse(CamelModel):
    pairing_code: str
    expires_at: datetime
    ttl_seconds: int


class ExtensionPairCompleteRequest(BaseModel):
    pairing_code: str = Field(..., min_length=4, max_length=16)
    extension_version: str = Field(default="1.0.0", max_length=32)
    browser_name: str = Field(default="Chrome", max_length=64)
    active_tab_url: Optional[str] = Field(default=None, max_length=2048)
    active_tab_title: Optional[str] = Field(default=None, max_length=512)


class ExtensionPairCompleteResponse(CamelModel):
    extension_id: str
    extension_token: str
    expires_at: datetime


class ExtensionHeartbeatRequest(BaseModel):
    active_tab_url: Optional[str] = Field(default=None, max_length=2048)
    active_tab_title: Optional[str] = Field(default=None, max_length=512)


class ExtensionStatusResponse(CamelModel):
    connected: bool
    extension_id: Optional[str] = None
    browser_name: Optional[str] = None
    extension_version: Optional[str] = None
    active_tab_url: Optional[str] = None
    active_tab_title: Optional[str] = None
    last_seen_at: Optional[datetime] = None


class ExtensionCommandPayload(CamelModel):
    command_id: str
    task_id: str
    step_number: int
    action: Literal[
        "navigate",
        "read_page",
        "find_element",
        "click",
        "type",
        "submit",
        "scroll",
        "wait",
        "extract",
        "verify",
        "check_auth",
    ]
    target: str = ""
    value: Optional[str] = None
    expected_outcome: str = ""


class ExtensionNextCommandResponse(CamelModel):
    has_command: bool
    command: Optional[ExtensionCommandPayload] = None
    finished_task_ids: List[str] = Field(default_factory=list)


class ExtensionCommandResultRequest(BaseModel):
    status: Literal["completed", "login_required", "blocked", "failed"]
    current_url: Optional[str] = Field(default=None, max_length=2048)
    page_title: Optional[str] = Field(default=None, max_length=512)
    extracted_data: Optional[List[Dict[str, Any]]] = None
    dom_hrefs: Optional[List[str]] = None
    record_type: Optional[str] = Field(default=None, max_length=32)
    error_message: Optional[str] = Field(default=None, max_length=2000)
    login_reason: Optional[str] = Field(default=None, max_length=1000)
    authenticated: Optional[bool] = None
    diagnostics: Optional[Dict[str, Any]] = None
    note: Optional[str] = Field(default=None, max_length=1000)
