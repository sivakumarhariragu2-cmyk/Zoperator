from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, NotFoundError
from app.db.session import get_db
from app.models.browser_session import BrowserSession
from app.schemas.session import (
    BrowserEngineInfoResponse,
    BrowserSessionCreate,
    BrowserSessionInteractRequest,
    BrowserSessionNavigateRequest,
    BrowserSessionResponse,
    BrowserSessionScreenshotResponse,
    CrossBrowserCheckRequest,
    CrossBrowserCheckResponse,
    CrossBrowserEngineResult,
)
from app.services.browser_engine import (
    BrowserEngineError,
    BrowserSessionNotFoundError,
    PlaywrightBrowserEngine,
    get_browser_engine,
)

router = APIRouter(prefix="/sessions", tags=["sessions"])


def _to_response(
    record: BrowserSession,
    dom_summary: Optional[Dict[str, Any]] = None,
) -> BrowserSessionResponse:
    return BrowserSessionResponse(
        id=record.id,
        label=record.label,
        engine=record.engine,
        status=record.status,
        current_url=record.current_url,
        page_title=record.page_title,
        viewport=record.viewport,
        latency_ms=record.latency_ms,
        memory_mb=record.memory_mb,
        created_at=record.created_at,
        last_heartbeat=record.last_heartbeat,
        dom_summary=dom_summary,
    )


@router.get("", response_model=List[BrowserSessionResponse])
async def list_sessions(
    db: Session = Depends(get_db),
    engine: PlaywrightBrowserEngine = Depends(get_browser_engine),
) -> List[BrowserSessionResponse]:
    """
    List browser sessions recorded in the database, reconciling active rows
    against live Playwright browser handles so terminated/disconnected sessions
    are never reported as active.
    """
    stmt = select(BrowserSession).order_by(BrowserSession.created_at.desc())
    records = list(db.scalars(stmt).all())
    dirty = False

    for record in records:
        if record.status in ("active", "paused"):
            if not engine.has_session(record.id):
                record.status = "terminated"
                record.last_heartbeat = datetime.now(timezone.utc)
                dirty = True
            else:
                try:
                    handle = await engine.inspect_session(record.id)
                    record.status = handle.status
                    record.current_url = handle.current_url
                    record.page_title = handle.page_title
                    record.last_heartbeat = handle.last_heartbeat
                    dirty = True
                except (BrowserSessionNotFoundError, BrowserEngineError):
                    record.status = "terminated"
                    record.last_heartbeat = datetime.now(timezone.utc)
                    dirty = True

    if dirty:
        db.commit()
        for record in records:
            db.refresh(record)

    return [_to_response(r) for r in records]


@router.get("/engines", response_model=List[BrowserEngineInfoResponse])
async def list_browser_engines(
    engine: PlaywrightBrowserEngine = Depends(get_browser_engine),
) -> List[BrowserEngineInfoResponse]:
    """Detect available genuine Playwright browser engines on this host."""
    items = await engine.detect_browser_engines()
    return [BrowserEngineInfoResponse(**item) for item in items]


@router.post("/cross-browser-check", response_model=CrossBrowserCheckResponse)
async def run_cross_browser_check(
    payload: CrossBrowserCheckRequest,
    engine: PlaywrightBrowserEngine = Depends(get_browser_engine),
) -> CrossBrowserCheckResponse:
    """Launch each requested genuine browser engine, navigate, extract, verify, and close."""
    results = await engine.run_cross_browser_check(
        url=payload.url,
        engines=payload.engines,
        headless=payload.headless,
    )
    return CrossBrowserCheckResponse(
        url=payload.url,
        results=[CrossBrowserEngineResult(**r) for r in results],
        checked_at=datetime.now(timezone.utc),
    )


@router.post("", response_model=BrowserSessionResponse, status_code=status.HTTP_201_CREATED)
async def start_session(
    payload: BrowserSessionCreate | None = None,
    db: Session = Depends(get_db),
    engine: PlaywrightBrowserEngine = Depends(get_browser_engine),
) -> BrowserSessionResponse:
    """Start a real Playwright browser session using the requested engine and persist it."""
    req = payload or BrowserSessionCreate()
    handle = await engine.create_session(
        headless=req.headless,
        label=req.label,
        engine=req.engine,
    )

    record = BrowserSession(
        id=handle.id,
        label=handle.label,
        engine=handle.engine,
        status=handle.status,
        current_url=handle.current_url,
        page_title=handle.page_title,
        viewport=handle.viewport,
        last_heartbeat=handle.last_heartbeat,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return _to_response(record)


@router.get("/{session_id}", response_model=BrowserSessionResponse)
async def inspect_session(
    session_id: str,
    db: Session = Depends(get_db),
    engine: PlaywrightBrowserEngine = Depends(get_browser_engine),
) -> BrowserSessionResponse:
    """Inspect a browser session, syncing live URL/title/DOM summary if currently active."""
    record = db.get(BrowserSession, session_id)
    if record is None:
        raise NotFoundError("BrowserSession", session_id)

    dom_summary: Optional[Dict[str, Any]] = None
    try:
        handle = await engine.inspect_session(session_id)
        record.status = handle.status
        record.current_url = handle.current_url
        record.page_title = handle.page_title
        record.last_heartbeat = handle.last_heartbeat
        try:
            raw_dom = await engine.inspect_page_dom(session_id)
            dom_summary = {
                "url": raw_dom.get("url"),
                "title": raw_dom.get("title"),
                "headings": len(raw_dom.get("headings") or []),
                "links": raw_dom.get("links") if isinstance(raw_dom.get("links"), int) else len(raw_dom.get("links") or []),
                "inputs": len(raw_dom.get("inputs") or []),
                "buttons": len(raw_dom.get("buttons") or []),
                "tables": len(raw_dom.get("tables") or []),
            }
        except BrowserEngineError:
            dom_summary = None
        db.commit()
        db.refresh(record)
    except (BrowserSessionNotFoundError, BrowserEngineError):
        if record.status in ("active", "paused"):
            record.status = "terminated"
            record.last_heartbeat = datetime.now(timezone.utc)
            db.commit()
            db.refresh(record)

    return _to_response(record, dom_summary=dom_summary)


@router.post("/{session_id}/navigate", response_model=BrowserSessionResponse)
async def navigate_session(
    session_id: str,
    payload: BrowserSessionNavigateRequest,
    db: Session = Depends(get_db),
    engine: PlaywrightBrowserEngine = Depends(get_browser_engine),
) -> BrowserSessionResponse:
    """Navigate an active Playwright browser session to a URL."""
    record = db.get(BrowserSession, session_id)
    if record is None:
        raise NotFoundError("BrowserSession", session_id)

    try:
        handle = await engine.navigate_session(session_id, payload.url)
    except BrowserSessionNotFoundError as exc:
        if record.status in ("active", "paused"):
            record.status = "terminated"
            record.last_heartbeat = datetime.now(timezone.utc)
            db.commit()
        raise AppError(
            f"Browser session '{session_id}' is not active; start a new session.",
            status.HTTP_409_CONFLICT,
        ) from exc

    record.status = handle.status
    record.current_url = handle.current_url
    record.page_title = handle.page_title
    record.last_heartbeat = handle.last_heartbeat
    db.commit()
    db.refresh(record)
    return _to_response(record)


@router.post("/{session_id}/refresh", response_model=BrowserSessionResponse)
async def refresh_session(
    session_id: str,
    db: Session = Depends(get_db),
    engine: PlaywrightBrowserEngine = Depends(get_browser_engine),
) -> BrowserSessionResponse:
    """Reload the current webpage in an active Playwright browser session."""
    record = db.get(BrowserSession, session_id)
    if record is None:
        raise NotFoundError("BrowserSession", session_id)

    try:
        handle = await engine.refresh_session(session_id)
    except BrowserSessionNotFoundError as exc:
        if record.status in ("active", "paused"):
            record.status = "terminated"
            record.last_heartbeat = datetime.now(timezone.utc)
            db.commit()
        raise AppError(
            f"Browser session '{session_id}' is not active; start a new session.",
            status.HTTP_409_CONFLICT,
        ) from exc

    record.status = handle.status
    record.current_url = handle.current_url
    record.page_title = handle.page_title
    record.last_heartbeat = handle.last_heartbeat
    db.commit()
    db.refresh(record)
    return _to_response(record)


@router.post("/{session_id}/stop", response_model=BrowserSessionResponse)
@router.post("/{session_id}/terminate", response_model=BrowserSessionResponse)
async def stop_session(
    session_id: str,
    db: Session = Depends(get_db),
    engine: PlaywrightBrowserEngine = Depends(get_browser_engine),
) -> BrowserSessionResponse:
    """Stop a running Playwright browser session and mark it terminated."""
    record = db.get(BrowserSession, session_id)
    if record is None:
        raise NotFoundError("BrowserSession", session_id)

    try:
        await engine.close_session(session_id)
    except BrowserSessionNotFoundError:
        pass

    record.status = "terminated"
    record.last_heartbeat = datetime.now(timezone.utc)
    db.commit()
    db.refresh(record)
    return _to_response(record)


@router.post("/{session_id}/screenshot", response_model=BrowserSessionScreenshotResponse)
async def capture_session_screenshot(
    session_id: str,
    db: Session = Depends(get_db),
    engine: PlaywrightBrowserEngine = Depends(get_browser_engine),
) -> BrowserSessionScreenshotResponse:
    """Capture a real PNG screenshot from an active Playwright browser session."""
    record = db.get(BrowserSession, session_id)
    if record is None:
        raise NotFoundError("BrowserSession", session_id)

    try:
        shot = await engine.capture_screenshot(session_id)
    except BrowserSessionNotFoundError as exc:
        if record.status in ("active", "paused"):
            record.status = "terminated"
            record.last_heartbeat = datetime.now(timezone.utc)
            db.commit()
        raise AppError(
            f"Browser session '{session_id}' is not active; start a new session.",
            status.HTTP_409_CONFLICT,
        ) from exc

    record.current_url = shot["current_url"]
    record.page_title = shot["page_title"]
    record.last_heartbeat = shot["captured_at"]
    db.commit()
    return BrowserSessionScreenshotResponse(**shot)


@router.post("/{session_id}/interact", response_model=BrowserSessionScreenshotResponse)
async def interact_with_session(
    session_id: str,
    payload: BrowserSessionInteractRequest,
    db: Session = Depends(get_db),
    engine: PlaywrightBrowserEngine = Depends(get_browser_engine),
) -> BrowserSessionScreenshotResponse:
    """Forward direct user interaction (click/type/key) to an active session without storing credentials."""
    record = db.get(BrowserSession, session_id)
    if record is None:
        raise NotFoundError("BrowserSession", session_id)

    try:
        shot = await engine.interact_session(
            session_id,
            action=payload.action,
            x=payload.x,
            y=payload.y,
            text=payload.text,
            key=payload.key,
        )
    except BrowserSessionNotFoundError as exc:
        if record.status in ("active", "paused"):
            record.status = "terminated"
            record.last_heartbeat = datetime.now(timezone.utc)
            db.commit()
        raise AppError(
            f"Browser session '{session_id}' is not active; start a new session.",
            status.HTTP_409_CONFLICT,
        ) from exc

    record.current_url = shot["current_url"]
    record.page_title = shot["page_title"]
    record.last_heartbeat = shot["captured_at"]
    db.commit()
    return BrowserSessionScreenshotResponse(**shot)
