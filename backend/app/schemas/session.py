from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from app.schemas.common import CamelModel


class BrowserSessionCreate(BaseModel):
    """Request payload for POST /api/sessions."""

    label: str = Field(default="Managed Chromium Session", min_length=1, max_length=255)
    headless: Optional[bool] = None
    engine: str = Field(default="chromium", min_length=1, max_length=32)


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


class BrowserEngineInfoResponse(CamelModel):
    """Availability status of a genuine Playwright browser engine."""

    engine: str
    display_name: str
    available: bool
    reason: Optional[str] = None
    executable_path: Optional[str] = None


class BrowserSessionScreenshotResponse(CamelModel):
    """Captured PNG screenshot from an active browser session."""

    session_id: str
    image_base64: str
    mime_type: str = "image/png"
    current_url: str
    page_title: str
    captured_at: datetime


class CrossBrowserCheckRequest(BaseModel):
    """Request payload for POST /api/sessions/cross-browser-check."""

    url: str = Field(..., min_length=1, max_length=2048)
    engines: List[str] = Field(
        default_factory=lambda: ["chromium", "firefox", "webkit", "msedge"]
    )
    headless: Optional[bool] = None


class CrossBrowserEngineResult(CamelModel):
    """Per-engine verification result for Cross-Browser Intelligence."""

    engine: str
    display_name: str
    status: str  # passed | failed | unavailable
    final_url: Optional[str] = None
    page_title: Optional[str] = None
    heading: Optional[str] = None
    text_snippet: Optional[str] = None
    links_count: Optional[int] = None
    duration_ms: int = 0
    verified: bool = False
    error: Optional[str] = None


class CrossBrowserCheckResponse(CamelModel):
    """Aggregated Cross-Browser Intelligence check report."""

    url: str
    results: List[CrossBrowserEngineResult]
    checked_at: datetime


class BrowserSessionInteractRequest(BaseModel):
    """Direct user interaction forwarded to an active browser session (never logged/stored)."""

    action: str = Field(..., min_length=1, max_length=16)  # click | type | key
    x: Optional[float] = None
    y: Optional[float] = None
    text: Optional[str] = None
    key: Optional[str] = None
