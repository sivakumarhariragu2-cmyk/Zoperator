import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import secrets
from typing import Optional

from fastapi import Depends, Header, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import BACKEND_DIR, Settings, get_settings
from app.core.exceptions import AppError
from app.db.session import get_db
from app.models.user import User

_DEV_SECRET_FILE = BACKEND_DIR / ".auth_dev_secret"
_DEV_FALLBACK_SECRET: Optional[str] = None


def _get_signing_key(settings: Settings) -> bytes:
    global _DEV_FALLBACK_SECRET
    configured = (settings.auth_secret_key or "").strip()
    if configured:
        return configured.encode("utf-8")
    if _DEV_FALLBACK_SECRET:
        return _DEV_FALLBACK_SECRET.encode("utf-8")
    try:
        if _DEV_SECRET_FILE.is_file():
            existing = _DEV_SECRET_FILE.read_text(encoding="utf-8").strip()
            if existing:
                _DEV_FALLBACK_SECRET = existing
                return existing.encode("utf-8")
        generated = secrets.token_hex(32)
        _DEV_SECRET_FILE.write_text(generated, encoding="utf-8")
        _DEV_FALLBACK_SECRET = generated
        return generated.encode("utf-8")
    except OSError:
        _DEV_FALLBACK_SECRET = secrets.token_hex(32)
        return _DEV_FALLBACK_SECRET.encode("utf-8")


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000
    ).hex()
    return f"pbkdf2_sha256$120000${salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, iters_s, salt, expected = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iters = int(iters_s)
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), iters
        ).hex()
        return hmac.compare_digest(digest, expected)
    except Exception:
        return False


def create_access_token(user: User, settings: Optional[Settings] = None) -> str:
    cfg = settings or get_settings()
    now = datetime.now(timezone.utc)
    exp = now + timedelta(hours=max(1, int(cfg.auth_token_ttl_hours)))
    payload = {
        "sub": user.id,
        "email": user.email,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    payload_b64 = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).decode("ascii").rstrip("=")
    sig = hmac.new(
        _get_signing_key(cfg), payload_b64.encode("ascii"), hashlib.sha256
    ).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{payload_b64}.{sig_b64}"


def decode_access_token(token: str, settings: Optional[Settings] = None) -> dict:
    cfg = settings or get_settings()
    try:
        payload_b64, sig_b64 = token.strip().split(".", 1)
        expected_sig = hmac.new(
            _get_signing_key(cfg), payload_b64.encode("ascii"), hashlib.sha256
        ).digest()
        expected_b64 = base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")
        if not hmac.compare_digest(sig_b64, expected_b64):
            raise ValueError("Invalid token signature")
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if not isinstance(data, dict) or not data.get("sub"):
            raise ValueError("Malformed token payload")
        if int(data.get("exp", 0)) < int(datetime.now(timezone.utc).timestamp()):
            raise ValueError("Token expired")
        return data
    except Exception as exc:
        raise AppError(
            message="Invalid or expired authentication token.",
            status_code=status.HTTP_401_UNAUTHORIZED,
        ) from exc


def get_optional_current_user(
    authorization: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Optional[User]:
    if not authorization:
        return None
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AppError(
            message="Invalid Authorization header format. Expected Bearer token.",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    payload = decode_access_token(parts[1], settings=settings)
    user = db.scalar(select(User).where(User.id == str(payload["sub"])))
    if user is None:
        raise AppError(
            message="Authenticated user account not found.",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    return user


def get_current_user(
    user: Optional[User] = Depends(get_optional_current_user),
) -> User:
    if user is None:
        raise AppError(
            message="Authentication required. Please sign in to access your files.",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    return user


LOCAL_OPERATOR_USER_ID = "local-operator"
LOCAL_OPERATOR_EMAIL = "local@zoperator.local"


def ensure_local_operator_user(db: Session) -> User:
    """Return or create the deterministic local workspace user when Supabase auth is not active."""
    user = db.scalar(select(User).where(User.id == LOCAL_OPERATOR_USER_ID))
    if user is not None:
        return user
    user = User(
        id=LOCAL_OPERATOR_USER_ID,
        email=LOCAL_OPERATOR_EMAIL,
        password_hash=hash_password(secrets.token_hex(24)),
        display_name="Local Operator",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def get_generated_files_user(
    user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    """
    Resolve the owner for Generated Files endpoints:
    - Authenticated bearer user when signed in.
    - Local workspace operator user in local mode (when Supabase Storage is not configured).
    """
    if user is not None:
        return user
    has_supabase = bool(
        (settings.supabase_url or "").strip()
        and (settings.supabase_service_role_key or "").strip()
        and (settings.supabase_storage_bucket or "").strip()
    )
    if not has_supabase:
        return ensure_local_operator_user(db)
    raise AppError(
        message="Authentication required. Please sign in to access your files.",
        status_code=status.HTTP_401_UNAUTHORIZED,
    )
