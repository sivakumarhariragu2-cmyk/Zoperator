from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status

from app.schemas.voice import VoiceStatusResponse, VoiceTranscribeResponse
from app.services.voice_service import VoiceService, VoiceTranscriptionError

router = APIRouter(prefix="/voice", tags=["voice"])


@router.get("/status", response_model=VoiceStatusResponse)
async def get_voice_status() -> VoiceStatusResponse:
    """Return available Z-Voice speech providers and supported languages."""
    service = VoiceService()
    return service.get_status()


@router.post("/transcribe", response_model=VoiceTranscribeResponse)
async def transcribe_voice_audio(
    audio: UploadFile = File(...),
    language: str = Form("ta-en"),
    provider: Optional[str] = Form(None),
) -> VoiceTranscribeResponse:
    """Transcribe uploaded audio into an editable command transcript. Never executes tasks."""
    audio_bytes = await audio.read()
    service = VoiceService()
    try:
        return await service.transcribe_audio(
            audio_bytes=audio_bytes,
            filename=audio.filename or "recording.webm",
            content_type=audio.content_type or "audio/webm",
            language_code=language,
            provider_override=provider,
        )
    except VoiceTranscriptionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Unexpected voice transcription error: {exc}",
        ) from exc
