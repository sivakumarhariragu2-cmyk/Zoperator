from typing import Optional

from fastapi import APIRouter, Depends, Header, status

from app.core.auth import get_optional_current_user
from app.models.user import User
from app.schemas.extension import (
    ExtensionCommandResultRequest,
    ExtensionHeartbeatRequest,
    ExtensionNextCommandResponse,
    ExtensionPairCompleteRequest,
    ExtensionPairCompleteResponse,
    ExtensionPairStartResponse,
    ExtensionStatusResponse,
)
from app.services.extension_bridge import (
    ExtensionBridge,
    ExtensionError,
    get_extension_bridge,
)

router = APIRouter(prefix="/extension", tags=["Chrome Extension"])


def _require_extension_auth(
    x_extension_token: Optional[str] = Header(default=None, alias="X-Extension-Token"),
    bridge: ExtensionBridge = Depends(get_extension_bridge),
) -> str:
    if not x_extension_token or not x_extension_token.strip():
        raise ExtensionError(
            "Missing X-Extension-Token header.",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    claims = bridge.verify_extension_token(x_extension_token)
    return str(claims["ext"])


@router.post("/pair/start", response_model=ExtensionPairStartResponse)
def start_extension_pairing(
    current_user: Optional[User] = Depends(get_optional_current_user),
    bridge: ExtensionBridge = Depends(get_extension_bridge),
) -> ExtensionPairStartResponse:
    """Issue a short-lived 6-character pairing code for the Chrome Extension."""
    res = bridge.start_pairing(user_id=current_user.id if current_user else None)
    return ExtensionPairStartResponse(**res)


@router.post("/pair/complete", response_model=ExtensionPairCompleteResponse)
def complete_extension_pairing(
    payload: ExtensionPairCompleteRequest,
    bridge: ExtensionBridge = Depends(get_extension_bridge),
) -> ExtensionPairCompleteResponse:
    """Exchange a short-lived pairing code for a signed extension token."""
    res = bridge.complete_pairing(
        pairing_code=payload.pairing_code,
        extension_version=payload.extension_version,
        browser_name=payload.browser_name,
        active_tab_url=payload.active_tab_url,
        active_tab_title=payload.active_tab_title,
    )
    return ExtensionPairCompleteResponse(**res)


@router.get("/status", response_model=ExtensionStatusResponse)
def get_extension_status(
    current_user: Optional[User] = Depends(get_optional_current_user),
    bridge: ExtensionBridge = Depends(get_extension_bridge),
) -> ExtensionStatusResponse:
    """Return current Chrome Extension connection status and active tab metadata."""
    ext = bridge.get_active_extension(user_id=current_user.id if current_user else None)
    if ext is None:
        return ExtensionStatusResponse(connected=False)
    return ExtensionStatusResponse(
        connected=True,
        extension_id=ext.extension_id,
        browser_name=ext.browser_name,
        extension_version=ext.extension_version,
        active_tab_url=ext.active_tab_url,
        active_tab_title=ext.active_tab_title,
        last_seen_at=ext.last_seen_at,
    )


@router.post("/heartbeat", response_model=ExtensionStatusResponse)
def extension_heartbeat(
    payload: ExtensionHeartbeatRequest,
    extension_id: str = Depends(_require_extension_auth),
    bridge: ExtensionBridge = Depends(get_extension_bridge),
) -> ExtensionStatusResponse:
    """Record extension heartbeat and active tab URL/title."""
    ext = bridge.record_heartbeat(
        extension_id=extension_id,
        active_tab_url=payload.active_tab_url,
        active_tab_title=payload.active_tab_title,
    )
    return ExtensionStatusResponse(
        connected=True,
        extension_id=ext.extension_id,
        browser_name=ext.browser_name,
        extension_version=ext.extension_version,
        active_tab_url=ext.active_tab_url,
        active_tab_title=ext.active_tab_title,
        last_seen_at=ext.last_seen_at,
    )


@router.post("/disconnect", response_model=ExtensionStatusResponse)
def disconnect_extension(
    x_extension_token: Optional[str] = Header(default=None, alias="X-Extension-Token"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    bridge: ExtensionBridge = Depends(get_extension_bridge),
) -> ExtensionStatusResponse:
    """Disconnect the paired Chrome Extension session cleanly."""
    ext_id: Optional[str] = None
    if x_extension_token and x_extension_token.strip():
        try:
            claims = bridge.verify_extension_token(x_extension_token)
            ext_id = str(claims["ext"])
        except ExtensionError:
            ext_id = None
    bridge.disconnect(
        extension_id=ext_id,
        user_id=current_user.id if current_user and ext_id is None else None,
    )
    return ExtensionStatusResponse(connected=False)


@router.get("/commands/next", response_model=ExtensionNextCommandResponse)
def get_next_extension_command(
    extension_id: str = Depends(_require_extension_auth),
    bridge: ExtensionBridge = Depends(get_extension_bridge),
) -> ExtensionNextCommandResponse:
    """Poll for the next validated allowlisted command for this Chrome Extension."""
    cmd = bridge.pop_next_command(extension_id)
    finished = bridge.pop_finished_tasks(extension_id)
    return ExtensionNextCommandResponse(
        has_command=cmd is not None,
        command=cmd,
        finished_task_ids=finished,
    )


@router.post("/commands/{command_id}/result")
def submit_extension_command_result(
    command_id: str,
    payload: ExtensionCommandResultRequest,
    extension_id: str = Depends(_require_extension_auth),
    bridge: ExtensionBridge = Depends(get_extension_bridge),
) -> dict:
    """Submit execution result for a dispatched extension command."""
    bridge.submit_command_result(
        extension_id=extension_id,
        command_id=command_id,
        result=payload,
    )
    return {"accepted": True, "commandId": command_id}
