from __future__ import annotations

import asyncio
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional

from app.schemas.plan import PlannedStep
from app.services.browser_engine import PlaywrightBrowserEngine
from app.services.stagehand_layer import StagehandAssistant, resolve_dom_product_urls


class _StubStagehandAssistant(StagehandAssistant):
    def __init__(self, selector: Optional[str] = None, items: Optional[List[Dict[str, Any]]] = None) -> None:
        super().__init__(enabled=True)
        self._selector = selector
        self._items = items or []
        self.discover_called = False
        self.extract_called = False

    def is_available(self) -> bool:
        return True

    async def discover_selector(
        self,
        url: str,
        target_description: str,
        action_type: str = "click",
        headless: bool = True,
        cdp_url: Optional[str] = None,
    ) -> Optional[str]:
        self.discover_called = True
        self.last_cdp_url = cdp_url
        return self._selector

    async def intelligent_extract(
        self,
        url: str,
        instruction: str,
        headless: bool = True,
        cdp_url: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        self.extract_called = True
        self.last_cdp_url = cdp_url
        return self._items


def test_stagehand_disabled_fallback_is_safe():
    assistant = StagehandAssistant(enabled=False)
    assert assistant.is_available() is False


def test_playwright_uses_stagehand_fallback_on_http_when_locator_and_extract_fail(tmp_path: Path):
    html = """<!doctype html>
<html>
<body>
  <button id="opaque-action-99" onclick="document.getElementById('msg').innerText='Triggered'">Go</button>
  <div id="msg"></div>
</body>
</html>"""
    (tmp_path / "page.html").write_text(html, encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(tmp_path)))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/page.html"

    stub = _StubStagehandAssistant(
        selector="#opaque-action-99",
        items=[{"title": "Stagehand Item", "price": "₹299", "url": url}],
    )

    async def _case():
        engine = PlaywrightBrowserEngine(headless=True, stagehand_assistant=stub)
        await engine.start()
        try:
            s = await engine.create_session(headless=True)
            await engine.execute_step(
                s.id,
                PlannedStep(step_number=1, action_type="navigate", target_description=url, expected_outcome="Loaded", verification_criteria="Loaded"),
            )
            # Non-matching target forces adaptive locator to fall back to Stagehand discover_selector
            await engine.execute_step(
                s.id,
                PlannedStep(step_number=2, action_type="click", target_description="completely_unmatched_target", expected_outcome="Clicked", verification_criteria="Clicked"),
            )
            msg = await engine._run_pw(s.page.locator("#msg").inner_text())

            # Non-matching extract selector forces fallback to Stagehand intelligent_extract
            ext = await engine.execute_step(
                s.id,
                PlannedStep(step_number=3, action_type="extract", target_description=".nonexistent-card", expected_outcome="Extracted", verification_criteria="Extracted"),
                instruction="Extract 1 item",
            )
            return msg, ext.extracted_data
        finally:
            await engine.close_all()
            server.shutdown()
            server.server_close()

    msg, extracted = asyncio.run(_case())
    assert stub.discover_called is True
    assert stub.extract_called is True
    assert msg == "Triggered"
    assert len(extracted) == 1
    assert extracted[0]["title"] == "Stagehand Item"


def test_resolve_dom_product_urls_preserves_pairing_and_never_fabricates():
    class _FakePage:
        async def evaluate(self, _script: str):
            return [
                {
                    "href": "/oppo-a78-case-alpha/p/itm111",
                    "anchorText": "Alpha Back Cover",
                    "cardText": "Alpha Back Cover ₹199",
                },
                {
                    "href": "/oppo-a78-case-beta/p/itm222",
                    "anchorText": "Beta Flip Cover",
                    "cardText": "Beta Flip Cover ₹299",
                },
            ]

    items = [
        {"title": "Alpha Back Cover", "price": "₹199", "url": "6458"},
        {"title": "Beta Flip Cover", "price": "₹299", "url": None},
        {"title": "Unlisted Ghost Case", "price": "₹999", "url": "9999"},
    ]
    resolved = asyncio.run(
        resolve_dom_product_urls(
            _FakePage(),
            items,
            "https://www.flipkart.com/search?q=oppo",
        )
    )
    assert resolved[0]["url"] == "https://www.flipkart.com/oppo-a78-case-alpha/p/itm111"
    assert resolved[1]["url"] == "https://www.flipkart.com/oppo-a78-case-beta/p/itm222"
    assert resolved[2]["url"] is None
