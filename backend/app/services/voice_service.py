from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
import importlib.util
import io
import logging
import os
import re
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple
import wave

from fastapi import status
from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
import httpx

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.schemas.voice import (
    VoiceLanguageOption,
    VoiceProviderStatus,
    VoiceStatusResponse,
    VoiceTranscribeResponse,
)

logger = logging.getLogger("zoperator.voice")

SUPPORTED_VOICE_LANGUAGES: List[VoiceLanguageOption] = [
    VoiceLanguageOption(
        code="ta-en",
        label="Tanglish (Tamil + English)",
        nativeLabel="தமிழ் + English",
        supportsCodeMix=True,
    ),
    VoiceLanguageOption(
        code="ta-IN",
        label="Tamil",
        nativeLabel="தமிழ்",
        supportsCodeMix=True,
    ),
    VoiceLanguageOption(
        code="en-IN",
        label="English",
        nativeLabel="English",
        supportsCodeMix=False,
    ),
    VoiceLanguageOption(
        code="hi-IN",
        label="Hindi",
        nativeLabel="हिन्दी",
        supportsCodeMix=True,
    ),
    VoiceLanguageOption(
        code="te-IN",
        label="Telugu",
        nativeLabel="తెలుగు",
        supportsCodeMix=True,
    ),
    VoiceLanguageOption(
        code="ml-IN",
        label="Malayalam",
        nativeLabel="മലയാളം",
        supportsCodeMix=True,
    ),
    VoiceLanguageOption(
        code="kn-IN",
        label="Kannada",
        nativeLabel="ಕನ್ನಡ",
        supportsCodeMix=True,
    ),
    VoiceLanguageOption(
        code="auto",
        label="Auto-Detect",
        nativeLabel="Auto",
        supportsCodeMix=True,
    ),
]

_SARVAM_LANG_MAP: Dict[str, str] = {
    "ta-en": "ta-IN",
    "ta-in": "ta-IN",
    "ta": "ta-IN",
    "tamil": "ta-IN",
    "tanglish": "ta-IN",
    "en-in": "en-IN",
    "en-us": "en-IN",
    "en": "en-IN",
    "english": "en-IN",
    "hi-in": "hi-IN",
    "hi": "hi-IN",
    "te-in": "te-IN",
    "te": "te-IN",
    "ml-in": "ml-IN",
    "ml": "ml-IN",
    "kn-in": "kn-IN",
    "kn": "kn-IN",
    "auto": "unknown",
}

_WHISPER_LANG_MAP: Dict[str, Optional[str]] = {
    "ta-en": None,  # Let Whisper auto-detect Tamil/English code-mixing
    "ta-in": "ta",
    "ta": "ta",
    "en-in": "en",
    "en-us": "en",
    "en": "en",
    "hi-in": "hi",
    "hi": "hi",
    "te-in": "te",
    "te": "te",
    "ml-in": "ml",
    "ml": "ml",
    "kn-in": "kn",
    "kn": "kn",
    "auto": None,
}


_EXT_MIME_FALLBACK: Dict[str, str] = {
    ".webm": "audio/webm",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".mp3": "audio/mp3",
    ".m4a": "audio/m4a",
    ".mp4": "audio/mp4",
    ".flac": "audio/flac",
}


def normalize_audio_mime_type(content_type: Optional[str], filename: str = "") -> str:
    """Strip codec parameters (e.g. ';codecs=opus') and normalize audio MIME type."""
    base = (content_type or "").split(";", 1)[0].strip().lower()
    if base.startswith("audio/"):
        return base
    if base == "video/webm":
        return "audio/webm"
    ext = os.path.splitext(filename or "")[1].strip().lower()
    if ext in _EXT_MIME_FALLBACK:
        return _EXT_MIME_FALLBACK[ext]
    return "audio/webm"


def _extract_provider_error_message(resp: httpx.Response) -> str:
    """Safely extract provider error detail without exposing secrets or full headers."""
    detail = ""
    try:
        body = resp.json()
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict) and err.get("message"):
                detail = str(err["message"])
            elif isinstance(err, str):
                detail = err
            elif body.get("message"):
                detail = str(body["message"])
            elif body.get("detail"):
                detail = str(body["detail"])
    except Exception:
        detail = (resp.text or "").strip()

    detail = re.sub(r"Bearer\s+[A-Za-z0-9._-]+", "Bearer [REDACTED]", detail)
    detail = re.sub(r"(gsk_|sk-|AIza)[A-Za-z0-9_-]{8,}", "[REDACTED]", detail)
    detail = " ".join(detail.split())
    if len(detail) > 220:
        detail = detail[:217] + "..."
    return detail


class VoiceTranscriptionError(AppError):
    """Raised when speech-to-text transcription fails or cannot run."""

    def __init__(
        self,
        message: str,
        status_code: int = status.HTTP_502_BAD_GATEWAY,
        provider: Optional[str] = None,
        retryable: bool = False,
    ) -> None:
        self.provider = provider
        self.retryable = retryable
        super().__init__(message=message, status_code=status_code)


class BaseSpeechProvider(ABC):
    provider_name: str
    display_name: str
    description: str

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @abstractmethod
    def status_info(self) -> VoiceProviderStatus:
        ...

    @abstractmethod
    async def transcribe(
        self,
        *,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        language_code: str,
    ) -> VoiceTranscribeResponse:
        ...


class SarvamSaarasProvider(BaseSpeechProvider):
    """Primary STT provider for Tamil, Indic languages, and Tanglish code-mixing."""

    provider_name = "sarvam"
    display_name = "Sarvam AI Saaras"
    description = "Optimized for Tamil, Indian languages, and Tanglish (Tamil + English) code-mixed speech."

    def __init__(
        self,
        settings: Settings,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        super().__init__(settings)
        self._external_client = http_client

    def is_configured(self) -> bool:
        return bool((self._settings.sarvam_api_key or "").strip())

    def status_info(self) -> VoiceProviderStatus:
        configured = self.is_configured()
        return VoiceProviderStatus(
            provider=self.provider_name,
            displayName=self.display_name,
            configured=configured,
            available=configured,
            model=self._settings.sarvam_stt_model,
            description=self.description,
            reason=None if configured else "SARVAM_API_KEY is not configured.",
        )

    async def _post_audio(
        self,
        url: str,
        *,
        headers: Dict[str, str],
        files: Dict[str, Tuple[str, bytes, str]],
        data: Dict[str, str],
    ) -> httpx.Response:
        timeout = float(self._settings.voice_timeout_seconds)
        if self._external_client is not None:
            return await self._external_client.post(
                url,
                headers=headers,
                files=files,
                data=data,
                timeout=timeout,
            )
        async with httpx.AsyncClient(timeout=timeout) as client:
            return await client.post(url, headers=headers, files=files, data=data)

    async def transcribe(
        self,
        *,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        language_code: str,
    ) -> VoiceTranscribeResponse:
        if not self.is_configured():
            raise VoiceTranscriptionError(
                "Sarvam AI Saaras is not configured (missing SARVAM_API_KEY).",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                provider=self.provider_name,
                retryable=True,
            )

        started = time.perf_counter()
        low = (language_code or "ta-en").strip().lower()
        sarvam_lang = _SARVAM_LANG_MAP.get(low, "unknown")
        mode = "codemix" if low in ("ta-en", "tanglish", "auto") else "transcribe"

        url = self._settings.sarvam_stt_base_url.strip().rstrip("/")
        headers = {"api-subscription-key": self._settings.sarvam_api_key.strip()}
        data: Dict[str, str] = {
            "model": self._settings.sarvam_stt_model,
            "mode": mode,
            "language_code": sarvam_lang,
        }

        clean_mime = normalize_audio_mime_type(content_type, filename)
        last_exc: Optional[Exception] = None
        resp: Optional[httpx.Response] = None
        for attempt in range(2):
            try:
                resp = await self._post_audio(
                    url,
                    headers=headers,
                    files={"file": (filename, audio_bytes, clean_mime)},
                    data=data,
                )
            except (httpx.TimeoutException, asyncio.TimeoutError) as exc:
                last_exc = exc
                if attempt == 0:
                    await asyncio.sleep(0.4)
                    continue
                raise VoiceTranscriptionError(
                    "Sarvam AI speech recognition timed out. Please try again.",
                    status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                    provider=self.provider_name,
                    retryable=True,
                ) from exc
            except httpx.RequestError as exc:
                last_exc = exc
                if attempt == 0:
                    await asyncio.sleep(0.4)
                    continue
                raise VoiceTranscriptionError(
                    "Network error while contacting Sarvam AI speech service.",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    provider=self.provider_name,
                    retryable=True,
                ) from exc

            if resp.status_code in (429, 502, 503, 504) and attempt == 0:
                await asyncio.sleep(0.5)
                continue
            break

        if resp is None:
            raise VoiceTranscriptionError(
                f"Sarvam AI request failed: {last_exc or 'unknown error'}",
                status_code=status.HTTP_502_BAD_GATEWAY,
                provider=self.provider_name,
                retryable=True,
            )

        if resp.status_code in (401, 403):
            raise VoiceTranscriptionError(
                "Sarvam AI authentication failed. Check SARVAM_API_KEY.",
                status_code=status.HTTP_502_BAD_GATEWAY,
                provider=self.provider_name,
                retryable=False,
            )
        if resp.status_code == 429:
            raise VoiceTranscriptionError(
                "Sarvam AI rate limit reached. Please wait a moment or try fallback.",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                provider=self.provider_name,
                retryable=True,
            )
        if resp.status_code >= 400:
            provider_detail = _extract_provider_error_message(resp)
            suffix = f" — {provider_detail}" if provider_detail else "."
            raise VoiceTranscriptionError(
                f"Sarvam AI speech recognition failed with HTTP {resp.status_code}{suffix}",
                status_code=status.HTTP_502_BAD_GATEWAY,
                provider=self.provider_name,
                retryable=resp.status_code >= 500,
            )

        payload = resp.json() if resp.content else {}
        transcript = str(payload.get("transcript") or payload.get("text") or "").strip()
        if not transcript:
            raise VoiceTranscriptionError(
                "No speech detected in the recording. Please speak clearly and try again.",
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                provider=self.provider_name,
                retryable=False,
            )

        elapsed_ms = max(1, int((time.perf_counter() - started) * 1000))
        return VoiceTranscribeResponse(
            transcript=transcript,
            languageCode=language_code,
            detectedLanguage=payload.get("language_code") or sarvam_lang,
            provider=self.provider_name,
            model=self._settings.sarvam_stt_model,
            durationMs=elapsed_ms,
            confidence=payload.get("language_probability"),
            warnings=[],
        )


class GroqWhisperProvider(BaseSpeechProvider):
    """Optional cloud fallback via Groq Whisper LPU API."""

    provider_name = "groq"
    display_name = "Groq Whisper"
    description = "High-speed multilingual cloud fallback (Whisper Large v3 Turbo)."

    def __init__(
        self,
        settings: Settings,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        super().__init__(settings)
        self._external_client = http_client

    def is_configured(self) -> bool:
        return bool((self._settings.groq_api_key or "").strip())

    def status_info(self) -> VoiceProviderStatus:
        configured = self.is_configured()
        return VoiceProviderStatus(
            provider=self.provider_name,
            displayName=self.display_name,
            configured=configured,
            available=configured,
            model=self._settings.groq_stt_model,
            description=self.description,
            reason=None if configured else "GROQ_API_KEY is not configured.",
        )

    async def _post_audio(
        self,
        url: str,
        *,
        headers: Dict[str, str],
        files: Dict[str, Tuple[str, bytes, str]],
        data: Dict[str, str],
    ) -> httpx.Response:
        timeout = float(self._settings.voice_timeout_seconds)
        if self._external_client is not None:
            return await self._external_client.post(
                url,
                headers=headers,
                files=files,
                data=data,
                timeout=timeout,
            )
        async with httpx.AsyncClient(timeout=timeout) as client:
            return await client.post(url, headers=headers, files=files, data=data)

    async def transcribe(
        self,
        *,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        language_code: str,
    ) -> VoiceTranscribeResponse:
        if not self.is_configured():
            raise VoiceTranscriptionError(
                "Groq Whisper is not configured (missing GROQ_API_KEY).",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                provider=self.provider_name,
                retryable=True,
            )

        started = time.perf_counter()
        low = (language_code or "ta-en").strip().lower()
        whisper_lang = _WHISPER_LANG_MAP.get(low)

        url = "https://api.groq.com/openai/v1/audio/transcriptions"
        headers = {"Authorization": f"Bearer {self._settings.groq_api_key.strip()}"}
        data: Dict[str, str] = {
            "model": self._settings.groq_stt_model,
            "response_format": "verbose_json",
        }
        if whisper_lang:
            data["language"] = whisper_lang
        if low in ("ta-en", "tanglish"):
            data["prompt"] = "Tamil and English mixed speech (Tanglish) browser automation command."

        clean_mime = normalize_audio_mime_type(content_type, filename)
        resp: Optional[httpx.Response] = None
        for attempt in range(2):
            try:
                resp = await self._post_audio(
                    url,
                    headers=headers,
                    files={"file": (filename, audio_bytes, clean_mime)},
                    data=data,
                )
            except (httpx.TimeoutException, asyncio.TimeoutError) as exc:
                if attempt == 0:
                    await asyncio.sleep(0.4)
                    continue
                raise VoiceTranscriptionError(
                    "Groq Whisper transcription timed out. Please try again.",
                    status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                    provider=self.provider_name,
                    retryable=True,
                ) from exc
            except httpx.RequestError as exc:
                if attempt == 0:
                    await asyncio.sleep(0.4)
                    continue
                raise VoiceTranscriptionError(
                    "Network error while contacting Groq Whisper.",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    provider=self.provider_name,
                    retryable=True,
                ) from exc

            if resp.status_code in (429, 502, 503, 504) and attempt == 0:
                await asyncio.sleep(0.5)
                continue
            break

        if resp is None:
            raise VoiceTranscriptionError(
                "Groq Whisper request failed.",
                status_code=status.HTTP_502_BAD_GATEWAY,
                provider=self.provider_name,
                retryable=True,
            )

        if resp.status_code in (401, 403):
            raise VoiceTranscriptionError(
                "Groq API authentication failed. Check GROQ_API_KEY.",
                status_code=status.HTTP_502_BAD_GATEWAY,
                provider=self.provider_name,
                retryable=False,
            )
        if resp.status_code == 429:
            raise VoiceTranscriptionError(
                "Groq Whisper rate limit reached. Please try again shortly.",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                provider=self.provider_name,
                retryable=True,
            )
        if resp.status_code >= 400:
            provider_detail = _extract_provider_error_message(resp)
            suffix = f" — {provider_detail}" if provider_detail else "."
            raise VoiceTranscriptionError(
                f"Groq Whisper failed with HTTP {resp.status_code}{suffix}",
                status_code=status.HTTP_502_BAD_GATEWAY,
                provider=self.provider_name,
                retryable=resp.status_code >= 500,
            )

        payload = resp.json() if resp.content else {}
        transcript = str(payload.get("text") or "").strip()
        if not transcript:
            raise VoiceTranscriptionError(
                "No speech detected in the recording. Please speak clearly and try again.",
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                provider=self.provider_name,
                retryable=False,
            )

        elapsed_ms = max(1, int((time.perf_counter() - started) * 1000))
        return VoiceTranscribeResponse(
            transcript=transcript,
            languageCode=language_code,
            detectedLanguage=payload.get("language") or whisper_lang or "auto",
            provider=self.provider_name,
            model=self._settings.groq_stt_model,
            durationMs=elapsed_ms,
            confidence=None,
            warnings=[],
        )


class GeminiSpeechProvider(BaseSpeechProvider):
    """Multimodal audio transcription using Google Gemini (reuses GEMINI_API_KEY)."""

    provider_name = "gemini"
    display_name = "Google Gemini STT"
    description = "Multimodal speech-to-text via Gemini 3.5 Flash Lite; preserves Tamil, English, and Tanglish verbatim."

    def __init__(
        self,
        settings: Settings,
        client: Optional[Any] = None,
    ) -> None:
        super().__init__(settings)
        self._client = client

    def is_configured(self) -> bool:
        return bool((self._settings.gemini_api_key or "").strip())

    def status_info(self) -> VoiceProviderStatus:
        configured = self.is_configured()
        return VoiceProviderStatus(
            provider=self.provider_name,
            displayName=self.display_name,
            configured=configured,
            available=configured,
            model=self._settings.gemini_stt_model,
            description=self.description,
            reason=None if configured else "GEMINI_API_KEY is not configured.",
        )

    def _get_client(self) -> Any:
        if not self.is_configured():
            raise VoiceTranscriptionError(
                "Google Gemini STT is not configured (missing GEMINI_API_KEY).",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                provider=self.provider_name,
                retryable=True,
            )
        if self._client is None:
            timeout_ms = int(max(float(self._settings.voice_timeout_seconds), 1.0) * 1000)
            self._client = genai.Client(
                api_key=self._settings.gemini_api_key.strip(),
                http_options=genai_types.HttpOptions(timeout=timeout_ms),
            )
        return self._client

    @staticmethod
    def _build_prompt(language_code: str) -> str:
        low = (language_code or "ta-en").strip().lower()
        lang_hint = {
            "ta-en": "Tamil and English mixed speech (Tanglish)",
            "tanglish": "Tamil and English mixed speech (Tanglish)",
            "ta-in": "Tamil (and any English words spoken)",
            "en-in": "English",
            "hi-in": "Hindi (and any English words spoken)",
            "te-in": "Telugu (and any English words spoken)",
            "ml-in": "Malayalam (and any English words spoken)",
            "kn-in": "Kannada (and any English words spoken)",
        }.get(low, "the spoken language")
        return (
            f"Transcribe this audio recording verbatim. Expected language: {lang_hint}. "
            "Preserve Tamil, English, and Tanglish words exactly as spoken without translating, "
            "paraphrasing, summarizing, or adding commentary. "
            "Return ONLY the transcript text. If there is no intelligible speech, return an empty string."
        )

    async def transcribe(
        self,
        *,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        language_code: str,
    ) -> VoiceTranscribeResponse:
        client = self._get_client()
        started = time.perf_counter()
        clean_mime = normalize_audio_mime_type(content_type, filename)
        prompt = self._build_prompt(language_code)
        audio_part = genai_types.Part.from_bytes(data=audio_bytes, mime_type=clean_mime)

        try:
            response = await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=self._settings.gemini_stt_model,
                    contents=[audio_part, prompt],
                    config=genai_types.GenerateContentConfig(temperature=0.0),
                ),
                timeout=float(self._settings.voice_timeout_seconds),
            )
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise VoiceTranscriptionError(
                "Gemini speech recognition timed out. Please try again.",
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                provider=self.provider_name,
                retryable=True,
            ) from exc
        except genai_errors.APIError as exc:
            code = getattr(exc, "code", None) or 502
            if code in (401, 403):
                raise VoiceTranscriptionError(
                    "Gemini API authentication failed. Check GEMINI_API_KEY.",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    provider=self.provider_name,
                    retryable=False,
                ) from exc
            if code == 429:
                raise VoiceTranscriptionError(
                    "Gemini API rate limit reached. Trying fallback if available.",
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    provider=self.provider_name,
                    retryable=True,
                ) from exc
            raise VoiceTranscriptionError(
                f"Gemini speech recognition failed (HTTP {code}).",
                status_code=status.HTTP_502_BAD_GATEWAY,
                provider=self.provider_name,
                retryable=int(code) >= 500,
            ) from exc
        except Exception as exc:
            raise VoiceTranscriptionError(
                f"Gemini speech recognition failed: {exc}",
                status_code=status.HTTP_502_BAD_GATEWAY,
                provider=self.provider_name,
                retryable=True,
            ) from exc

        transcript = str(getattr(response, "text", "") or "").strip()
        if not transcript:
            raise VoiceTranscriptionError(
                "No speech detected in the recording. Please speak clearly and try again.",
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                provider=self.provider_name,
                retryable=False,
            )

        elapsed_ms = max(1, int((time.perf_counter() - started) * 1000))
        return VoiceTranscribeResponse(
            transcript=transcript,
            languageCode=language_code,
            detectedLanguage=language_code,
            provider=self.provider_name,
            model=self._settings.gemini_stt_model,
            durationMs=elapsed_ms,
            confidence=None,
            warnings=[],
        )


class FasterWhisperProvider(BaseSpeechProvider):
    """Open-source local CPU/GPU fallback using faster-whisper when installed."""

    provider_name = "faster_whisper"
    display_name = "Faster-Whisper (Local)"
    description = "Open-source offline Whisper inference (no API key required when installed)."

    def is_available(self) -> bool:
        return importlib.util.find_spec("faster_whisper") is not None

    def status_info(self) -> VoiceProviderStatus:
        available = self.is_available()
        return VoiceProviderStatus(
            provider=self.provider_name,
            displayName=self.display_name,
            configured=available,
            available=available,
            model=self._settings.faster_whisper_model,
            description=self.description,
            reason=None if available else "faster-whisper Python package is not installed.",
        )

    def _run_local_transcribe(
        self,
        audio_bytes: bytes,
        suffix: str,
        whisper_lang: Optional[str],
        is_tanglish: bool,
    ) -> Tuple[str, Optional[str]]:
        from faster_whisper import WhisperModel  # type: ignore

        model = WhisperModel(
            self._settings.faster_whisper_model,
            device="cpu",
            compute_type="int8",
        )
        fd, tmp_path = tempfile.mkstemp(suffix=suffix)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(audio_bytes)
            initial_prompt = (
                "Tamil and English mixed speech (Tanglish) browser task."
                if is_tanglish
                else None
            )
            segments, info = model.transcribe(
                tmp_path,
                language=whisper_lang,
                initial_prompt=initial_prompt,
                vad_filter=True,
            )
            text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
            return text, getattr(info, "language", None)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    async def transcribe(
        self,
        *,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        language_code: str,
    ) -> VoiceTranscribeResponse:
        if not self.is_available():
            raise VoiceTranscriptionError(
                "Faster-Whisper is not installed on this server.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                provider=self.provider_name,
                retryable=True,
            )

        started = time.perf_counter()
        low = (language_code or "ta-en").strip().lower()
        whisper_lang = _WHISPER_LANG_MAP.get(low)
        suffix = os.path.splitext(filename)[1] or ".webm"

        try:
            transcript, detected = await asyncio.wait_for(
                asyncio.to_thread(
                    self._run_local_transcribe,
                    audio_bytes,
                    suffix,
                    whisper_lang,
                    low in ("ta-en", "tanglish"),
                ),
                timeout=float(self._settings.voice_timeout_seconds),
            )
        except asyncio.TimeoutError as exc:
            raise VoiceTranscriptionError(
                "Local Faster-Whisper transcription timed out.",
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                provider=self.provider_name,
                retryable=True,
            ) from exc
        except Exception as exc:
            raise VoiceTranscriptionError(
                f"Local Faster-Whisper transcription failed: {exc}",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                provider=self.provider_name,
                retryable=False,
            ) from exc

        if not transcript:
            raise VoiceTranscriptionError(
                "No speech detected in the recording. Please speak clearly and try again.",
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                provider=self.provider_name,
                retryable=False,
            )

        elapsed_ms = max(1, int((time.perf_counter() - started) * 1000))
        return VoiceTranscribeResponse(
            transcript=transcript,
            languageCode=language_code,
            detectedLanguage=detected or whisper_lang or "auto",
            provider=self.provider_name,
            model=self._settings.faster_whisper_model,
            durationMs=elapsed_ms,
            confidence=None,
            warnings=[],
        )


def _inspect_audio_container(
    audio_bytes: bytes, content_type: str, filename: str
) -> Tuple[str, str, Optional[str]]:
    """Inspect magic bytes to align MIME/extension and catch truncated WebM recordings."""
    clean_mime = normalize_audio_mime_type(content_type, filename)
    stem = os.path.splitext(filename or "recording.webm")[0] or "recording"
    ext = os.path.splitext(filename or "")[1].strip().lower() or ".webm"

    if len(audio_bytes) >= 12 and audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        return "audio/wav", f"{stem}.wav", None
    if audio_bytes.startswith(b"\x1a\x45\xdf\xa3"):
        # WebM/Matroska container must contain at least one Cluster (0x1F43B675) to hold audio frames
        if b"\x1f\x43\xb6\x75" not in audio_bytes:
            return (
                "audio/webm",
                f"{stem}.webm",
                "Audio recording is incomplete or truncated. Please record again.",
            )
        return "audio/webm", f"{stem}.webm", None
    if audio_bytes.startswith(b"OggS"):
        return "audio/ogg", f"{stem}.ogg", None
    if audio_bytes.startswith(b"fLaC"):
        return "audio/flac", f"{stem}.flac", None
    if audio_bytes.startswith(b"ID3") or (
        len(audio_bytes) >= 2 and audio_bytes[0] == 0xFF and (audio_bytes[1] & 0xE0) == 0xE0
    ):
        return "audio/mp3", f"{stem}.mp3", None
    if len(audio_bytes) >= 12 and audio_bytes[4:8] == b"ftyp":
        return "audio/m4a", f"{stem}.m4a", None

    return clean_mime, f"{stem}{ext}", None


def _check_wav_silence(audio_bytes: bytes) -> Optional[str]:
    """Detect zero-duration or completely silent PCM WAV recordings before calling APIs."""
    if len(audio_bytes) < 44 or audio_bytes[:4] != b"RIFF":
        return None
    try:
        with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate() or 1
            if frames == 0 or (frames / rate) < 0.15:
                return "Recording is too short. Please hold the microphone and speak clearly."
            sample_width = wf.getsampwidth()
            raw = wf.readframes(min(frames, rate * 5))
            if sample_width == 2 and raw:
                import array

                samples = array.array("h")
                samples.frombytes(raw[: len(raw) - (len(raw) % 2)])
                peak = max((abs(s) for s in samples), default=0)
                if peak < 25:
                    return "No speech detected (recording appears silent). Check your microphone."
    except Exception:
        return None
    return None


class VoiceService:
    """Orchestrates modular Z-Voice speech providers with bounded fallback."""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        providers: Optional[Dict[str, BaseSpeechProvider]] = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._providers: Dict[str, BaseSpeechProvider] = providers or {
            "sarvam": SarvamSaarasProvider(self._settings),
            "gemini": GeminiSpeechProvider(self._settings),
            "groq": GroqWhisperProvider(self._settings),
            "faster_whisper": FasterWhisperProvider(self._settings),
        }

    def _provider_order(self, requested_provider: Optional[str] = None) -> List[str]:
        if requested_provider and requested_provider.strip().lower() not in ("", "auto"):
            key = requested_provider.strip().lower()
            if key not in self._providers:
                raise VoiceTranscriptionError(
                    f"Unsupported speech provider '{requested_provider}'.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                    retryable=False,
                )
            return [key]

        configured = (self._settings.voice_provider or "auto").strip().lower()
        default_order = [
            p for p in ("sarvam", "gemini", "groq", "faster_whisper") if p in self._providers
        ]
        if configured in self._providers:
            return [configured] + [p for p in default_order if p != configured]
        return default_order

    def get_status(self) -> VoiceStatusResponse:
        statuses = [
            self._providers[name].status_info()
            for name in ["sarvam", "gemini", "groq", "faster_whisper"]
            if name in self._providers
        ]
        active = next((s.provider for s in statuses if s.available), None)
        return VoiceStatusResponse(
            ready=active is not None,
            activeProvider=active,
            providers=statuses,
            supportedLanguages=SUPPORTED_VOICE_LANGUAGES,
            maxAudioBytes=int(self._settings.voice_max_audio_bytes),
        )

    async def transcribe_audio(
        self,
        *,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        language_code: str = "ta-en",
        provider_override: Optional[str] = None,
    ) -> VoiceTranscribeResponse:
        if not audio_bytes or len(audio_bytes) < 100:
            raise VoiceTranscriptionError(
                "Audio recording is empty or too short. Please record again.",
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                retryable=False,
            )

        max_bytes = int(self._settings.voice_max_audio_bytes)
        if len(audio_bytes) > max_bytes:
            raise VoiceTranscriptionError(
                f"Audio file exceeds maximum size of {max_bytes // (1024 * 1024)} MB.",
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                retryable=False,
            )

        wav_issue = _check_wav_silence(audio_bytes)
        if wav_issue:
            raise VoiceTranscriptionError(
                wav_issue,
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                retryable=False,
            )

        order = self._provider_order(provider_override)
        available_names = [
            name for name in order if self._providers[name].status_info().available
        ]
        if not available_names:
            raise VoiceTranscriptionError(
                "No speech recognition provider is configured. Set SARVAM_API_KEY, GEMINI_API_KEY, or GROQ_API_KEY, or install faster-whisper locally.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                retryable=False,
            )

        normalized_mime, resolved_filename, container_issue = _inspect_audio_container(
            audio_bytes, content_type, filename
        )
        if container_issue:
            raise VoiceTranscriptionError(
                container_issue,
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                retryable=False,
            )

        warnings: List[str] = []
        provider_errors: List[str] = []
        last_error: Optional[VoiceTranscriptionError] = None
        for idx, name in enumerate(available_names):
            provider = self._providers[name]
            try:
                result = await provider.transcribe(
                    audio_bytes=audio_bytes,
                    filename=resolved_filename,
                    content_type=normalized_mime,
                    language_code=language_code or "ta-en",
                )
                if warnings:
                    result.warnings.extend(warnings)
                logger.info(
                    "voice.transcribe.ok provider=%s lang=%s duration_ms=%s chars=%s",
                    result.provider,
                    language_code,
                    result.durationMs,
                    len(result.transcript),
                )
                return result
            except VoiceTranscriptionError as exc:
                last_error = exc
                provider_errors.append(f"{provider.display_name}: {exc.message}")
                logger.warning(
                    "voice.transcribe.failed provider=%s status=%s retryable=%s",
                    name,
                    exc.status_code,
                    exc.retryable,
                )
                if not exc.retryable and exc.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY:
                    raise
                if idx < len(available_names) - 1:
                    warnings.append(f"{provider.display_name} failed ({exc.message}); fell back to next provider.")
                    continue
                if len(provider_errors) > 1:
                    raise VoiceTranscriptionError(
                        " | ".join(provider_errors),
                        status_code=exc.status_code,
                        provider=available_names[0],
                        retryable=exc.retryable,
                    ) from exc
                raise

        if last_error is not None:
            raise last_error
        raise VoiceTranscriptionError(
            "Speech recognition failed.",
            status_code=status.HTTP_502_BAD_GATEWAY,
        )
