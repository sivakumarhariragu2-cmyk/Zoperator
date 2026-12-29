from typing import List
from urllib.parse import quote

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.core.auth import get_generated_files_user
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.models.generated_file import GeneratedFile
from app.models.user import User
from app.schemas.generated_file import GeneratedFileResponse
from app.services.generated_files import (
    delete_user_generated_file,
    download_user_generated_file,
    get_user_generated_file,
    list_user_generated_files,
)

router = APIRouter(prefix="/generated-files", tags=["generated-files"])


def _to_response(record: GeneratedFile) -> GeneratedFileResponse:
    return GeneratedFileResponse(
        id=record.id,
        user_id=record.user_id,
        task_id=record.task_id,
        original_filename=record.original_filename,
        file_type=record.file_type,
        mime_type=record.mime_type,
        size_bytes=record.size_bytes,
        sha256=record.sha256,
        storage_status=record.storage_status,
        created_at=record.created_at,
    )


@router.get("", response_model=List[GeneratedFileResponse])
def list_generated_files(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_generated_files_user),
) -> List[GeneratedFileResponse]:
    return [_to_response(r) for r in list_user_generated_files(db, current_user.id)]


@router.get("/{file_id}", response_model=GeneratedFileResponse)
def get_generated_file(
    file_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_generated_files_user),
) -> GeneratedFileResponse:
    return _to_response(get_user_generated_file(db, file_id, current_user.id))


@router.get("/{file_id}/download")
def download_generated_file(
    file_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_generated_files_user),
    settings: Settings = Depends(get_settings),
) -> Response:
    record, content = download_user_generated_file(
        db, file_id, current_user.id, settings=settings
    )
    safe_name = record.original_filename.replace('"', "")
    encoded_name = quote(safe_name)
    return Response(
        content=content,
        media_type=record.mime_type,
        headers={
            "Content-Disposition": f"attachment; filename=\"{safe_name}\"; filename*=UTF-8''{encoded_name}",
            "Cache-Control": "private, no-store",
        },
    )


@router.delete("/{file_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_generated_file(
    file_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_generated_files_user),
    settings: Settings = Depends(get_settings),
) -> None:
    delete_user_generated_file(db, file_id, current_user.id, settings=settings)
