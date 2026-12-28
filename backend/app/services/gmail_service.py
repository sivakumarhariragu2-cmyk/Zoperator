from __future__ import annotations

import base64
from dataclasses import dataclass, field
from email.message import EmailMessage
import json
import logging
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from fastapi import status
import httpx
from pydantic import BaseModel, Field

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError

logger = logging.getLogger("zoperator.gmail")

REQUIRED_GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
GMAIL_SCOPES: List[str] = [
    REQUIRED_GMAIL_SEND_SCOPE,
    "openid",
    "email",
]
GOOGLE_AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_ENDPOINT = "https://openidconnect.googleapis.com/v1/userinfo"
GMAIL_SEND_ENDPOINT = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


class GmailIntegrationError(AppError):
    """Base error for Gmail OAuth or Gmail API failures."""

    def __init__(
        self,
        message: str,
        status_code: int = status.HTTP_502_BAD_GATEWAY,
    ) -> None:
        super().__init__(message=message, status_code=status_code)


class GmailAuthError(GmailIntegrationError):
    """Raised when Gmail is disconnected or OAuth tokens are expired/invalid."""

    def __init__(self, message: str) -> None:
        super().__init__(message=message, status_code=status.HTTP_401_UNAUTHORIZED)


class GmailDraftGenerationError(GmailIntegrationError):
    """Raised when Gemini AI fails to generate a valid email subject/body."""

    def __init__(self, message: str) -> None:
        super().__init__(message=message, status_code=status.HTTP_502_BAD_GATEWAY)


class GeneratedEmailDraft(BaseModel):
    subject: str = Field(..., min_length=1, max_length=200)
    body: str = Field(..., min_length=1, max_length=8000)
    recipient_name: Optional[str] = None


@dataclass
class GmailConnectionStatus:
    configured: bool
    connected: bool
    email: Optional[str] = None
    scopes: List[str] = field(default_factory=list)
    token_expired: bool = False
    message: Optional[str] = None


@dataclass
class GmailSendResult:
    sent: bool
    message_id: str
    thread_id: Optional[str]
    label_ids: List[str]
    to: str
    subject: str
    sender_email: Optional[str] = None


class GmailService:
    """
    Official Google OAuth 2.0 + Gmail API v1 integration.
    - Requests minimum scopes (`gmail.send`, `openid`, `email`).
    - Stores OAuth tokens on the backend only (never exposed to frontend).
    - Auto-refreshes expired access tokens when a refresh_token is available.
    """

    def __init__(
        self,
        settings: Optional[Settings] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        gemini_provider: Optional[Any] = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._token_path = Path(self._settings.gmail_token_store_path)
        self._lock = threading.Lock()
        self._pending_states: Dict[str, Dict[str, Any]] = {}
        self._external_client = http_client
        self._gemini_provider = gemini_provider

    def _is_configured(self) -> bool:
        return bool(
            (self._settings.google_oauth_client_id or "").strip()
            and (self._settings.google_oauth_client_secret or "").strip()
        )

    def _use_db_token_store(self) -> bool:
        return not (self._settings.database_url or "").strip().startswith("sqlite")

    def _load_token_data(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            if self._use_db_token_store():
                try:
                    from app.db.session import SessionLocal
                    from app.models.gmail_token import GmailTokenRecord

                    with SessionLocal() as db:
                        row = db.get(GmailTokenRecord, "default")
                        if row and isinstance(row.token_json, dict):
                            return dict(row.token_json)
                        return None
                except Exception as exc:
                    logger.warning("Failed to read Gmail token from database: %s", exc)
                    return None
            if not self._token_path.is_file():
                return None
            try:
                raw = json.loads(self._token_path.read_text(encoding="utf-8"))
                return raw if isinstance(raw, dict) else None
            except Exception as exc:
                logger.warning("Failed to read Gmail token store: %s", exc)
                return None

    def _save_token_data(self, data: Dict[str, Any]) -> None:
        with self._lock:
            if self._use_db_token_store():
                try:
                    from datetime import datetime, timezone
                    from app.db.session import SessionLocal
                    from app.models.gmail_token import GmailTokenRecord

                    with SessionLocal() as db:
                        row = db.get(GmailTokenRecord, "default")
                        if row is None:
                            row = GmailTokenRecord(
                                id="default",
                                token_json=dict(data),
                                updated_at=datetime.now(timezone.utc),
                            )
                            db.add(row)
                        else:
                            row.token_json = dict(data)
                            row.updated_at = datetime.now(timezone.utc)
                        db.commit()
                    return
                except Exception as exc:
                    logger.warning("Failed to persist Gmail token to database: %s", exc)
                    raise GmailAuthError(
                        "Failed to persist Gmail OAuth token to production database."
                    ) from exc
            self._token_path.parent.mkdir(parents=True, exist_ok=True)
            self._token_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            try:
                os.chmod(self._token_path, 0o600)
            except OSError:
                pass

    def _clear_token_data(self) -> None:
        with self._lock:
            if self._use_db_token_store():
                try:
                    from app.db.session import SessionLocal
                    from app.models.gmail_token import GmailTokenRecord

                    with SessionLocal() as db:
                        row = db.get(GmailTokenRecord, "default")
                        if row is not None:
                            db.delete(row)
                            db.commit()
                except Exception as exc:
                    logger.warning("Failed to clear Gmail token from database: %s", exc)
                return
            if self._token_path.is_file():
                try:
                    self._token_path.unlink()
                except OSError as exc:
                    logger.warning("Failed to remove Gmail token store: %s", exc)

    @staticmethod
    def _has_send_scope(data: Dict[str, Any]) -> bool:
        scopes_val = data.get("scopes")
        if isinstance(scopes_val, list):
            scope_set = {str(s).strip() for s in scopes_val if str(s).strip()}
        elif isinstance(data.get("scope"), str):
            scope_set = {s.strip() for s in str(data.get("scope")).split() if s.strip()}
        else:
            scope_set = set()
        return REQUIRED_GMAIL_SEND_SCOPE in scope_set

    def get_status(self) -> GmailConnectionStatus:
        configured = self._is_configured()
        data = self._load_token_data()
        if not data or not data.get("access_token"):
            msg = (
                "Google OAuth credentials (GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET) are not configured in backend/.env."
                if not configured
                else "Gmail is not connected. Click 'Connect Gmail' to authorize via Google OAuth 2.0."
            )
            return GmailConnectionStatus(
                configured=configured,
                connected=False,
                email=None,
                scopes=[],
                token_expired=False,
                message=msg,
            )

        if not self._has_send_scope(data):
            return GmailConnectionStatus(
                configured=configured,
                connected=False,
                email=data.get("email"),
                scopes=list(data.get("scopes") or []),
                token_expired=False,
                message=(
                    "Gmail authorization is missing the required 'gmail.send' permission. "
                    "Please click 'Connect Gmail' and check 'Send email on your behalf'."
                ),
            )

        expires_at = float(data.get("expires_at") or 0)
        expired = bool(expires_at and time.time() >= (expires_at - 30))
        has_refresh = bool(data.get("refresh_token"))
        if expired and not has_refresh:
            return GmailConnectionStatus(
                configured=configured,
                connected=False,
                email=data.get("email"),
                scopes=list(data.get("scopes") or GMAIL_SCOPES),
                token_expired=True,
                message="Gmail access token expired and no refresh token is available. Please reconnect Gmail.",
            )

        return GmailConnectionStatus(
            configured=configured,
            connected=True,
            email=data.get("email"),
            scopes=list(data.get("scopes") or GMAIL_SCOPES),
            token_expired=expired,
            message=f"Connected as {data.get('email')}" if data.get("email") else "Gmail connected",
        )

    @staticmethod
    def _is_local_url(url: str) -> bool:
        low = (url or "").strip().lower()
        return "127.0.0.1" in low or "localhost" in low

    def build_auth_url(
        self,
        *,
        redirect_uri: Optional[str] = None,
        frontend_redirect_url: Optional[str] = None,
    ) -> Dict[str, str]:
        if not self._is_configured():
            raise GmailIntegrationError(
                "Google OAuth is not configured. Set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET in backend/.env.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        configured_redirect = self._settings.google_oauth_redirect_uri.strip()
        resolved_redirect = (
            redirect_uri.strip()
            if redirect_uri and self._is_local_url(configured_redirect)
            else configured_redirect
        )

        configured_frontend = self._settings.gmail_frontend_redirect_url.strip().rstrip("/")
        resolved_frontend = (
            frontend_redirect_url.strip().rstrip("/")
            if frontend_redirect_url and self._is_local_url(configured_frontend)
            else configured_frontend
        )

        state = secrets.token_urlsafe(24)
        now = time.time()
        with self._lock:
            # Prune expired OAuth states (> 10 minutes)
            self._pending_states = {
                k: v
                for k, v in self._pending_states.items()
                if now - float(v.get("issued_at", 0)) < 600
            }
            self._pending_states[state] = {
                "issued_at": now,
                "redirect_uri": resolved_redirect,
                "frontend_redirect_url": resolved_frontend,
            }

        params = {
            "client_id": self._settings.google_oauth_client_id.strip(),
            "redirect_uri": resolved_redirect,
            "response_type": "code",
            "scope": " ".join(GMAIL_SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
        }
        return {
            "auth_url": f"{GOOGLE_AUTH_ENDPOINT}?{urlencode(params)}",
            "state": state,
            "redirect_uri": resolved_redirect,
            "frontend_redirect_url": resolved_frontend,
        }

    def peek_frontend_redirect_url(self, state: Optional[str]) -> str:
        if state:
            with self._lock:
                entry = self._pending_states.get(state)
                if entry and entry.get("frontend_redirect_url"):
                    return str(entry["frontend_redirect_url"]).rstrip("/")
        return self._settings.gmail_frontend_redirect_url.strip().rstrip("/")

    def _validate_state(self, state: str) -> Dict[str, Any]:
        with self._lock:
            entry = self._pending_states.pop(state, None)
        if entry is None or (time.time() - float(entry.get("issued_at", 0))) > 600:
            raise GmailAuthError("Invalid or expired OAuth state parameter. Please try connecting Gmail again.")
        return entry

    async def _post_form(self, url: str, data: Dict[str, str]) -> httpx.Response:
        if self._external_client is not None:
            return await self._external_client.post(url, data=data, timeout=20.0)
        async with httpx.AsyncClient(timeout=20.0) as client:
            return await client.post(url, data=data)

    async def _get_json(self, url: str, headers: Dict[str, str]) -> httpx.Response:
        if self._external_client is not None:
            return await self._external_client.get(url, headers=headers, timeout=20.0)
        async with httpx.AsyncClient(timeout=20.0) as client:
            return await client.get(url, headers=headers)

    async def _post_json(
        self, url: str, headers: Dict[str, str], json_body: Dict[str, Any]
    ) -> httpx.Response:
        if self._external_client is not None:
            return await self._external_client.post(url, headers=headers, json=json_body, timeout=20.0)
        async with httpx.AsyncClient(timeout=20.0) as client:
            return await client.post(url, headers=headers, json=json_body)

    async def handle_callback(self, code: str, state: str) -> GmailConnectionStatus:
        if not self._is_configured():
            raise GmailIntegrationError(
                "Google OAuth credentials are not configured.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        state_meta = self._validate_state(state)
        redirect_uri = str(
            state_meta.get("redirect_uri") or self._settings.google_oauth_redirect_uri.strip()
        )

        token_resp = await self._post_form(
            GOOGLE_TOKEN_ENDPOINT,
            {
                "code": code,
                "client_id": self._settings.google_oauth_client_id.strip(),
                "client_secret": self._settings.google_oauth_client_secret.strip(),
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        if token_resp.status_code >= 400:
            raise GmailAuthError(
                f"Google OAuth token exchange failed ({token_resp.status_code}): {token_resp.text[:300]}"
            )

        payload = token_resp.json()
        access_token = payload.get("access_token")
        if not access_token:
            raise GmailAuthError("Google OAuth response did not include an access_token.")

        expires_in = float(payload.get("expires_in") or 3600)
        email: Optional[str] = None
        try:
            ui_resp = await self._get_json(
                GOOGLE_USERINFO_ENDPOINT,
                {"Authorization": f"Bearer {access_token}"},
            )
            if ui_resp.status_code == 200:
                email = ui_resp.json().get("email")
        except Exception as exc:
            logger.warning("Could not fetch Google userinfo email: %s", exc)

        existing = self._load_token_data() or {}
        refresh_token = payload.get("refresh_token") or existing.get("refresh_token")
        granted_scopes = (
            [s for s in str(payload.get("scope", "")).split() if s]
            if payload.get("scope")
            else []
        )
        if REQUIRED_GMAIL_SEND_SCOPE not in granted_scopes:
            self._clear_token_data()
            raise GmailAuthError(
                "Google OAuth did not grant the required 'gmail.send' scope. "
                "Please reconnect Gmail and enable 'Send email on your behalf' on the consent screen."
            )

        self._save_token_data(
            {
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_at": time.time() + expires_in,
                "email": email or existing.get("email"),
                "scopes": granted_scopes,
                "token_type": payload.get("token_type", "Bearer"),
            }
        )
        logger.info("Connected Gmail account via Google OAuth 2.0 (email=%s)", email or "unknown")
        return self.get_status()

    def disconnect(self) -> GmailConnectionStatus:
        self._clear_token_data()
        logger.info("Disconnected Gmail account and cleared stored tokens.")
        return self.get_status()

    async def _refresh_access_token(self, token_data: Dict[str, Any]) -> Dict[str, Any]:
        refresh_token = token_data.get("refresh_token")
        if not refresh_token or not self._is_configured():
            self._clear_token_data()
            raise GmailAuthError("Gmail session expired. Please reconnect your Gmail account.")

        resp = await self._post_form(
            GOOGLE_TOKEN_ENDPOINT,
            {
                "client_id": self._settings.google_oauth_client_id.strip(),
                "client_secret": self._settings.google_oauth_client_secret.strip(),
                "refresh_token": str(refresh_token),
                "grant_type": "refresh_token",
            },
        )
        if resp.status_code >= 400:
            self._clear_token_data()
            raise GmailAuthError(
                f"Failed to refresh Gmail access token ({resp.status_code}). Please reconnect Gmail."
            )
        refreshed = resp.json()
        new_access = refreshed.get("access_token")
        if not new_access:
            self._clear_token_data()
            raise GmailAuthError("Google token refresh did not return an access_token.")

        updated = dict(token_data)
        updated["access_token"] = new_access
        updated["expires_at"] = time.time() + float(refreshed.get("expires_in") or 3600)
        if refreshed.get("scope"):
            updated["scopes"] = [s for s in str(refreshed["scope"]).split() if s]
        if not self._has_send_scope(updated):
            self._clear_token_data()
            raise GmailAuthError(
                "Refreshed Gmail token is missing 'gmail.send' scope. Please reconnect Gmail."
            )
        self._save_token_data(updated)
        return updated

    async def _ensure_valid_access_token(self) -> Dict[str, Any]:
        data = self._load_token_data()
        if not data or not data.get("access_token"):
            raise GmailAuthError("Gmail account is not connected. Please connect Gmail first.")

        if not self._has_send_scope(data):
            self._clear_token_data()
            raise GmailAuthError(
                "Stored Gmail token is missing the required 'gmail.send' scope. "
                "Please reconnect Gmail and grant 'Send email on your behalf' permission."
            )

        expires_at = float(data.get("expires_at") or 0)
        if expires_at and time.time() >= (expires_at - 30):
            data = await self._refresh_access_token(data)
        return data

    @staticmethod
    def _build_raw_message(to: str, subject: str, body: str, sender: Optional[str] = None) -> str:
        msg = EmailMessage()
        msg["To"] = to.strip()
        if sender:
            msg["From"] = sender.strip()
        msg["Subject"] = subject.strip()
        msg.set_content(body)
        return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")

    async def send_email(self, to: str, subject: str, body: str) -> GmailSendResult:
        cleaned_to = (to or "").strip()
        if not cleaned_to or not _EMAIL_RE.fullmatch(cleaned_to):
            raise GmailIntegrationError(
                f"Invalid recipient email address: '{to}'",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        cleaned_subject = (subject or "").strip()
        if not cleaned_subject:
            raise GmailIntegrationError(
                "Email subject cannot be empty.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )

        token_data = await self._ensure_valid_access_token()
        raw_b64 = self._build_raw_message(
            to=cleaned_to,
            subject=cleaned_subject,
            body=body or "",
            sender=token_data.get("email"),
        )

        resp = await self._post_json(
            GMAIL_SEND_ENDPOINT,
            headers={"Authorization": f"Bearer {token_data['access_token']}"},
            json_body={"raw": raw_b64},
        )
        if resp.status_code == 401 and token_data.get("refresh_token"):
            token_data = await self._refresh_access_token(token_data)
            resp = await self._post_json(
                GMAIL_SEND_ENDPOINT,
                headers={"Authorization": f"Bearer {token_data['access_token']}"},
                json_body={"raw": raw_b64},
            )

        if resp.status_code == 401:
            self._clear_token_data()
            raise GmailAuthError("Gmail authorization expired or was revoked. Please reconnect Gmail.")
        if resp.status_code == 403 and (
            "insufficient authentication scopes" in resp.text.lower()
            or "access_token_scope_insufficient" in resp.text.lower()
        ):
            self._clear_token_data()
            raise GmailAuthError(
                "Gmail authorization lacks 'gmail.send' scope (403). Please reconnect Gmail and grant 'Send email on your behalf'."
            )
        if resp.status_code >= 400:
            raise GmailIntegrationError(
                f"Gmail API send failed ({resp.status_code}): {resp.text[:300]}",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )

        data = resp.json()
        return GmailSendResult(
            sent=True,
            message_id=str(data.get("id") or ""),
            thread_id=data.get("threadId"),
            label_ids=list(data.get("labelIds") or ["SENT"]),
            to=cleaned_to,
            subject=cleaned_subject,
            sender_email=token_data.get("email"),
        )

    @staticmethod
    def extract_recipient_and_name(prompt: str) -> tuple[Optional[str], Optional[str]]:
        emails = _EMAIL_RE.findall(prompt or "")
        to_email = emails[0] if emails else None
        name_match = re.search(
            r"\b(?:e?-?mail|mail|message|write)\s+(?:to\s+)?([A-Za-z][A-Za-z'-]{1,30})(?=\s+(?:that|about|regarding|saying)\b|[\.\,\:\-\n]|$)",
            prompt or "",
            re.IGNORECASE,
        )
        recipient_name = name_match.group(1) if name_match else None
        if recipient_name and recipient_name.lower() in (
            "an",
            "a",
            "the",
            "my",
            "this",
            "that",
            "someone",
            "anyone",
        ):
            recipient_name = None
        if recipient_name:
            recipient_name = recipient_name[0].upper() + recipient_name[1:]
        return to_email, recipient_name

    async def compose_draft_with_gemini(
        self,
        prompt: str,
        recipient_email: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Generate a clean email subject and professional body using Gemini AI.
        Raises GmailDraftGenerationError on any AI failure; never falls back to raw prompt.
        """
        import asyncio
        from google.genai import types as genai_types
        from app.services.gemini_provider import GeminiProvider, _strip_markdown_fences

        found_email, extracted_name = self.extract_recipient_and_name(prompt)
        to_email = (recipient_email or found_email or "").strip() or None

        provider = self._gemini_provider or GeminiProvider()
        try:
            client = provider._get_client()
        except Exception as exc:
            raise GmailDraftGenerationError(
                f"Gemini AI is unavailable for email drafting: {exc}. Please check GEMINI_API_KEY and retry."
            ) from exc

        system_instruction = (
            "You are an executive email assistant. Convert the user's natural-language instruction "
            "into a JSON object with `subject`, `body`, and optional `recipient_name`.\n"
            "Rules:\n"
            "- NEVER repeat the user's command prefix (e.g. NEVER write 'Send email to ...').\n"
            "- Generate a concise, clear subject line (e.g. 'Meeting Postponed').\n"
            "- Write a polite, professional email body with greeting and sign-off "
            "(e.g. 'Hi Hari,\\n\\nToday\\'s meeting has been postponed to Monday.\\n\\nBest regards.').\n"
            "- Return valid JSON only."
        )
        user_content = (
            f"User instruction: {prompt}\n"
            f"Recipient name hint: {extracted_name or 'unknown'}\n"
            f"Recipient email: {to_email or 'unknown'}"
        )
        config = genai_types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="application/json",
            response_schema=GeneratedEmailDraft,
            temperature=0.2,
        )
        try:
            response = await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=provider.model,
                    contents=user_content,
                    config=config,
                ),
                timeout=provider.timeout_seconds,
            )
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise GmailDraftGenerationError(
                "Gemini AI timed out while generating the email draft. Please retry."
            ) from exc
        except Exception as exc:
            raise GmailDraftGenerationError(
                f"Gemini AI failed to generate the email draft: {exc}. Please retry."
            ) from exc

        raw_text = (getattr(response, "text", None) or "").strip()
        if not raw_text:
            raise GmailDraftGenerationError(
                "Gemini AI returned an empty response while drafting the email. Please retry."
            )
        try:
            parsed = GeneratedEmailDraft.model_validate_json(_strip_markdown_fences(raw_text))
        except Exception as exc:
            raise GmailDraftGenerationError(
                f"Gemini AI returned invalid draft JSON: {exc}. Please retry."
            ) from exc

        clean_prompt = (prompt or "").strip().lower()
        clean_body = parsed.body.strip()
        if clean_prompt and clean_prompt == clean_body.lower():
            raise GmailDraftGenerationError(
                "Gemini AI echoed the raw instruction instead of composing a professional email. Please retry."
            )

        return {
            "to": to_email,
            "recipient_name": parsed.recipient_name or extracted_name,
            "subject": parsed.subject.strip(),
            "body": clean_body,
        }

    @classmethod
    def compose_draft_fallback(
        cls, prompt: str, recipient_email: Optional[str] = None
    ) -> Dict[str, Any]:
        found_email, recipient_name = cls.extract_recipient_and_name(prompt)
        to_email = (recipient_email or found_email or "").strip() or None

        # Strip the leading "Send [an] email [to <Name/Email>] [that/about/...]" prefix
        cleaned_msg = re.sub(
            r"^\s*(?:please\s+)?(?:send|write|compose|draft)\s+(?:an?\s+)?e?-?mail(?:\s+to\s+[^\s\.\,\:\-]+)?(?:\s+(?:that|about|regarding|saying))?[\.\,\:\-\s]*",
            "",
            prompt or "",
            flags=re.IGNORECASE,
        ).strip()
        if not cleaned_msg:
            cleaned_msg = (prompt or "").strip()

        # Normalize common contractions, weekdays, and clock times for a clean professional body
        cleaned_msg = re.sub(r"\btodays\b", "today's", cleaned_msg, flags=re.IGNORECASE)
        cleaned_msg = re.sub(r"\btomorrows\b", "tomorrow's", cleaned_msg, flags=re.IGNORECASE)
        cleaned_msg = re.sub(r"\bis postponed\b", "has been postponed", cleaned_msg, flags=re.IGNORECASE)
        for day in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"):
            cleaned_msg = re.sub(rf"\b{day.lower()}\b", day, cleaned_msg, flags=re.IGNORECASE)
        cleaned_msg = re.sub(
            r"\b(\d{1,2}(?::\d{2})?)\s*(am|pm)\b",
            lambda m: f"{m.group(1)} {m.group(2).upper()}",
            cleaned_msg,
            flags=re.IGNORECASE,
        )

        low = cleaned_msg.lower()
        if "postponed" in low or "rescheduled" in low:
            subject = "Meeting Postponed"
        else:
            words = re.sub(r"[^\w\s']", "", cleaned_msg).split()[:7]
            subject = " ".join(words).capitalize() if words else "Message from Z-Operator"

        greeting = f"Hi {recipient_name}," if recipient_name else "Hello,"
        body_sentence = (
            cleaned_msg[0].upper() + cleaned_msg[1:]
            if len(cleaned_msg) > 1
            else cleaned_msg
        )
        if body_sentence and body_sentence[-1] not in ".!?":
            body_sentence += "."
        body = f"{greeting}\n\n{body_sentence}\n\nBest regards"

        return {
            "to": to_email,
            "recipient_name": recipient_name,
            "subject": subject,
            "body": body,
        }


_gmail_service_instance: Optional[GmailService] = None
_gmail_service_lock = threading.Lock()


def get_gmail_service() -> GmailService:
    global _gmail_service_instance
    with _gmail_service_lock:
        if _gmail_service_instance is None:
            _gmail_service_instance = GmailService()
        return _gmail_service_instance
