from pathlib import Path
import time
from typing import Any, Dict

from fastapi.testclient import TestClient
import httpx
import pytest

from app.api.routes.gmail import get_gmail_service as route_get_gmail_service
from app.api.routes.tasks import get_task_orchestrator
from app.core.config import Settings
from app.main import app as fastapi_app
from app.services.ai_router import AIProviderRouter, BaseAIProvider
from app.services.browser_engine import get_browser_engine
from app.services.excel_engine import get_excel_engine
from app.services.gmail_service import (
    GMAIL_SCOPES,
    GmailAuthError,
    GmailService,
)
from app.services.task_orchestrator import TaskOrchestrator


class _DummyAIProvider(BaseAIProvider):
    provider_name = "gemini"

    async def generate_plan(self, instruction: str, context: Dict[str, Any] | None = None):
        raise AssertionError("Gmail tasks should not require browser AI planning")


class _StubGeminiDraftClient:
    def __init__(self, response_text: str | None = None, error: Exception | None = None):
        self._response_text = response_text
        self._error = error
        self.model = "gemini-3.5-flash-lite"
        self.timeout_seconds = 10.0

    def _get_client(self):
        if self._error is not None and self._response_text is None:
            raise self._error
        outer = self

        class _Models:
            async def generate_content(self, **kwargs):
                if outer._error is not None:
                    raise outer._error

                class _Resp:
                    text = outer._response_text

                return _Resp()

        class _Aio:
            models = _Models()

        class _Client:
            aio = _Aio()

        return _Client()


def _make_settings(tmp_path: Path, configured: bool = True) -> Settings:
    return Settings(
        google_oauth_client_id="client-id-123" if configured else "",
        google_oauth_client_secret="client-secret-xyz" if configured else "",
        google_oauth_redirect_uri="http://127.0.0.1:8000/api/integrations/gmail/callback",
        gmail_token_store_path=str(tmp_path / "gmail_tokens.json"),
        gmail_frontend_redirect_url="http://127.0.0.1:5173",
    )


def test_gmail_oauth_flow_scopes_token_secrecy_and_disconnect(
    client: TestClient, tmp_path: Path
) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://oauth2.googleapis.com/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "secret-access-token",
                    "refresh_token": "secret-refresh-token",
                    "expires_in": 3600,
                    "scope": " ".join(GMAIL_SCOPES),
                    "token_type": "Bearer",
                },
            )
        if str(request.url) == "https://openidconnect.googleapis.com/v1/userinfo":
            return httpx.Response(200, json={"email": "operator@gmail.com"})
        return httpx.Response(404)

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    stub_gemini = _StubGeminiDraftClient(
        response_text='{"subject": "Meeting Postponed to 3 PM", "body": "Hi Rahul,\\n\\nPlease note that tomorrow\'s meeting has been postponed to 3 PM.\\n\\nBest regards.", "recipient_name": "Rahul"}'
    )
    gmail_svc = GmailService(
        settings=_make_settings(tmp_path),
        http_client=mock_http,
        gemini_provider=stub_gemini,
    )
    fastapi_app.dependency_overrides[route_get_gmail_service] = lambda: gmail_svc
    try:
        st0 = client.get("/api/integrations/gmail/status")
        assert st0.status_code == 200
        assert st0.json()["configured"] is True
        assert st0.json()["connected"] is False

        conn = client.post("/api/integrations/gmail/connect")
        assert conn.status_code == 200
        auth_url = conn.json()["auth_url"]
        state = conn.json()["state"]
        assert "gmail.send" in auth_url
        assert "openid" in auth_url
        assert "email" in auth_url

        cb = client.get(
            f"/api/integrations/gmail/callback?code=auth-code-1&state={state}",
            follow_redirects=False,
        )
        assert cb.status_code == 307
        assert "gmail=connected" in cb.headers["location"]

        st1 = client.get("/api/integrations/gmail/status")
        assert st1.status_code == 200
        body = st1.json()
        assert body["connected"] is True
        assert body["email"] == "operator@gmail.com"
        assert "secret-access-token" not in st1.text
        assert "secret-refresh-token" not in st1.text

        disc = client.post("/api/integrations/gmail/disconnect")
        assert disc.status_code == 200
        assert disc.json()["connected"] is False
    finally:
        fastapi_app.dependency_overrides.pop(route_get_gmail_service, None)


def test_gmail_expired_token_auto_refreshes_and_invalid_refresh_disconnects(
    tmp_path: Path,
) -> None:
    import asyncio

    calls = {"token": 0, "send": 0}

    def _handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://oauth2.googleapis.com/token":
            calls["token"] += 1
            if calls["token"] == 1:
                return httpx.Response(
                    200,
                    json={"access_token": "refreshed-token", "expires_in": 3600},
                )
            return httpx.Response(400, json={"error": "invalid_grant"})
        if str(request.url) == "https://gmail.googleapis.com/gmail/v1/users/me/messages/send":
            calls["send"] += 1
            return httpx.Response(
                200,
                json={"id": "msg-refreshed-1", "threadId": "thr-1", "labelIds": ["SENT"]},
            )
        return httpx.Response(404)

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    svc = GmailService(settings=_make_settings(tmp_path), http_client=mock_http)
    svc._save_token_data(
        {
            "access_token": "expired-token",
            "refresh_token": "valid-refresh",
            "expires_at": time.time() - 60,
            "email": "operator@gmail.com",
            "scopes": GMAIL_SCOPES,
        }
    )

    res = asyncio.run(svc.send_email("rahul@example.com", "Hello", "Test body"))
    assert res.sent is True
    assert res.message_id == "msg-refreshed-1"
    assert calls["token"] == 1

    # Now simulate expired token with revoked refresh token
    svc._save_token_data(
        {
            "access_token": "expired-token",
            "refresh_token": "revoked-refresh",
            "expires_at": time.time() - 60,
            "email": "operator@gmail.com",
            "scopes": GMAIL_SCOPES,
        }
    )
    with pytest.raises(GmailAuthError):
        asyncio.run(svc.send_email("rahul@example.com", "Hello", "Test body"))
    assert svc.get_status().connected is False


def test_gmail_task_requires_connection_recipient_and_explicit_approval_before_send(
    client: TestClient, tmp_path: Path
) -> None:
    sent_payloads: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://gmail.googleapis.com/gmail/v1/users/me/messages/send":
            import json as _json

            sent_payloads.append(_json.loads(request.content.decode()))
            return httpx.Response(
                200,
                json={"id": "msg-live-mock-99", "threadId": "thr-99", "labelIds": ["SENT"]},
            )
        return httpx.Response(404)

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    stub_gemini = _StubGeminiDraftClient(
        response_text='{"subject": "Meeting Postponed to 3 PM", "body": "Hi Rahul,\\n\\nPlease note that tomorrow\'s meeting has been postponed to 3 PM.\\n\\nBest regards.", "recipient_name": "Rahul"}'
    )
    gmail_svc = GmailService(
        settings=_make_settings(tmp_path),
        http_client=mock_http,
        gemini_provider=stub_gemini,
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: TaskOrchestrator(
        ai_router=AIProviderRouter(primary=_DummyAIProvider()),
        browser_engine=get_browser_engine(),
        excel_engine=get_excel_engine(),
        gmail_service=gmail_svc,
    )
    try:
        # 1. Disconnected Gmail pauses safely without asking for password
        t1 = client.post(
            "/api/tasks",
            json={
                "prompt": "Send an email to Rahul. Tomorrow's meeting is postponed to 3 PM.",
                "auto_run": True,
            },
        )
        assert t1.status_code == 201
        d1 = t1.json()
        assert d1["status"] == "paused"
        assert "Connect Gmail" in (d1["errorMessage"] or "")
        assert len(sent_payloads) == 0

        # 2. Connect Gmail via OAuth token store (no password), missing receiver email pauses
        gmail_svc._save_token_data(
            {
                "access_token": "valid-access",
                "refresh_token": "valid-refresh",
                "expires_at": time.time() + 3600,
                "email": "sender@gmail.com",
                "scopes": GMAIL_SCOPES,
            }
        )
        t2 = client.post(
            "/api/tasks",
            json={
                "prompt": "Send an email to Rahul. Tomorrow's meeting is postponed to 3 PM.",
                "auto_run": True,
            },
        )
        assert t2.status_code == 201
        d2 = t2.json()
        assert d2["status"] == "paused"
        assert "email address is missing" in (d2["errorMessage"] or "").lower()
        assert d2["structuredResults"]["records"][0]["to"] is None
        assert len(sent_payloads) == 0

        # 3. Provide receiver email -> Gemini generates preview -> awaiting_approval (NOT sent yet!)
        ans = client.post(
            f"/api/tasks/{d2['id']}/answers",
            json={"answers": {"to": "rahul@example.com"}},
        )
        assert ans.status_code == 200
        d3 = ans.json()
        assert d3["status"] == "awaiting_approval"
        assert d3["structuredResults"]["records"][0]["to"] == "rahul@example.com"
        assert d3["structuredResults"]["records"][0]["subject"] == "Meeting Postponed to 3 PM"
        assert "3 PM" in d3["structuredResults"]["records"][0]["body"]
        assert len(sent_payloads) == 0

        # 4. Edit subject/body in preview & click Approve & Send -> sends via mocked Gmail API
        send_resp = client.post(
            f"/api/tasks/{d2['id']}/answers",
            json={
                "answers": {
                    "to": "rahul@example.com",
                    "subject": "Meeting Moved to 3 PM",
                    "body": "Hi Rahul,\n\nTomorrow's meeting is postponed to 3 PM.\n\nThanks",
                    "approve_and_send": "true",
                }
            },
        )
        assert send_resp.status_code == 200
        d4 = send_resp.json()
        assert d4["status"] == "completed"
        assert len(sent_payloads) == 1
        assert d4["structuredResults"]["records"][0]["type"] == "gmail_sent"
        assert d4["structuredResults"]["records"][0]["message_id"] == "msg-live-mock-99"
        assert d4["verifications"][0]["status"] == "passed"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_gmail_rejects_missing_send_scope_in_callback_and_403_insufficient_scopes(
    client: TestClient, tmp_path: Path
) -> None:
    import asyncio

    def _handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://oauth2.googleapis.com/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "partial-token",
                    "refresh_token": "partial-refresh",
                    "expires_in": 3600,
                    "scope": "openid https://www.googleapis.com/auth/userinfo.email",
                },
            )
        if str(request.url) == "https://openidconnect.googleapis.com/v1/userinfo":
            return httpx.Response(200, json={"email": "operator@gmail.com"})
        if str(request.url) == "https://gmail.googleapis.com/gmail/v1/users/me/messages/send":
            return httpx.Response(
                403,
                json={
                    "error": {
                        "code": 403,
                        "message": "Request had insufficient authentication scopes.",
                        "status": "PERMISSION_DENIED",
                    }
                },
            )
        return httpx.Response(404)

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    stub_gemini = _StubGeminiDraftClient(
        response_text='{"subject": "Meeting Postponed to 3 PM", "body": "Hi Rahul,\\n\\nPlease note that tomorrow\'s meeting has been postponed to 3 PM.\\n\\nBest regards.", "recipient_name": "Rahul"}'
    )
    gmail_svc = GmailService(
        settings=_make_settings(tmp_path),
        http_client=mock_http,
        gemini_provider=stub_gemini,
    )
    fastapi_app.dependency_overrides[route_get_gmail_service] = lambda: gmail_svc
    try:
        conn = client.post("/api/integrations/gmail/connect")
        state = conn.json()["state"]
        cb = client.get(
            f"/api/integrations/gmail/callback?code=partial-code&state={state}",
            follow_redirects=False,
        )
        assert cb.status_code == 307
        assert "gmail=error" in cb.headers["location"]
        assert gmail_svc.get_status().connected is False

        # Legacy stored token missing gmail.send must report disconnected and require reauth
        gmail_svc._save_token_data(
            {
                "access_token": "legacy-token",
                "refresh_token": "legacy-refresh",
                "expires_at": time.time() + 3600,
                "email": "operator@gmail.com",
                "scopes": ["openid", "https://www.googleapis.com/auth/userinfo.email"],
            }
        )
        st = client.get("/api/integrations/gmail/status").json()
        assert st["connected"] is False
        assert "gmail.send" in (st["message"] or "")
        with pytest.raises(GmailAuthError, match="gmail.send"):
            asyncio.run(gmail_svc.send_email("rahul@example.com", "Hi", "Body"))

        # 403 insufficient scopes from Gmail API clears token and requires reauth
        gmail_svc._save_token_data(
            {
                "access_token": "revoked-scope-token",
                "refresh_token": "r",
                "expires_at": time.time() + 3600,
                "email": "operator@gmail.com",
                "scopes": GMAIL_SCOPES,
            }
        )
        with pytest.raises(GmailAuthError, match="403|gmail.send"):
            asyncio.run(gmail_svc.send_email("rahul@example.com", "Hi", "Body"))
        assert gmail_svc.get_status().connected is False
    finally:
        fastapi_app.dependency_overrides.pop(route_get_gmail_service, None)


def test_gmail_natural_language_recipient_ambiguity_subject_and_body(
    client: TestClient, tmp_path: Path
) -> None:
    prompt = "Send email to Hari that today's meeting is postponed to Monday."
    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(404)))
    stub_gemini = _StubGeminiDraftClient(
        response_text='{"subject": "Meeting Postponed", "body": "Hi Hari,\\n\\nToday\'s meeting has been postponed to Monday.\\n\\nBest regards.", "recipient_name": "Hari"}'
    )
    gmail_svc = GmailService(
        settings=_make_settings(tmp_path),
        http_client=mock_http,
        gemini_provider=stub_gemini,
    )
    gmail_svc._save_token_data(
        {
            "access_token": "valid-access",
            "refresh_token": "valid-refresh",
            "expires_at": time.time() + 3600,
            "email": "hariharan.sh2703@gmail.com",
            "scopes": GMAIL_SCOPES,
        }
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: TaskOrchestrator(
        ai_router=AIProviderRouter(primary=_DummyAIProvider()),
        browser_engine=get_browser_engine(),
        excel_engine=get_excel_engine(),
        gmail_service=gmail_svc,
    )
    try:
        # 1. Missing recipient pauses and never uses sender email as recipient
        resp = client.post("/api/tasks", json={"prompt": prompt, "auto_run": True})
        assert resp.status_code == 201
        data = resp.json()
        assert data["status"] == "paused"
        rec = data["structuredResults"]["records"][0]
        assert rec["to"] is None
        assert rec["sender"] == "hariharan.sh2703@gmail.com"

        # 2. User provides recipient -> Gemini generates Subject & Body -> awaiting_approval
        ans = client.post(
            f"/api/tasks/{data['id']}/answers",
            json={"answers": {"to": "hari.recipient@example.com"}},
        )
        assert ans.status_code == 200
        preview = ans.json()
        assert preview["status"] == "awaiting_approval"
        prec = preview["structuredResults"]["records"][0]
        assert prec["to"] == "hari.recipient@example.com"
        assert prec["sender"] == "hariharan.sh2703@gmail.com"
        assert prec["subject"] == "Meeting Postponed"
        assert prec["body"] == "Hi Hari,\n\nToday's meeting has been postponed to Monday.\n\nBest regards."
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_gmail_gemini_failure_surfaces_error_never_raw_prompt(
    client: TestClient, tmp_path: Path
) -> None:
    prompt = "Send email to Hari that today's meeting is postponed to Monday."
    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(404)))
    failing_gemini = _StubGeminiDraftClient(error=RuntimeError("429 rate limited"))
    gmail_svc = GmailService(
        settings=_make_settings(tmp_path),
        http_client=mock_http,
        gemini_provider=failing_gemini,
    )
    gmail_svc._save_token_data(
        {
            "access_token": "valid-access",
            "refresh_token": "valid-refresh",
            "expires_at": time.time() + 3600,
            "email": "hariharan.sh2703@gmail.com",
            "scopes": GMAIL_SCOPES,
        }
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: TaskOrchestrator(
        ai_router=AIProviderRouter(primary=_DummyAIProvider()),
        browser_engine=get_browser_engine(),
        excel_engine=get_excel_engine(),
        gmail_service=gmail_svc,
    )
    try:
        resp = client.post("/api/tasks", json={"prompt": prompt, "auto_run": True})
        assert resp.status_code == 201
        tid = resp.json()["id"]

        ans = client.post(
            f"/api/tasks/{tid}/answers",
            json={"answers": {"to": "hari.recipient@example.com"}},
        )
        assert ans.status_code == 200
        failed = ans.json()
        assert failed["status"] == "failed"
        assert "Gemini AI" in (failed["errorMessage"] or "")
        assert "retry" in (failed["errorMessage"] or "").lower()
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_gmail_production_redirect_uri_and_vercel_callback_redirect(
    client: TestClient, tmp_path: Path
) -> None:
    from urllib.parse import parse_qs, urlparse

    token_redirect_uris: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://oauth2.googleapis.com/token":
            body = request.content.decode("utf-8")
            parsed = parse_qs(body)
            token_redirect_uris.extend(parsed.get("redirect_uri", []))
            return httpx.Response(
                200,
                json={
                    "access_token": "prod-access",
                    "refresh_token": "prod-refresh",
                    "expires_in": 3600,
                    "scope": " ".join(GMAIL_SCOPES),
                },
            )
        if str(request.url) == "https://www.googleapis.com/oauth2/v2/userinfo":
            return httpx.Response(200, json={"email": "prod@example.com"})
        return httpx.Response(404)

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    # 1. Explicit production GOOGLE_OAUTH_REDIRECT_URI & GMAIL_FRONTEND_REDIRECT_URL
    prod_settings = _make_settings(tmp_path)
    prod_settings.google_oauth_redirect_uri = (
        "https://zoperator-backend.onrender.com/api/integrations/gmail/callback"
    )
    prod_settings.gmail_frontend_redirect_url = "https://zoperator.vercel.app"

    gmail_svc = GmailService(settings=prod_settings, http_client=mock_http)
    fastapi_app.dependency_overrides[route_get_gmail_service] = lambda: gmail_svc
    try:
        conn = client.post("/api/integrations/gmail/connect")
        assert conn.status_code == 200
        auth_url = conn.json()["auth_url"]
        qs = parse_qs(urlparse(auth_url).query)
        assert qs["redirect_uri"] == [
            "https://zoperator-backend.onrender.com/api/integrations/gmail/callback"
        ]

        cb = client.get(
            "/api/integrations/gmail/callback",
            params={"code": "code-1", "state": conn.json()["state"]},
            follow_redirects=False,
        )
        assert cb.status_code in (302, 307)
        assert cb.headers["location"].startswith("https://zoperator.vercel.app/?gmail=connected")
        assert token_redirect_uris == [
            "https://zoperator-backend.onrender.com/api/integrations/gmail/callback"
        ]
    finally:
        fastapi_app.dependency_overrides.pop(route_get_gmail_service, None)

    # 2. Localhost default settings on Render proxy headers + Vercel Origin still resolve production URLs
    token_redirect_uris.clear()
    fallback_settings = _make_settings(tmp_path / "fb")
    gmail_svc2 = GmailService(settings=fallback_settings, http_client=mock_http)
    fastapi_app.dependency_overrides[route_get_gmail_service] = lambda: gmail_svc2
    try:
        conn2 = client.post(
            "/api/integrations/gmail/connect",
            headers={
                "x-forwarded-proto": "https",
                "x-forwarded-host": "zoperator-backend.onrender.com",
                "origin": "https://zoperator.vercel.app",
            },
        )
        assert conn2.status_code == 200
        qs2 = parse_qs(urlparse(conn2.json()["auth_url"]).query)
        assert qs2["redirect_uri"] == [
            "https://zoperator-backend.onrender.com/api/integrations/gmail/callback"
        ]

        cb2 = client.get(
            "/api/integrations/gmail/callback",
            params={"code": "code-2", "state": conn2.json()["state"]},
            follow_redirects=False,
        )
        assert cb2.status_code in (302, 307)
        assert cb2.headers["location"].startswith("https://zoperator.vercel.app/?gmail=connected")
    finally:
        fastapi_app.dependency_overrides.pop(route_get_gmail_service, None)
