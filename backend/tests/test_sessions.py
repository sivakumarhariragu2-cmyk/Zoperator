from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.browser_session import BrowserSession


def test_list_sessions_initially_empty(client: TestClient) -> None:
    response = client.get("/api/sessions")
    assert response.status_code == 200
    assert response.json() == []


def test_list_sessions_returns_persisted_records(
    client: TestClient, db_session: Session
) -> None:
    session_row = BrowserSession(
        label="Primary Worker Browser",
        engine="Chromium",
        status="idle",
        current_url="",
        page_title="",
        viewport="1440x900",
    )
    db_session.add(session_row)
    db_session.commit()

    response = client.get("/api/sessions")
    assert response.status_code == 200
    items = response.json()
    assert len(items) == 1
    assert items[0]["label"] == "Primary Worker Browser"
    assert items[0]["status"] == "idle"
    assert "lastHeartbeat" in items[0]
