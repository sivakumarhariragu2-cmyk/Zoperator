from datetime import datetime
from typing import Optional

from app.schemas.common import CamelModel


class GeneratedFileResponse(CamelModel):
    id: str
    user_id: str
    task_id: Optional[str] = None
    original_filename: str
    file_type: str
    mime_type: str
    size_bytes: int
    sha256: str
    storage_status: str
    created_at: datetime
