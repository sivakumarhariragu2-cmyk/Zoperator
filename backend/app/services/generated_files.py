from datetime import datetime, timezone
import hashlib
import logging
from pathlib import Path
import time
from typing import List, Optional, Tuple
import uuid

from fastapi import status
import httpx
import openpyxl
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth import ensure_local_operator_user
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, NotFoundError
from app.models.generated_file import GeneratedFile
from app.models.task import Task

logger = logging.getLogger("zoperator.generated_files")

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
XLSM_MIME = "application/vnd.ms-excel.sheet.macroEnabled.12"
XLS_MIME = "application/vnd.ms-excel"
PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
CSV_MIME = "text/csv"
JSON_MIME = "application/json"
TEXT_MIME = "text/plain"

SUPPORTED_GENERATED_EXTENSIONS = frozenset(
    {".xlsx", ".xlsm", ".xls", ".pdf", ".docx", ".csv", ".json", ".txt"}
)


def _mime_for_ext(ext: str) -> str:
    low = ext.lower()
    if low == ".xlsm":
        return XLSM_MIME
    if low == ".xls":
        return XLS_MIME
    if low == ".pdf":
        return PDF_MIME
    if low == ".docx":
        return DOCX_MIME
    if low == ".csv":
        return CSV_MIME
    if low == ".json":
        return JSON_MIME
    if low == ".txt":
        return TEXT_MIME
    return XLSX_MIME


def is_supabase_storage_configured(settings: Optional[Settings] = None) -> bool:
    cfg = settings or get_settings()
    return bool(
        (cfg.supabase_url or "").strip()
        and (cfg.supabase_service_role_key or "").strip()
        and (cfg.supabase_storage_bucket or "").strip()
    )


def validate_excel_workbook_bytes(local_path: Path) -> bytes:
    """Validate workbook exists, is non-empty, and opens cleanly with openpyxl."""
    if not local_path.is_file():
        raise AppError(
            message=f"Generated Excel file '{local_path.name}' was not found on disk.",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    ext = local_path.suffix.lower()
    if ext not in (".xlsx", ".xlsm", ".xls"):
        raise AppError(
            message=f"Unsupported generated Excel format '{ext}'.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    raw = local_path.read_bytes()
    if not raw:
        raise AppError(
            message="Generated Excel workbook is empty (0 bytes).",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    if ext in (".xlsx", ".xlsm"):
        if not raw.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
            raise AppError(
                message="Generated Excel workbook is invalid (missing ZIP/OOXML signature).",
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        try:
            wb = openpyxl.load_workbook(local_path, read_only=True, data_only=False)
            if not wb.sheetnames:
                raise ValueError("Workbook has no worksheets.")
            wb.close()
        except Exception as exc:
            raise AppError(
                message=f"Generated Excel workbook validation failed: {exc}",
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            ) from exc
    return raw


def _upload_bytes_to_supabase(
    *,
    object_path: str,
    content: bytes,
    mime_type: str,
    settings: Settings,
) -> None:
    base_url = settings.supabase_url.strip().rstrip("/")
    bucket = settings.supabase_storage_bucket.strip()
    key = settings.supabase_service_role_key.strip()
    url = f"{base_url}/storage/v1/object/{bucket}/{object_path}"

    last_exc: Optional[Exception] = None
    for attempt in range(3):
        try:
            resp = httpx.post(
                url,
                content=content,
                headers={
                    "Authorization": f"Bearer {key}",
                    "apikey": key,
                    "Content-Type": mime_type,
                    "x-upsert": "true",
                },
                timeout=30.0,
            )
            if resp.status_code < 400:
                return
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise AppError(
                message=f"Supabase Storage upload failed (HTTP {resp.status_code}).",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )
        except AppError:
            raise
        except Exception as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(0.8 * (attempt + 1))
                continue
    raise AppError(
        message=f"Supabase Storage upload failed: {last_exc}",
        status_code=status.HTTP_502_BAD_GATEWAY,
    )


def _delete_object_from_supabase(
    *,
    object_path: str,
    bucket: Optional[str],
    settings: Settings,
) -> None:
    if not is_supabase_storage_configured(settings) or not object_path:
        return
    base_url = settings.supabase_url.strip().rstrip("/")
    target_bucket = (bucket or settings.supabase_storage_bucket).strip()
    key = settings.supabase_service_role_key.strip()
    url = f"{base_url}/storage/v1/object/{target_bucket}"
    try:
        httpx.request(
            "DELETE",
            url,
            json={"prefixes": [object_path]},
            headers={"Authorization": f"Bearer {key}", "apikey": key},
            timeout=15.0,
        )
    except Exception as exc:
        logger.warning("Supabase Storage cleanup failed for '%s': %s", object_path, exc)


def _download_bytes_from_supabase(
    *,
    object_path: str,
    bucket: Optional[str],
    settings: Settings,
) -> bytes:
    base_url = settings.supabase_url.strip().rstrip("/")
    target_bucket = (bucket or settings.supabase_storage_bucket).strip()
    key = settings.supabase_service_role_key.strip()
    # Generate a short-lived signed URL (120s) on the backend, then fetch bytes securely
    sign_url = f"{base_url}/storage/v1/object/sign/{target_bucket}/{object_path}"
    sign_resp = httpx.post(
        sign_url,
        json={"expiresIn": 120},
        headers={"Authorization": f"Bearer {key}", "apikey": key},
        timeout=15.0,
    )
    if sign_resp.status_code == 404:
        raise AppError(
            message="Stored Excel file is missing from Supabase Storage.",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    if sign_resp.status_code >= 400:
        raise AppError(
            message=f"Failed to generate download link (HTTP {sign_resp.status_code}).",
            status_code=status.HTTP_502_BAD_GATEWAY,
        )
    signed_rel = (sign_resp.json() or {}).get("signedURL")
    if not signed_rel:
        raise AppError(
            message="Supabase Storage did not return a valid signed download URL.",
            status_code=status.HTTP_502_BAD_GATEWAY,
        )
    download_url = (
        signed_rel
        if str(signed_rel).startswith("http")
        else f"{base_url}/storage/v1{signed_rel}"
    )
    file_resp = httpx.get(download_url, timeout=30.0)
    if file_resp.status_code == 404:
        raise AppError(
            message="Stored Excel file is missing from Supabase Storage.",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    if file_resp.status_code >= 400:
        raise AppError(
            message=f"Failed to download file from Supabase Storage (HTTP {file_resp.status_code}).",
            status_code=status.HTTP_502_BAD_GATEWAY,
        )
    return file_resp.content


def validate_generated_file_bytes(local_path: Path) -> bytes:
    """Validate that a generated file exists, is non-empty, and matches its declared format."""
    if not local_path.is_file():
        raise AppError(
            message=f"Generated file '{local_path.name}' was not found on disk.",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    ext = local_path.suffix.lower()
    if ext not in SUPPORTED_GENERATED_EXTENSIONS:
        raise AppError(
            message=f"Unsupported generated file format '{ext}'.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    if ext in (".xlsx", ".xlsm", ".xls"):
        return validate_excel_workbook_bytes(local_path)
    raw = local_path.read_bytes()
    if not raw:
        raise AppError(
            message=f"Generated file '{local_path.name}' is empty (0 bytes).",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    return raw


def persist_generated_file(
    db: Session,
    task: Task,
    local_path: Path,
    settings: Optional[Settings] = None,
) -> Optional[GeneratedFile]:
    """
    Validate a generated file (Excel, PDF, DOCX, CSV, JSON, TXT), upload to Supabase Storage
    when configured, and persist a GeneratedFile record in the database.
    In local mode (without Supabase), registers files under the task's user or local-operator
    so they appear immediately in Generated Files.
    """
    cfg = settings or get_settings()
    use_supabase = is_supabase_storage_configured(cfg)

    owner_user_id = task.user_id
    if not owner_user_id:
        if use_supabase:
            raise AppError(
                message="Authentication required to save generated files to persistent storage.",
                status_code=status.HTTP_401_UNAUTHORIZED,
            )
        owner_user_id = ensure_local_operator_user(db).id

    content = validate_generated_file_bytes(local_path)
    sha256 = hashlib.sha256(content).hexdigest()
    original_filename = local_path.name
    ext = local_path.suffix.lower()
    mime_type = _mime_for_ext(ext)

    # Idempotency guard: avoid duplicate records on retries for the same task/file/hash
    existing = db.scalar(
        select(GeneratedFile).where(
            GeneratedFile.user_id == owner_user_id,
            GeneratedFile.task_id == task.id,
            GeneratedFile.original_filename == original_filename,
            GeneratedFile.sha256 == sha256,
        )
    )
    if existing is not None:
        return existing

    now = datetime.now(timezone.utc)
    file_id = f"file-{uuid.uuid4().hex[:12]}"

    if use_supabase:
        prefix = "generated-excel" if ext in (".xlsx", ".xlsm", ".xls") else "generated-files"
        object_path = (
            f"{prefix}/{owner_user_id}/{now.year:04d}/{now.month:02d}/{file_id}{ext}"
        )
        bucket = cfg.supabase_storage_bucket.strip()
        _upload_bytes_to_supabase(
            object_path=object_path,
            content=content,
            mime_type=mime_type,
            settings=cfg,
        )
        storage_path = object_path
        storage_status = "stored_supabase"
    else:
        bucket = None
        storage_path = str(local_path.resolve())
        storage_status = "stored_local"

    record = GeneratedFile(
        id=file_id,
        user_id=owner_user_id,
        task_id=task.id,
        original_filename=original_filename,
        storage_path=storage_path,
        storage_bucket=bucket,
        file_type=ext.lstrip(".") or "xlsx",
        mime_type=mime_type,
        size_bytes=len(content),
        sha256=sha256,
        storage_status=storage_status,
        created_at=now,
    )
    try:
        db.add(record)
        db.commit()
        db.refresh(record)
        return record
    except Exception as exc:
        db.rollback()
        if use_supabase:
            _delete_object_from_supabase(object_path=storage_path, bucket=bucket, settings=cfg)
        raise AppError(
            message=f"Failed to persist generated file metadata: {exc}",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from exc


def persist_generated_excel(
    db: Session,
    task: Task,
    local_path: Path,
    settings: Optional[Settings] = None,
) -> Optional[GeneratedFile]:
    """Validate and register a generated Excel workbook in the database."""
    return persist_generated_file(db, task, local_path, settings=settings)


def list_user_generated_files(db: Session, user_id: str) -> List[GeneratedFile]:
    stmt = (
        select(GeneratedFile)
        .where(GeneratedFile.user_id == user_id)
        .order_by(GeneratedFile.created_at.desc())
    )
    return list(db.scalars(stmt).all())


def get_user_generated_file(db: Session, file_id: str, user_id: str) -> GeneratedFile:
    record = db.scalar(select(GeneratedFile).where(GeneratedFile.id == file_id))
    if record is None:
        raise NotFoundError("GeneratedFile", file_id)
    if record.user_id != user_id:
        raise AppError(
            message="You do not have permission to access this file.",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    return record


def download_user_generated_file(
    db: Session,
    file_id: str,
    user_id: str,
    settings: Optional[Settings] = None,
) -> Tuple[GeneratedFile, bytes]:
    cfg = settings or get_settings()
    record = get_user_generated_file(db, file_id, user_id)
    if record.storage_status == "stored_supabase":
        content = _download_bytes_from_supabase(
            object_path=record.storage_path,
            bucket=record.storage_bucket,
            settings=cfg,
        )
        return record, content

    local_path = Path(record.storage_path)
    if not local_path.is_file():
        raise AppError(
            message="Local Excel file is no longer available on disk.",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    return record, local_path.read_bytes()


def delete_user_generated_file(
    db: Session,
    file_id: str,
    user_id: str,
    settings: Optional[Settings] = None,
) -> None:
    cfg = settings or get_settings()
    record = get_user_generated_file(db, file_id, user_id)
    if record.storage_status == "stored_supabase":
        _delete_object_from_supabase(
            object_path=record.storage_path,
            bucket=record.storage_bucket,
            settings=cfg,
        )
    db.delete(record)
    db.commit()
