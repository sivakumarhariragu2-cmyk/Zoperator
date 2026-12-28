import logging
import time
from typing import List

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, NotFoundError
from app.db.session import get_db
from app.models.document import DocumentRecord
from app.schemas.document import (
    DocumentAnalyzeRequest,
    DocumentAnalyzeResponse,
    DocumentChatRequest,
    DocumentChatResponse,
    DocumentCompareRequest,
    DocumentCompareResponse,
    DocumentContentPayload,
    DocumentDetailResponse,
    DocumentEditRequest,
    DocumentOCRStatusResponse,
    DocumentSummaryResponse,
)
from app.services.document_ai import DocumentAIService, get_document_ai_service
from app.services.document_processor import (
    DocumentProcessor,
    get_document_processor,
)

router = APIRouter(prefix="/documents", tags=["documents"])
logger = logging.getLogger("zoperator.documents")


def _to_summary(doc: DocumentRecord) -> DocumentSummaryResponse:
    return DocumentSummaryResponse(
        id=doc.id,
        original_filename=doc.original_filename,
        file_type=doc.file_type,
        mime_type=doc.mime_type,
        size_bytes=doc.size_bytes,
        sha256=doc.sha256,
        page_count=doc.page_count,
        status=doc.status,
        error_message=doc.error_message,
        has_edits=doc.edited_json is not None,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


def _to_detail(doc: DocumentRecord) -> DocumentDetailResponse:
    return DocumentDetailResponse(
        id=doc.id,
        original_filename=doc.original_filename,
        file_type=doc.file_type,
        mime_type=doc.mime_type,
        size_bytes=doc.size_bytes,
        sha256=doc.sha256,
        page_count=doc.page_count,
        status=doc.status,
        error_message=doc.error_message,
        has_edits=doc.edited_json is not None,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
        extracted=(
            DocumentContentPayload.model_validate(doc.extracted_json)
            if doc.extracted_json
            else None
        ),
        edited=(
            DocumentContentPayload.model_validate(doc.edited_json)
            if doc.edited_json
            else None
        ),
    )


@router.get("/ocr-status", response_model=DocumentOCRStatusResponse)
def get_ocr_status(
    processor: DocumentProcessor = Depends(get_document_processor),
) -> DocumentOCRStatusResponse:
    """Return active OCR provider status (Sarvam primary / Tesseract fallback) without exposing keys."""
    st = processor.get_ocr_status()
    return DocumentOCRStatusResponse(**st)


@router.post("/upload", response_model=DocumentDetailResponse, status_code=status.HTTP_201_CREATED)
async def upload_document(
    file: UploadFile = File(...),
    ocr_lang: str | None = Query(default=None),
    content_type: str | None = Query(default=None),
    db: Session = Depends(get_db),
    processor: DocumentProcessor = Depends(get_document_processor),
) -> DocumentDetailResponse:
    """Upload a document, preserve the original immutably, and extract structured content."""
    content = await file.read()
    meta = processor.save_original(file.filename, content)

    try:
        extracted = await processor.extract_document_async(
            meta["storage_path"],
            meta["file_type"],
            mime_type=file.content_type,
            ocr_lang=ocr_lang,
            content_type=content_type,
        )
    except Exception:
        processor.delete_stored_file(meta["storage_path"])
        raise

    doc = DocumentRecord(
        id=meta["id"],
        original_filename=meta["original_filename"],
        file_type=meta["file_type"],
        mime_type=file.content_type,
        size_bytes=meta["size_bytes"],
        sha256=meta["sha256"],
        storage_path=meta["storage_path"],
        page_count=len(extracted.get("pages") or []) or 1,
        status="extracted",
        extracted_json=extracted,
        edited_json=None,
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return _to_detail(doc)


@router.get("", response_model=List[DocumentSummaryResponse])
def list_documents(db: Session = Depends(get_db)) -> List[DocumentSummaryResponse]:
    """List uploaded documents ordered from newest to oldest without loading large JSON blobs."""
    started = time.perf_counter()
    stmt = (
        select(
            DocumentRecord.id,
            DocumentRecord.original_filename,
            DocumentRecord.file_type,
            DocumentRecord.mime_type,
            DocumentRecord.size_bytes,
            DocumentRecord.sha256,
            DocumentRecord.page_count,
            DocumentRecord.status,
            DocumentRecord.error_message,
            DocumentRecord.edited_json.is_not(None).label("has_edits"),
            DocumentRecord.created_at,
            DocumentRecord.updated_at,
        )
        .order_by(DocumentRecord.created_at.desc())
    )
    rows = db.execute(stmt).all()
    summaries = [
        DocumentSummaryResponse(
            id=row.id,
            original_filename=row.original_filename,
            file_type=row.file_type,
            mime_type=row.mime_type,
            size_bytes=row.size_bytes,
            sha256=row.sha256,
            page_count=row.page_count,
            status=row.status,
            error_message=row.error_message,
            has_edits=bool(row.has_edits),
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        for row in rows
    ]
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    logger.info("list_documents returned %d summary row(s) in %dms", len(summaries), elapsed_ms)
    return summaries


def _resolve_doc_payload(doc: DocumentRecord, use_edited: bool) -> dict:
    if use_edited and doc.edited_json:
        return dict(doc.edited_json)
    return dict(doc.extracted_json or {"pages": [], "tables": []})


@router.post("/compare", response_model=DocumentCompareResponse)
async def compare_documents(
    payload: DocumentCompareRequest,
    db: Session = Depends(get_db),
    ai_service: DocumentAIService = Depends(get_document_ai_service),
) -> DocumentCompareResponse:
    """Compare two uploaded documents and summarize additions, removals, and changes."""
    if payload.doc_id_a == payload.doc_id_b:
        raise AppError(
            "Please select two different documents to compare.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    doc_a = db.get(DocumentRecord, payload.doc_id_a)
    if doc_a is None:
        raise NotFoundError("Document", payload.doc_id_a)
    doc_b = db.get(DocumentRecord, payload.doc_id_b)
    if doc_b is None:
        raise NotFoundError("Document", payload.doc_id_b)

    return await ai_service.compare_documents(
        doc_id_a=doc_a.id,
        filename_a=doc_a.original_filename,
        payload_a=_resolve_doc_payload(doc_a, payload.use_edited),
        doc_id_b=doc_b.id,
        filename_b=doc_b.original_filename,
        payload_b=_resolve_doc_payload(doc_b, payload.use_edited),
    )


@router.post("/{doc_id}/analyze", response_model=DocumentAnalyzeResponse)
async def analyze_document(
    doc_id: str,
    payload: DocumentAnalyzeRequest,
    db: Session = Depends(get_db),
    ai_service: DocumentAIService = Depends(get_document_ai_service),
) -> DocumentAnalyzeResponse:
    """Summarize, extract key points, or explain a document using Gemini -> Groq."""
    doc = db.get(DocumentRecord, doc_id)
    if doc is None:
        raise NotFoundError("Document", doc_id)

    return await ai_service.analyze_document(
        doc_id=doc.id,
        filename=doc.original_filename,
        payload=_resolve_doc_payload(doc, payload.use_edited),
        mode=payload.mode,
        page_numbers=payload.page_numbers,
    )


@router.post("/{doc_id}/chat", response_model=DocumentChatResponse)
async def chat_with_document(
    doc_id: str,
    payload: DocumentChatRequest,
    db: Session = Depends(get_db),
    ai_service: DocumentAIService = Depends(get_document_ai_service),
) -> DocumentChatResponse:
    """Answer grounded questions about an uploaded document with page citations."""
    doc = db.get(DocumentRecord, doc_id)
    if doc is None:
        raise NotFoundError("Document", doc_id)

    return await ai_service.chat_with_document(
        doc_id=doc.id,
        filename=doc.original_filename,
        payload=_resolve_doc_payload(doc, payload.use_edited),
        question=payload.question,
        page_numbers=payload.page_numbers,
        history=payload.history,
    )


@router.get("/{doc_id}", response_model=DocumentDetailResponse)
def get_document(doc_id: str, db: Session = Depends(get_db)) -> DocumentDetailResponse:
    """Retrieve extracted and edited structured content for a document."""
    doc = db.get(DocumentRecord, doc_id)
    if doc is None:
        raise NotFoundError("Document", doc_id)
    return _to_detail(doc)


@router.put("/{doc_id}/edit", response_model=DocumentDetailResponse)
def edit_document(
    doc_id: str,
    payload: DocumentEditRequest,
    db: Session = Depends(get_db),
) -> DocumentDetailResponse:
    """Save edited pages/tables separately without modifying extracted_json or the original file."""
    doc = db.get(DocumentRecord, doc_id)
    if doc is None:
        raise NotFoundError("Document", doc_id)

    base = dict(doc.edited_json or doc.extracted_json or {})
    if payload.pages is not None:
        base["pages"] = [p.model_dump(mode="python") for p in payload.pages]
        # Recompute flattened tables/headings from edited pages unless tables explicitly provided
        if payload.tables is None:
            flat_tables = []
            flat_headings = []
            for p in base["pages"]:
                flat_tables.extend(p.get("tables") or [])
                for h in p.get("headings") or []:
                    if h not in flat_headings:
                        flat_headings.append(h)
            base["tables"] = flat_tables
            base["headings"] = flat_headings
    if payload.tables is not None:
        base["tables"] = [t.model_dump(mode="python") for t in payload.tables]

    doc.edited_json = base
    db.commit()
    db.refresh(doc)
    return _to_detail(doc)


@router.get("/{doc_id}/export")
def export_document(
    doc_id: str,
    format: str = Query(default="txt", pattern="^(txt|csv|xlsx|json)$"),
    db: Session = Depends(get_db),
    processor: DocumentProcessor = Depends(get_document_processor),
) -> Response:
    """Export edited (or extracted) content as a downloadable file without altering the original."""
    doc = db.get(DocumentRecord, doc_id)
    if doc is None:
        raise NotFoundError("Document", doc_id)

    payload = doc.edited_json or doc.extracted_json or {"pages": [], "tables": []}
    data, media_type, out_name = processor.build_export_bytes(
        payload=payload,
        fmt=format,
        base_name=doc.original_filename,
    )
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{out_name}"'},
    )


@router.delete("/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(
    doc_id: str,
    db: Session = Depends(get_db),
    processor: DocumentProcessor = Depends(get_document_processor),
) -> None:
    """Delete a document record and clean up its stored original file."""
    doc = db.get(DocumentRecord, doc_id)
    if doc is None:
        raise NotFoundError("Document", doc_id)

    processor.delete_stored_file(doc.storage_path)
    db.delete(doc)
    db.commit()
