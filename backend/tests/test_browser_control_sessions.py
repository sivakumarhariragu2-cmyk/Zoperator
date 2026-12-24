from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.browser_session import BrowserSession


def test_browser_control_session_lifecycle_navigate_refresh_inspect_stop(
    client: TestClient, tmp_path: Path
) -> None:
    page_file = tmp_path / "control_test.html"
    page_file.write_text(
        """<!doctype html>
        <html>
          <head><title>Browser Control Test Page</title></head>
          <body>
            <h1>Control Heading</h1>
            <a href="https://example.com">Example Link</a>
            <input type="text" placeholder="Search" />
            <button type="button">Submit</button>
          </body>
        </html>""",
        encoding="utf-8",
    )

    # 1. Start browser session
    start_resp = client.post(
        "/api/sessions",
        json={"label": "Control Verification", "headless": True},
    )
    assert start_resp.status_code == 201
    sess = start_resp.json()
    sid = sess["id"]
    assert sess["status"] == "active"
    assert sess["engine"] == "Chromium"

    try:
        # 2. Navigate
        nav_resp = client.post(
            f"/api/sessions/{sid}/navigate",
            json={"url": page_file.as_uri()},
        )
        assert nav_resp.status_code == 200
        nav_data = nav_resp.json()
        assert nav_data["status"] == "active"
        assert nav_data["pageTitle"] == "Browser Control Test Page"
        assert "control_test.html" in nav_data["currentUrl"]

        # 3. Refresh
        ref_resp = client.post(f"/api/sessions/{sid}/refresh")
        assert ref_resp.status_code == 200
        ref_data = ref_resp.json()
        assert ref_data["status"] == "active"
        assert ref_data["pageTitle"] == "Browser Control Test Page"

        # 4. Inspect (with live domSummary)
        insp_resp = client.get(f"/api/sessions/{sid}")
        assert insp_resp.status_code == 200
        insp_data = insp_resp.json()
        assert insp_data["domSummary"] is not None
        assert insp_data["domSummary"]["headings"] >= 1
        assert insp_data["domSummary"]["links"] >= 1
        assert insp_data["domSummary"]["inputs"] >= 1
        assert insp_data["domSummary"]["buttons"] >= 1

        # 5. Stop
        stop_resp = client.post(f"/api/sessions/{sid}/stop")
        assert stop_resp.status_code == 200
        stop_data = stop_resp.json()
        assert stop_data["status"] == "terminated"

        # Navigating a stopped session must return 409, not fake success
        dead_nav = client.post(
            f"/api/sessions/{sid}/navigate",
            json={"url": page_file.as_uri()},
        )
        assert dead_nav.status_code == 409
    finally:
        client.post(f"/api/sessions/{sid}/stop")


def test_list_sessions_reconciles_stale_active_rows_after_restart(
    client: TestClient, db_session: Session
) -> None:
    stale = BrowserSession(
        id="sess-stale-restart",
        label="Stale Pre-Restart Session",
        engine="Chromium",
        status="active",
        current_url="https://example.com",
        page_title="Example",
        viewport="1440x900",
        last_heartbeat=datetime.now(timezone.utc),
    )
    db_session.add(stale)
    db_session.commit()

    list_resp = client.get("/api/sessions")
    assert list_resp.status_code == 200
    rows = {r["id"]: r for r in list_resp.json()}
    assert rows["sess-stale-restart"]["status"] == "terminated"

    insp_resp = client.get("/api/sessions/sess-stale-restart")
    assert insp_resp.status_code == 200
    assert insp_resp.json()["status"] == "terminated"
