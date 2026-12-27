from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


def _to_camel(snake_str: str) -> str:
    parts = snake_str.split("_")
    return parts[0] + "".join(word.capitalize() for word in parts[1:])


class CamelDocModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=_to_camel,
        populate_by_name=True,
        from_attributes=True,
    )


class DocumentTable(CamelDocModel):
    name: str
    page_number: int = 1
    headers: List[str] = Field(default_factory=list)
    rows: List[List[Any]] = Field(default_factory=list)


class DocumentPage(CamelDocModel):
    page_number: int
    title: str
    text: str = ""
    headings: List[str] = Field(default_factory=list)
    tables: List[DocumentTable] = Field(default_factory=list)
    bounding_boxes: List[Dict[str, Any]] = Field(default_factory=list)
    ocr_used: bool = False


class DocumentContentPayload(CamelDocModel):
    pages: List[DocumentPage] = Field(default_factory=list)
    headings: List[str] = Field(default_factory=list)
    tables: List[DocumentTable] = Field(default_factory=list)
    ocr_used: bool = False
    ocr_provider: Optional[str] = None
    warnings: List[str] = Field(default_factory=list)


class DocumentEditRequest(BaseModel):
    pages: Optional[List[DocumentPage]] = None
    tables: Optional[List[DocumentTable]] = None
    notes: Optional[str] = None


class DocumentSummaryResponse(CamelDocModel):
    id: str
    original_filename: str
    file_type: str
    mime_type: Optional[str] = None
    size_bytes: int
    sha256: str
    page_count: int
    status: str
    error_message: Optional[str] = None
    has_edits: bool = False
    created_at: datetime
    updated_at: datetime


class DocumentDetailResponse(DocumentSummaryResponse):
    extracted: Optional[DocumentContentPayload] = None
    edited: Optional[DocumentContentPayload] = None


class DocumentOCRStatusResponse(CamelDocModel):
    sarvam_configured: bool
    tesseract_available: bool
    primary_provider: Literal["sarvam", "tesseract", "none"]
    tesseract_languages: List[str] = Field(default_factory=list)


DocumentAnalysisMode = Literal["summarize", "key_points", "explain"]


class DocumentCitation(CamelDocModel):
    page_number: int = Field(..., ge=1)
    excerpt: str = ""


class DocumentAnalyzeRequest(BaseModel):
    mode: DocumentAnalysisMode = "summarize"
    use_edited: bool = True
    page_numbers: Optional[List[int]] = None


class DocumentAnalyzeResponse(CamelDocModel):
    document_id: str
    mode: str
    summary: str
    key_points: List[str] = Field(default_factory=list)
    citations: List[DocumentCitation] = Field(default_factory=list)
    pages_analyzed: List[int] = Field(default_factory=list)
    total_chunks: int
    chunks_used: int
    provider: str
    model: Optional[str] = None


class DocumentChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=4000)


class DocumentChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    use_edited: bool = True
    page_numbers: Optional[List[int]] = None
    history: List[DocumentChatMessage] = Field(default_factory=list)


class DocumentChatResponse(CamelDocModel):
    document_id: str
    question: str
    answer: str
    grounded: bool = True
    insufficient_context: bool = False
    citations: List[DocumentCitation] = Field(default_factory=list)
    pages_consulted: List[int] = Field(default_factory=list)
    total_chunks: int
    chunks_used: int
    provider: str
    model: Optional[str] = None


class DocumentCompareRequest(BaseModel):
    doc_id_a: str = Field(..., min_length=1, max_length=64)
    doc_id_b: str = Field(..., min_length=1, max_length=64)
    use_edited: bool = True


class DocumentDiffItem(CamelDocModel):
    change_type: Literal["added", "removed", "modified"]
    location: str
    before: Optional[str] = None
    after: Optional[str] = None


class DocumentCompareResponse(CamelDocModel):
    doc_id_a: str
    doc_id_b: str
    filename_a: str
    filename_b: str
    additions_count: int
    removals_count: int
    modifications_count: int
    diffs: List[DocumentDiffItem] = Field(default_factory=list)
    ai_summary: str
    key_changes: List[str] = Field(default_factory=list)
    provider: str
    model: Optional[str] = None
