from typing import Any, Dict, List, Literal, Optional

from pydantic import Field

from app.schemas.common import CamelModel

ExtractionRecordType = Literal["product", "article", "table", "key_value", "generic"]


class StructuredExtractionResult(CamelModel):
    """Typed structured extraction payload persisted and returned by the API."""

    type: ExtractionRecordType = "generic"
    records: List[Dict[str, Any]] = Field(default_factory=list)
    total_extracted: int = 0
    requested_count: Optional[int] = None
    warnings: List[str] = Field(default_factory=list)
