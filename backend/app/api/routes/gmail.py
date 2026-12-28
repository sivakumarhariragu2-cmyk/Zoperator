from typing import List, Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request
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
    request: Request,
    gmail: GmailService = Depends(get_gmail_service),
) -> GmailConnectResponse:
    """Start Google OAuth 2.0 flow with minimum Gmail send/identity scopes."""
    settings = getattr(gmail, "_settings", None) or get_settings()
    forwarded_proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
    forwarded_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
    inferred_callback = (
        f"{forwarded_proto}://{forwarded_host}/api/integrations/gmail/callback"
        if forwarded_host and "127.0.0.1" not in forwarded_host and "localhost" not in forwarded_host
        else None
    )

    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    allowed_origins = {o.rstrip("/") for o in settings.cors_origins} | {
        "https://zoperator.vercel.app",
        "https://zoperator-an7re09wt-hariharans-projects-e1441220.vercel.app",
    }
    inferred_frontend = origin if origin and origin in allowed_origins else None

    res = gmail.build_auth_url(
        redirect_uri=inferred_callback,
        frontend_redirect_url=inferred_frontend,
    )
    return GmailConnectResponse(auth_url=res["auth_url"], state=res["state"])


@router.get("/callback")
async def gmail_callback(
    code: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
    error: Optional[str] = Query(default=None),
    gmail: GmailService = Depends(get_gmail_service),
) -> RedirectResponse:
    """Handle Google OAuth 2.0 callback, store tokens securely, and redirect to UI."""
    base_redirect = gmail.peek_frontend_redirect_url(state)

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
