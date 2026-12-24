from datetime import datetime
from typing import Any, Dict, Optional

from pydantic import BaseModel, Field

from app.schemas.common import CamelModel


class BrowserSessionCreate(BaseModel):
    """Request payload for POST /api/sessions."""

    label: str = Field(default="Managed Chromium Session", min_length=1, max_length=255)
    headless: Optional[bool] = None


class BrowserSessionNavigateRequest(BaseModel):
    """Request payload for POST /api/sessions/{session_id}/navigate."""

    url: str = Field(..., min_length=1, max_length=2048)


class BrowserSessionResponse(CamelModel):
    """Serialized browser session record."""

    id: str
    label: str
    engine: str
    status: str
    current_url: str
    page_title: str
    viewport: str
    latency_ms: Optional[int] = None
    memory_mb: Optional[int] = None
    created_at: Optional[datetime] = None
    last_heartbeat: datetime
    dom_summary: Optional[Dict[str, Any]] = None
