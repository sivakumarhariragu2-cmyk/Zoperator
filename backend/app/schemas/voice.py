from __future__ import annotations

from typing import List, Optional
from pydantic import BaseModel, Field


class VoiceLanguageOption(BaseModel):
    code: str
    label: str
    nativeLabel: str
    supportsCodeMix: bool = False


class VoiceProviderStatus(BaseModel):
    provider: str
    displayName: str
    configured: bool
    available: bool
    model: str
    description: str
    reason: Optional[str] = None


class VoiceStatusResponse(BaseModel):
    ready: bool
    activeProvider: Optional[str] = None
    providers: List[VoiceProviderStatus] = Field(default_factory=list)
    supportedLanguages: List[VoiceLanguageOption] = Field(default_factory=list)
    maxAudioBytes: int


class VoiceTranscribeResponse(BaseModel):
    transcript: str
    languageCode: str
    detectedLanguage: Optional[str] = None
    provider: str
    model: str
    durationMs: int
    confidence: Optional[float] = None
    warnings: List[str] = Field(default_factory=list)
