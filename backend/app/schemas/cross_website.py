from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import Field, field_validator

from app.schemas.common import CamelModel
from app.schemas.task import ExecutionMode

SiteExecutionStatus = Literal["completed", "not_found", "blocked", "failed", "awaiting_approval"]
ComparisonOutcome = Literal["success", "partial_success", "failed"]


class CrossWebsiteCompareRequest(CamelModel):
    """Request payload for POST /api/cross-website/compare."""

    objective: str = Field(..., min_length=3, max_length=2000)
    urls: List[str] = Field(..., min_length=2, max_length=10)
    fields: List[str] = Field(default_factory=list, max_length=20)
    mode: ExecutionMode = "autonomous"
    headless: bool = True
    strict_verification: bool = True

    @field_validator("objective")
    @classmethod
    def _strip_objective(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Objective must be at least 3 characters.")
        return cleaned


class NormalizedComparisonRecord(CamelModel):
    """Single extracted record with original and normalized fields preserved separately."""

    website_url: str
    website_label: str
    record_url: Optional[str] = None
    original_values: Dict[str, Any] = Field(default_factory=dict)
    normalized_values: Dict[str, Any] = Field(default_factory=dict)
    is_duplicate: bool = False


class CrossWebsiteSiteResult(CamelModel):
    """Per-website execution status, records, and verification outcome."""

    website_url: str
    website_label: str
    status: SiteExecutionStatus
    duration_ms: Optional[int] = None
    error_message: Optional[str] = None
    verification_passed: bool = False
    verification_detail: str = ""
    records: List[NormalizedComparisonRecord] = Field(default_factory=list)


class MissingFieldEntry(CamelModel):
    """Tracks a field that was missing on a succeeded website or unavailable due to retailer failure/block."""

    website_url: str
    website_label: str
    field: str
    reason: Literal["missing_field", "retailer_unavailable", "retailer_blocked"] = "missing_field"


class ConflictingFieldEntry(CamelModel):
    """Tracks a field whose normalized values differ across succeeded websites."""

    field: str
    values_by_site: Dict[str, str] = Field(default_factory=dict)


class DuplicateRecordEntry(CamelModel):
    """Tracks a detected duplicate record across or within websites."""

    website_url: str
    website_label: str
    title: str
    record_url: Optional[str] = None
    duplicate_of_site: str


class LowestPriceSummary(CamelModel):
    """Lowest observed/confirmed price summary across completed matching product records."""

    website_label: str
    website_url: str
    price: str
    numeric_price: float
    valid_price_count: int
    is_confirmed_cheapest_overall: bool
    label: str


class CrossWebsiteComparisonReport(CamelModel):
    """Structured multi-website comparison report."""

    task_id: str
    objective: str
    outcome: ComparisonOutcome
    urls: List[str] = Field(default_factory=list)
    fields: List[str] = Field(default_factory=list)
    site_results: List[CrossWebsiteSiteResult] = Field(default_factory=list)
    comparison_rows: List[Dict[str, Any]] = Field(default_factory=list)
    missing_values: List[MissingFieldEntry] = Field(default_factory=list)
    conflicting_values: List[ConflictingFieldEntry] = Field(default_factory=list)
    duplicates: List[DuplicateRecordEntry] = Field(default_factory=list)
    lowest_price: Optional[LowestPriceSummary] = None
    attempted_count: int = 0
    successful_count: int = 0
    blocked_count: int = 0
    failed_count: int = 0
    unavailable_retailers: List[str] = Field(default_factory=list)
    created_at: datetime


class CrossWebsiteCompareResponse(CamelModel):
    """API response for POST /api/cross-website/compare."""

    task_id: str
    status: str
    report: CrossWebsiteComparisonReport
    verifications: List[Dict[str, Any]] = Field(default_factory=list)
