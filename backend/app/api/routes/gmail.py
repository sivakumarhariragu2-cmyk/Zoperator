from typing import List, Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from app.core.config import get_settings
from app.services.gmail_service import GmailService, get_gmail_service

router = APIRouter(prefix="/integrations/gmail", tags=["integrations"])


class GmailStatusResponse(BaseModel):
    configured: bool
    connected: bool
    email: Optional[str] = None
    scopes: List[str] = []
    token_expired: bool = False
    message: Optional[str] = None


class GmailConnectResponse(BaseModel):
    auth_url: str
    state: str


@router.get("/status", response_model=GmailStatusResponse)
def gmail_status(
    gmail: GmailService = Depends(get_gmail_service),
) -> GmailStatusResponse:
    """Return Gmail OAuth connection status without exposing any tokens or secrets."""
    st = gmail.get_status()
    return GmailStatusResponse(
        configured=st.configured,
        connected=st.connected,
        email=st.email,
        scopes=st.scopes,
        token_expired=st.token_expired,
        message=st.message,
    )


@router.post("/connect", response_model=GmailConnectResponse)
def gmail_connect(
    gmail: GmailService = Depends(get_gmail_service),
) -> GmailConnectResponse:
    """Start Google OAuth 2.0 flow with minimum Gmail send/identity scopes."""
    res = gmail.build_auth_url()
    return GmailConnectResponse(auth_url=res["auth_url"], state=res["state"])


@router.get("/callback")
async def gmail_callback(
    code: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
    error: Optional[str] = Query(default=None),
    gmail: GmailService = Depends(get_gmail_service),
) -> RedirectResponse:
    """Handle Google OAuth 2.0 callback, store tokens securely, and redirect to UI."""
    settings = get_settings()
    base_redirect = settings.gmail_frontend_redirect_url.rstrip("/")

    if error:
        return RedirectResponse(url=f"{base_redirect}/?{urlencode({'gmail': 'error', 'reason': error})}")
    if not code or not state:
        return RedirectResponse(
            url=f"{base_redirect}/?{urlencode({'gmail': 'error', 'reason': 'Missing OAuth code or state'})}"
        )

    try:
        st = await gmail.handle_callback(code=code, state=state)
        return RedirectResponse(
            url=f"{base_redirect}/?{urlencode({'gmail': 'connected', 'email': st.email or ''})}"
        )
    except Exception as exc:
        return RedirectResponse(
            url=f"{base_redirect}/?{urlencode({'gmail': 'error', 'reason': str(exc)})}"
        )


@router.post("/disconnect", response_model=GmailStatusResponse)
def gmail_disconnect(
    gmail: GmailService = Depends(get_gmail_service),
) -> GmailStatusResponse:
    """Disconnect Gmail and remove stored backend tokens."""
    st = gmail.disconnect()
    return GmailStatusResponse(
        configured=st.configured,
        connected=st.connected,
        email=st.email,
        scopes=st.scopes,
        token_expired=st.token_expired,
        message=st.message,
    )
