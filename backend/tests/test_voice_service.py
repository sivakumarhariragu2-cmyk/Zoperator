from __future__ import annotations

import asyncio
import io
import json
import math
import struct
from types import SimpleNamespace
import wave

from fastapi.testclient import TestClient
import httpx
import pytest

from app.core.config import Settings
from app.main import app
from app.services.voice_service import (
    FasterWhisperProvider,
    GeminiSpeechProvider,
    GroqWhisperProvider,
    SarvamSaarasProvider,
    VoiceService,
    VoiceTranscriptionError,
    normalize_audio_mime_type,
)


def _make_tone_wav(duration_sec: float = 0.5, freq_hz: float = 440.0, amplitude: int = 8000) -> bytes:
    """Generate a valid non-silent 16kHz mono PCM WAV buffer for audio pipeline testing."""
    sample_rate = 16000
    num_samples = int(sample_rate * duration_sec)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(num_samples):
            sample = int(amplitude * math.sin(2.0 * math.pi * freq_hz * (i / sample_rate)))
            frames.extend(struct.pack("<h", sample))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


def _make_silent_wav(duration_sec: float = 0.5) -> bytes:
    return _make_tone_wav(duration_sec=duration_sec, amplitude=0)


def test_voice_status_lists_supported_languages_and_providers() -> None:
    client = TestClient(app)
    resp = client.get("/api/voice/status")
    assert resp.status_code == 200
    body = resp.json()
    lang_codes = [lang["code"] for lang in body["supportedLanguages"]]
    for expected in ("ta-en", "ta-IN", "en-IN", "hi-IN", "te-IN", "ml-IN", "kn-IN"):
        assert expected in lang_codes
    provider_names = [p["provider"] for p in body["providers"]]
    assert provider_names == ["sarvam", "gemini", "groq", "faster_whisper"]


def test_sarvam_transcribes_tamil_english_and_tanglish_wav() -> None:
    captured_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        raw = request.content.decode("utf-8", errors="ignore")
        captured_requests.append({"url": str(request.url), "raw": raw})
        if 'name="language_code"\r\n\r\nta-IN' in raw and 'name="mode"\r\n\r\ncodemix' in raw:
            return httpx.Response(
                200,
                json={
                    "transcript": "Amazon la Samsung S24 price check pannunga",
                    "language_code": "ta-IN",
                    "language_probability": 0.94,
                },
            )
        if 'name="language_code"\r\n\r\nen-IN' in raw:
            return httpx.Response(
                200,
                json={
                    "transcript": "Open Wikipedia and summarize Artificial Intelligence",
                    "language_code": "en-IN",
                    "language_probability": 0.98,
                },
            )
        return httpx.Response(
            200,
            json={
                "transcript": "அமேசானில் சாம்சங் போன் விலை பாருங்கள்",
                "language_code": "ta-IN",
                "language_probability": 0.96,
            },
        )

    settings = Settings(sarvam_api_key="test-sarvam-key")
    transport = httpx.MockTransport(handler)

    async def _run() -> None:
        async with httpx.AsyncClient(transport=transport) as http_client:
            sarvam = SarvamSaarasProvider(settings=settings, http_client=http_client)
            service = VoiceService(settings=settings, providers={"sarvam": sarvam})
            wav = _make_tone_wav()

            tanglish = await service.transcribe_audio(
                audio_bytes=wav,
                filename="tanglish.wav",
                content_type="audio/wav",
                language_code="ta-en",
            )
            assert tanglish.provider == "sarvam"
            assert "Samsung S24" in tanglish.transcript

            english = await service.transcribe_audio(
                audio_bytes=wav,
                filename="english.wav",
                content_type="audio/wav",
                language_code="en-IN",
            )
            assert english.transcript.startswith("Open Wikipedia")

            tamil = await service.transcribe_audio(
                audio_bytes=wav,
                filename="tamil.wav",
                content_type="audio/wav",
                language_code="ta-IN",
            )
            assert "அமேசானில்" in tamil.transcript

    asyncio.run(_run())
    assert len(captured_requests) == 3


def test_voice_service_falls_back_from_sarvam_503_to_groq_whisper() -> None:
    def sarvam_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "upstream unavailable"})

    def groq_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"text": "Flipkart la laptop price check pannu", "language": "ta"},
        )

    settings = Settings(
        sarvam_api_key="test-sarvam",
        groq_api_key="test-groq",
        voice_provider="auto",
    )

    async def _run() -> None:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(sarvam_handler)) as sc,
            httpx.AsyncClient(transport=httpx.MockTransport(groq_handler)) as gc,
        ):
            service = VoiceService(
                settings=settings,
                providers={
                    "sarvam": SarvamSaarasProvider(settings=settings, http_client=sc),
                    "groq": GroqWhisperProvider(settings=settings, http_client=gc),
                    "faster_whisper": FasterWhisperProvider(settings=settings),
                },
            )
            res = await service.transcribe_audio(
                audio_bytes=_make_tone_wav(),
                filename="cmd.wav",
                content_type="audio/wav",
                language_code="ta-en",
            )
            assert res.provider == "groq"
            assert "Flipkart" in res.transcript
            assert len(res.warnings) == 1

    asyncio.run(_run())


def test_voice_service_rejects_silence_and_empty_audio() -> None:
    settings = Settings(sarvam_api_key="test-sarvam")
    service = VoiceService(settings=settings)

    with pytest.raises(VoiceTranscriptionError) as exc_empty:
        asyncio.run(
            service.transcribe_audio(
                audio_bytes=b"123",
                filename="tiny.wav",
                content_type="audio/wav",
                language_code="ta-en",
            )
        )
    assert exc_empty.value.status_code == 422

    with pytest.raises(VoiceTranscriptionError) as exc_silent:
        asyncio.run(
            service.transcribe_audio(
                audio_bytes=_make_silent_wav(),
                filename="silent.wav",
                content_type="audio/wav",
                language_code="ta-en",
            )
        )
    assert exc_silent.value.status_code == 422
    assert "silent" in exc_silent.value.message.lower()


def test_voice_transcribe_endpoint_never_creates_a_task(monkeypatch) -> None:
    settings = Settings(sarvam_api_key="", groq_api_key="")
    service = VoiceService(
        settings=settings,
        providers={
            "sarvam": SarvamSaarasProvider(settings=settings),
            "groq": GroqWhisperProvider(settings=settings),
            "faster_whisper": FasterWhisperProvider(settings=settings),
        },
    )
    monkeypatch.setattr("app.api.routes.voice.VoiceService", lambda: service)

    client = TestClient(app)
    resp = client.post(
        "/api/voice/transcribe",
        files={"audio": ("test.wav", _make_tone_wav(), "audio/wav")},
        data={"language": "ta-en"},
    )
    assert resp.status_code == 503
    assert "No speech recognition provider is configured" in resp.json()["detail"]


def test_normalize_audio_mime_type_strips_codecs_and_falls_back() -> None:
    assert normalize_audio_mime_type("audio/webm;codecs=opus", "rec.webm") == "audio/webm"
    assert normalize_audio_mime_type("audio/ogg; codecs=opus", "rec.ogg") == "audio/ogg"
    assert normalize_audio_mime_type("video/webm", "rec.webm") == "audio/webm"
    assert normalize_audio_mime_type("", "clip.m4a") == "audio/m4a"


def test_groq_strips_codec_mime_and_surfaces_redacted_http_400_detail() -> None:
    captured_content_types: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_content_types.append(request.content.decode("utf-8", errors="ignore"))
        return httpx.Response(
            400,
            json={
                "error": {
                    "message": "Invalid audio stream with key gsk_secret1234567890",
                    "type": "invalid_request_error",
                }
            },
        )

    settings = Settings(groq_api_key="gsk_real_key_do_not_leak")
    transport = httpx.MockTransport(handler)

    async def _run() -> None:
        async with httpx.AsyncClient(transport=transport) as http_client:
            groq = GroqWhisperProvider(settings=settings, http_client=http_client)
            with pytest.raises(VoiceTranscriptionError) as exc_info:
                await groq.transcribe(
                    audio_bytes=b"webm-bytes" * 20,
                    filename="zvoice_recording.webm",
                    content_type="audio/webm;codecs=opus",
                    language_code="ta-en",
                )
            assert "HTTP 400" in exc_info.value.message
            assert "Invalid audio stream" in exc_info.value.message
            assert "gsk_secret1234567890" not in exc_info.value.message
            assert "gsk_real_key_do_not_leak" not in exc_info.value.message

    asyncio.run(_run())
    assert "Content-Type: audio/webm\r\n" in captured_content_types[0]
    assert "codecs=opus" not in captured_content_types[0]


def test_gemini_speech_provider_transcribes_verbatim_preserving_tanglish() -> None:
    captured_calls: list[dict] = []

    class _StubModels:
        async def generate_content(self, **kwargs):
            captured_calls.append(kwargs)
            return SimpleNamespace(text="Amazon la Samsung S24 price check pannunga")

    stub_client = SimpleNamespace(aio=SimpleNamespace(models=_StubModels()))
    settings = Settings(gemini_api_key="AIzaTestKey12345678", gemini_stt_model="gemini-2.5-flash")
    gemini = GeminiSpeechProvider(settings=settings, client=stub_client)
    service = VoiceService(settings=settings, providers={"gemini": gemini})

    res = asyncio.run(
        service.transcribe_audio(
            audio_bytes=b"fake-webm-audio" * 20,
            filename="zvoice_recording.webm",
            content_type="audio/webm;codecs=opus",
            language_code="ta-en",
        )
    )

    assert res.provider == "gemini"
    assert res.model == "gemini-2.5-flash"
    assert res.transcript == "Amazon la Samsung S24 price check pannunga"
    assert len(captured_calls) == 1
    assert captured_calls[0]["model"] == "gemini-2.5-flash"
    audio_part, prompt = captured_calls[0]["contents"]
    assert audio_part.inline_data.mime_type == "audio/webm"
    assert "verbatim" in prompt.lower()
    assert "without translating" in prompt.lower()


def test_voice_service_rejects_truncated_webm_before_calling_groq() -> None:
    called = False

    def groq_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={"text": "should not run"})

    settings = Settings(groq_api_key="test-groq", voice_provider="groq")

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(groq_handler)) as gc:
            groq = GroqWhisperProvider(settings=settings, http_client=gc)
            service = VoiceService(settings=settings, providers={"groq": groq})
            truncated_webm = b"\x1a\x45\xdf\xa3" + b"\x00" * 180
            with pytest.raises(VoiceTranscriptionError) as exc_info:
                await service.transcribe_audio(
                    audio_bytes=truncated_webm,
                    filename="zvoice_recording.webm",
                    content_type="audio/webm;codecs=opus",
                    language_code="ta-en",
                )
            assert exc_info.value.status_code == 422
            assert "incomplete" in exc_info.value.message.lower()

    asyncio.run(_run())
    assert called is False


def test_voice_service_aligns_wav_container_extension_and_falls_back_to_sarvam() -> None:
    seen_groq_raw: list[str] = []

    def groq_handler(request: httpx.Request) -> httpx.Response:
        seen_groq_raw.append(request.content.decode("utf-8", errors="ignore"))
        return httpx.Response(
            400,
            json={"error": {"message": "could not process file - is it a valid media file?"}},
        )

    def sarvam_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"transcript": "Open Amazon and search shoes", "language_code": "en-IN"},
        )

    settings = Settings(
        groq_api_key="test-groq",
        sarvam_api_key="test-sarvam",
        voice_provider="groq",
    )

    async def _run() -> None:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(groq_handler)) as gc,
            httpx.AsyncClient(transport=httpx.MockTransport(sarvam_handler)) as sc,
        ):
            service = VoiceService(
                settings=settings,
                providers={
                    "groq": GroqWhisperProvider(settings=settings, http_client=gc),
                    "sarvam": SarvamSaarasProvider(settings=settings, http_client=sc),
                },
            )
            res = await service.transcribe_audio(
                audio_bytes=_make_tone_wav(),
                filename="zvoice_recording.webm",
                content_type="audio/webm;codecs=opus",
                language_code="en-IN",
            )
            assert res.provider == "sarvam"
            assert "Open Amazon" in res.transcript
            assert len(res.warnings) == 1

    asyncio.run(_run())
    assert 'filename="zvoice_recording.wav"' in seen_groq_raw[0]
    assert "Content-Type: audio/wav\r\n" in seen_groq_raw[0]


def test_voice_service_preserves_primary_sarvam_error_when_all_fallbacks_fail() -> None:
    def sarvam_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "Sarvam rejected audio codec"}})

    def groq_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "could not process file"}})

    settings = Settings(
        sarvam_api_key="test-sarvam",
        groq_api_key="test-groq",
        voice_provider="auto",
    )
    assert settings.gemini_stt_model == "gemini-3.5-flash-lite"

    async def _run() -> None:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(sarvam_handler)) as sc,
            httpx.AsyncClient(transport=httpx.MockTransport(groq_handler)) as gc,
        ):
            service = VoiceService(
                settings=settings,
                providers={
                    "sarvam": SarvamSaarasProvider(settings=settings, http_client=sc),
                    "groq": GroqWhisperProvider(settings=settings, http_client=gc),
                },
            )
            with pytest.raises(VoiceTranscriptionError) as exc_info:
                await service.transcribe_audio(
                    audio_bytes=_make_tone_wav(),
                    filename="cmd.wav",
                    content_type="audio/wav",
                    language_code="ta-en",
                )
            msg = exc_info.value.message
            assert "Sarvam AI Saaras" in msg
            assert "Sarvam rejected audio codec" in msg
            assert "Groq Whisper" in msg

    asyncio.run(_run())
