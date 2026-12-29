from functools import lru_cache
from pathlib import Path
import sys
from typing import List

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


def get_user_documents_dir() -> Path:
    """Dynamically resolve the current user's Documents directory without hardcoding usernames."""
    if sys.platform == "win32":
        try:
            import ctypes

            buf = ctypes.create_unicode_buffer(260)
            # CSIDL_PERSONAL (0x0005) = current user's Documents folder
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
                return Path(buf.value).resolve()
        except Exception:
            pass
    return (Path.home() / "Documents").resolve()


class Settings(BaseSettings):
    """Application configuration loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "Z-Operator API"
    app_version: str = "0.1.0"
    environment: str = "development"
    debug: bool = False
    log_level: str = "INFO"

    host: str = "0.0.0.0"
    port: int = 8000

    database_url: str = "sqlite:///./zoperator.db"
    db_echo: bool = False

    cors_origins: List[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "https://zoperator.vercel.app",
        "https://zoperator-an7re09wt-hariharans-projects-e1441220.vercel.app",
        "https://zoperator-6h19i5ob9-hariharans-projects-e1441220.vercel.app",
    ]

    # AI Provider Configuration (loaded from environment/.env; no hardcoded secrets)
    ai_provider: str = "gemini"
    ai_fallback_providers: List[str] = ["groq", "openrouter", "cohere"]
    ai_timeout_seconds: float = 30.0
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-20b"
    openrouter_api_key: str = ""
    cohere_api_key: str = ""

    playwright_headless: bool = True
    browser_navigation_timeout_ms: int = 15000
    browser_action_timeout_ms: int = 5000
    browser_viewport_width: int = 1440
    browser_viewport_height: int = 900
    browser_use_enabled: bool = True
    browser_use_max_steps: int = 15

    # Windows Desktop Excel COM Automation
    excel_allowed_roots: List[str] = [
        str(get_user_documents_dir()),
        str(BACKEND_DIR / "workspace_excel"),
    ]
    excel_visible: bool = False
    excel_step_timeout_seconds: float = 20.0

    # Google OAuth 2.0 & Gmail API Integration (secrets via .env only)
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    google_oauth_redirect_uri: str = "http://127.0.0.1:8000/api/integrations/gmail/callback"
    gmail_token_store_path: str = str(BACKEND_DIR / ".gmail_tokens.json")
    gmail_frontend_redirect_url: str = "http://127.0.0.1:5173"

    # Document Intelligence
    document_storage_dir: str = str(BACKEND_DIR / "workspace_documents")
    document_max_upload_bytes: int = 25 * 1024 * 1024
    tesseract_cmd: str = ""
    tessdata_prefix: str = ""
    ocr_languages: str = "eng+tam"

    # Sarvam AI Document Intelligence OCR (secret via .env only)
    sarvam_api_key: str = ""
    sarvam_doc_ai_base_url: str = "https://api.sarvam.ai/doc-ai/v1"
    sarvam_poll_interval_seconds: float = 1.5
    sarvam_timeout_seconds: float = 90.0

    # Z-Voice AI Speech Recognition (modular providers; no mandatory paid API)
    voice_provider: str = "auto"
    sarvam_stt_base_url: str = "https://api.sarvam.ai/speech-to-text"
    sarvam_stt_model: str = "saaras:v4"
    gemini_stt_model: str = "gemini-3.5-flash-lite"
    groq_stt_model: str = "whisper-large-v3-turbo"
    faster_whisper_model: str = "small"
    voice_timeout_seconds: float = 30.0
    voice_max_audio_bytes: int = 15 * 1024 * 1024

    # Production Supabase Storage (optional; local dev uses workspace_documents/)
    supabase_url: str = ""
    supabase_service_role_key: str = ""
    supabase_storage_bucket: str = "zoperator-documents"

    # Authentication (HMAC-SHA256 bearer tokens; secret via AUTH_SECRET_KEY in production)
    auth_secret_key: str = ""
    auth_token_ttl_hours: int = 72

    @field_validator("database_url", mode="before")
    @classmethod
    def normalize_database_url(cls, value: object) -> str:
        raw = str(value or "").strip()
        if not raw:
            return "sqlite:///./zoperator.db"
        if raw.startswith("postgres://"):
            return "postgresql+psycopg://" + raw[len("postgres://") :]
        if raw.startswith("postgresql://"):
            return "postgresql+psycopg://" + raw[len("postgresql://") :]
        return raw

    @field_validator("cors_origins", "ai_fallback_providers", "excel_allowed_roots", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: object, info: object = None) -> List[str]:
        items: List[str]
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("["):
                import json

                items = [str(item).strip() for item in json.loads(stripped)]
            else:
                items = [origin.strip() for origin in stripped.split(",") if origin.strip()]
        elif isinstance(value, list):
            items = [str(item).strip() for item in value if str(item).strip()]
        else:
            items = ["http://localhost:5173"]

        if getattr(info, "field_name", None) == "cors_origins":
            return [o.rstrip("/") for o in items if o and o != "*"]
        return items


@lru_cache
def get_settings() -> Settings:
    return Settings()
