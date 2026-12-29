import asyncio
import base64
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import logging
import secrets
import threading
from typing import Any, Dict, List, Optional
import uuid

from fastapi import status

from app.core.auth import _get_signing_key
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.schemas.extension import (
    ExtensionCommandPayload,
    ExtensionCommandResultRequest,
)

logger = logging.getLogger("zoperator.extension")

ALLOWED_EXTENSION_ACTIONS = frozenset(
    {
        "navigate",
        "read_page",
        "find_element",
        "click",
        "type",
        "submit",
        "scroll",
        "wait",
        "extract",
        "verify",
        "check_auth",
    }
)

_PAIRING_TTL_SECONDS = 300
_TOKEN_TTL_HOURS = 12
_HEARTBEAT_STALE_SECONDS = 65.0


class ExtensionError(AppError):
    """Base error for Chrome Extension bridge operations."""

    def __init__(
        self,
        message: str,
        status_code: int = status.HTTP_502_BAD_GATEWAY,
    ) -> None:
        super().__init__(message=message, status_code=status_code)


@dataclass
class _PairingEntry:
    code: str
    user_id: Optional[str]
    expires_at: datetime


@dataclass
class _ConnectedExtension:
    extension_id: str
    user_id: Optional[str]
    browser_name: str
    extension_version: str
    active_tab_url: Optional[str]
    active_tab_title: Optional[str]
    connected_at: datetime
    last_seen_at: datetime
    pending_commands: List[ExtensionCommandPayload] = field(default_factory=list)


class ExtensionBridge:
    """
    In-memory coordinator for paired Z-Operator Chrome Extension sessions,
    short-lived pairing codes, and validated step command/result queues.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pairings: Dict[str, _PairingEntry] = {}
        self._extensions: Dict[str, _ConnectedExtension] = {}
        self._command_futures: Dict[str, asyncio.Future] = {}
        self._command_loops: Dict[str, asyncio.AbstractEventLoop] = {}
        self._command_owners: Dict[str, str] = {}
        self._delivered_commands: set[str] = set()
        self._finished_tasks_by_ext: Dict[str, List[str]] = {}

    def start_pairing(self, user_id: Optional[str] = None) -> Dict[str, Any]:
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=_PAIRING_TTL_SECONDS)
        # 6-char uppercase alphanumeric code excluding ambiguous chars
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        code = "".join(secrets.choice(alphabet) for _ in range(6))

        with self._lock:
            # Prune expired pairing codes
            expired = [k for k, v in self._pairings.items() if v.expires_at <= now]
            for k in expired:
                self._pairings.pop(k, None)
            self._pairings[code] = _PairingEntry(
                code=code,
                user_id=user_id,
                expires_at=expires_at,
            )
        return {
            "pairing_code": code,
            "expires_at": expires_at,
            "ttl_seconds": _PAIRING_TTL_SECONDS,
        }

    def _sign_extension_token(
        self,
        extension_id: str,
        user_id: Optional[str],
        settings: Optional[Settings] = None,
    ) -> tuple[str, datetime]:
        cfg = settings or get_settings()
        now = datetime.now(timezone.utc)
        exp = now + timedelta(hours=_TOKEN_TTL_HOURS)
        payload = {
            "ext": extension_id,
            "sub": user_id or "local-operator",
            "scope": "chrome_extension",
            "iat": int(now.timestamp()),
            "exp": int(exp.timestamp()),
        }
        payload_b64 = (
            base64.urlsafe_b64encode(
                json.dumps(payload, separators=(",", ":")).encode("utf-8")
            )
            .decode("ascii")
            .rstrip("=")
        )
        sig = hmac.new(
            _get_signing_key(cfg), payload_b64.encode("ascii"), hashlib.sha256
        ).digest()
        sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
        return f"{payload_b64}.{sig_b64}", exp

    def verify_extension_token(
        self,
        token: str,
        settings: Optional[Settings] = None,
    ) -> Dict[str, Any]:
        cfg = settings or get_settings()
        try:
            payload_b64, sig_b64 = token.strip().split(".", 1)
            expected_sig = hmac.new(
                _get_signing_key(cfg), payload_b64.encode("ascii"), hashlib.sha256
            ).digest()
            expected_b64 = (
                base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")
            )
            if not hmac.compare_digest(sig_b64, expected_b64):
                raise ValueError("Invalid signature")
            padded = payload_b64 + "=" * (-len(payload_b64) % 4)
            data = json.loads(
                base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
            )
            if data.get("scope") != "chrome_extension" or not data.get("ext"):
                raise ValueError("Invalid extension scope")
            if int(data.get("exp", 0)) < int(datetime.now(timezone.utc).timestamp()):
                raise ValueError("Token expired")
            return data
        except Exception as exc:
            raise ExtensionError(
                "Invalid or expired Chrome Extension token.",
                status_code=status.HTTP_401_UNAUTHORIZED,
            ) from exc

    def complete_pairing(
        self,
        pairing_code: str,
        extension_version: str = "1.0.0",
        browser_name: str = "Chrome",
        active_tab_url: Optional[str] = None,
        active_tab_title: Optional[str] = None,
    ) -> Dict[str, Any]:
        normalized = (pairing_code or "").strip().upper()
        now = datetime.now(timezone.utc)
        with self._lock:
            entry = self._pairings.pop(normalized, None)
            if entry is None or entry.expires_at <= now:
                raise ExtensionError(
                    "Invalid or expired pairing code. Generate a new pairing code in Z-Operator.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            ext_id = f"ext-{uuid.uuid4().hex[:12]}"
            conn = _ConnectedExtension(
                extension_id=ext_id,
                user_id=entry.user_id,
                browser_name=browser_name,
                extension_version=extension_version,
                active_tab_url=active_tab_url,
                active_tab_title=active_tab_title,
                connected_at=now,
                last_seen_at=now,
            )
            self._extensions[ext_id] = conn

        token, expires_at = self._sign_extension_token(ext_id, entry.user_id)
        logger.info("Chrome Extension paired: %s (%s %s)", ext_id, browser_name, extension_version)
        return {
            "extension_id": ext_id,
            "extension_token": token,
            "expires_at": expires_at,
        }

    def record_heartbeat(
        self,
        extension_id: str,
        active_tab_url: Optional[str] = None,
        active_tab_title: Optional[str] = None,
    ) -> _ConnectedExtension:
        now = datetime.now(timezone.utc)
        with self._lock:
            ext = self._extensions.get(extension_id)
            if ext is None:
                raise ExtensionError(
                    "Extension session not found; please pair again.",
                    status_code=status.HTTP_401_UNAUTHORIZED,
                )
            ext.last_seen_at = now
            if active_tab_url is not None:
                ext.active_tab_url = active_tab_url
            if active_tab_title is not None:
                ext.active_tab_title = active_tab_title
            return ext

    def disconnect(self, extension_id: Optional[str] = None, user_id: Optional[str] = None) -> None:
        with self._lock:
            targets: List[str] = []
            if extension_id:
                targets = [extension_id]
            else:
                targets = [
                    eid
                    for eid, ext in self._extensions.items()
                    if user_id is None or ext.user_id == user_id
                ]
            for eid in targets:
                self._extensions.pop(eid, None)
                # Fail any pending command futures owned by this extension
                for cid, owner_id in list(self._command_owners.items()):
                    if owner_id == eid:
                        fut = self._command_futures.pop(cid, None)
                        loop = self._command_loops.pop(cid, None)
                        self._command_owners.pop(cid, None)
                        if fut is not None and loop is not None and not fut.done():
                            loop.call_soon_threadsafe(
                                fut.set_exception,
                                ExtensionError("Chrome Extension disconnected during execution."),
                            )

    def get_active_extension(self, user_id: Optional[str] = None) -> Optional[_ConnectedExtension]:
        now = datetime.now(timezone.utc)
        with self._lock:
            candidates = [
                ext
                for ext in self._extensions.values()
                if (user_id is None or ext.user_id in (None, user_id))
                and (now - ext.last_seen_at).total_seconds() <= _HEARTBEAT_STALE_SECONDS
            ]
            if not candidates:
                return None
            candidates.sort(key=lambda e: e.last_seen_at, reverse=True)
            return candidates[0]

    def pop_next_command(self, extension_id: str) -> Optional[ExtensionCommandPayload]:
        now = datetime.now(timezone.utc)
        with self._lock:
            ext = self._extensions.get(extension_id)
            if ext is None:
                raise ExtensionError(
                    "Extension session not found; please pair again.",
                    status_code=status.HTTP_401_UNAUTHORIZED,
                )
            ext.last_seen_at = now
            if ext.pending_commands:
                cmd = ext.pending_commands.pop(0)
                self._delivered_commands.add(cmd.command_id)
                logger.info(
                    "Extension poll DELIVER: command_id=%s task_id=%s step=%s action=%s ext=%s",
                    cmd.command_id,
                    cmd.task_id,
                    cmd.step_number,
                    cmd.action,
                    extension_id,
                )
                return cmd
            return None

    def mark_task_finished(self, task_id: str, user_id: Optional[str] = None) -> None:
        ext = self.get_active_extension(user_id=user_id)
        if ext is None:
            return
        with self._lock:
            bucket = self._finished_tasks_by_ext.setdefault(ext.extension_id, [])
            if task_id not in bucket:
                bucket.append(task_id)

    def pop_finished_tasks(self, extension_id: str) -> List[str]:
        with self._lock:
            return list(self._finished_tasks_by_ext.pop(extension_id, []))

    def submit_command_result(
        self,
        extension_id: str,
        command_id: str,
        result: ExtensionCommandResultRequest,
    ) -> None:
        with self._lock:
            owner_id = self._command_owners.get(command_id)
            if owner_id is not None and owner_id != extension_id:
                raise ExtensionError(
                    "Command does not belong to this extension session.",
                    status_code=status.HTTP_403_FORBIDDEN,
                )
            fut = self._command_futures.pop(command_id, None)
            loop = self._command_loops.pop(command_id, None)
            self._command_owners.pop(command_id, None)
            self._delivered_commands.discard(command_id)
            ext = self._extensions.get(extension_id)
            if ext is not None:
                ext.last_seen_at = datetime.now(timezone.utc)
                if result.current_url:
                    ext.active_tab_url = result.current_url
                if result.page_title:
                    ext.active_tab_title = result.page_title

        logger.info(
            "Extension result ACK: command_id=%s ext=%s status=%s future_found=%s url=%s",
            command_id,
            extension_id,
            result.status,
            fut is not None,
            result.current_url,
        )
        if fut is not None and loop is not None and not fut.done():
            loop.call_soon_threadsafe(fut.set_result, result)

    async def dispatch_command(
        self,
        task_id: str,
        step_number: int,
        action: str,
        target: str = "",
        value: Optional[str] = None,
        expected_outcome: str = "",
        user_id: Optional[str] = None,
        timeout_seconds: float = 45.0,
    ) -> ExtensionCommandResultRequest:
        if action not in ALLOWED_EXTENSION_ACTIONS:
            raise ExtensionError(
                f"Action '{action}' is not in the Chrome Extension allowlist.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        ext = self.get_active_extension(user_id=user_id)
        if ext is None:
            raise ExtensionError(
                "Chrome Extension is not connected. Open the Z-Operator Chrome Extension popup and pair it first.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        cmd_id = f"cmd-{uuid.uuid4().hex[:12]}"
        payload = ExtensionCommandPayload(
            command_id=cmd_id,
            task_id=task_id,
            step_number=step_number,
            action=action,  # type: ignore[arg-type]
            target=target,
            value=value,
            expected_outcome=expected_outcome,
        )

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()

        with self._lock:
            target_ext = self._extensions.get(ext.extension_id)
            if target_ext is None:
                raise ExtensionError(
                    "Chrome Extension disconnected before command dispatch.",
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
            self._command_futures[cmd_id] = fut
            self._command_loops[cmd_id] = loop
            self._command_owners[cmd_id] = ext.extension_id
            target_ext.pending_commands.append(payload)
            logger.info(
                "Extension command ENQUEUE: command_id=%s task_id=%s step=%s action=%s ext=%s queue_len=%s",
                cmd_id,
                task_id,
                step_number,
                action,
                ext.extension_id,
                len(target_ext.pending_commands),
            )

        try:
            return await asyncio.wait_for(fut, timeout=timeout_seconds)
        except asyncio.TimeoutError as exc:
            with self._lock:
                self._command_futures.pop(cmd_id, None)
                self._command_loops.pop(cmd_id, None)
                self._command_owners.pop(cmd_id, None)
                was_delivered = cmd_id in self._delivered_commands
                self._delivered_commands.discard(cmd_id)
            logger.error(
                "Extension command TIMEOUT: command_id=%s task_id=%s step=%s action=%s ext=%s delivered=%s",
                cmd_id,
                task_id,
                step_number,
                action,
                ext.extension_id,
                was_delivered,
            )
            detail_hint = (
                "Command was delivered to the extension, but no result was returned (reload the extension in chrome://extensions)."
                if was_delivered
                else "Command was queued but never polled by the extension."
            )
            raise ExtensionError(
                f"Chrome Extension did not respond within {int(timeout_seconds)}s for step {step_number} ({action}). {detail_hint}",
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            ) from exc


_EXTENSION_BRIDGE = ExtensionBridge()


def get_extension_bridge() -> ExtensionBridge:
    return _EXTENSION_BRIDGE
