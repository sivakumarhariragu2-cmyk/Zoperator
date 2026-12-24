from __future__ import annotations

import asyncio
from pathlib import Path

from app.schemas.plan import PlannedStep
from app.services.browser_engine import PlaywrightBrowserEngine


SELF_HEALING_HTML = """<!doctype html>
<html>
<head><title>Universal Interaction Fixture</title></head>
<body>
  <form id="search-form" onsubmit="event.preventDefault(); document.getElementById('out').innerText = 'Searched: ' + document.getElementById('box').value;">
    <textarea id="box" role="combobox" aria-label="Search for Products, Brands and More" placeholder="Search for Products"></textarea>
    <button type="button" aria-label="Search for Products, Brands and More" onclick="document.getElementById('search-form').dispatchEvent(new Event('submit'))">Go</button>
  </form>
  <select id="cat-select" aria-label="Category">
    <option value="all">All</option>
    <option value="laptops">Laptops</option>
  </select>
  <button disabled aria-label="Save">Disabled Save</button>
  <button id="real-save" aria-label="Save" onclick="document.getElementById('out').innerText += ' | Saved';">Save</button>
  <div id="delayed-wrap"></div>
  <div id="out"></div>
  <div class="card"><h3>Alpha Laptop</h3><span class="price">₹45000</span></div>
  <div class="card"><h3>Beta Laptop</h3><span class="price">₹55000</span></div>
  <script>
    setTimeout(() => {
      document.getElementById('delayed-wrap').innerHTML = '<button id="delayed-btn" onclick="document.getElementById(\\'out\\').innerText += \\' | Delayed\\'">Load More</button>';
    }, 300);
  </script>
</body>
</html>
"""

HIDDEN_SUBMIT_HTML = """<!doctype html>
<html>
<body>
  <form onsubmit="event.preventDefault(); document.getElementById('res').innerText = 'Submitted: ' + document.querySelector('[role=searchbox]').value;">
    <input type="text" role="searchbox" aria-label="Search site" onkeydown="if(event.key==='Enter'){event.preventDefault(); document.getElementById('res').innerText='Submitted: '+this.value;}" />
  </form>
  <div id="res"></div>
</body>
</html>
"""


def test_adaptive_self_healing_type_click_select_scroll_extract(tmp_path: Path):
    html_file = tmp_path / "self_heal.html"
    html_file.write_text(SELF_HEALING_HTML, encoding="utf-8")
    url = html_file.as_uri()

    async def _case():
        engine = PlaywrightBrowserEngine(headless=True)
        await engine.start()
        try:
            s = await engine.create_session(headless=True)
            await engine.execute_step(
                s.id,
                PlannedStep(step_number=1, action_type="navigate", target_description=url, expected_outcome="Loaded", verification_criteria="Loaded"),
            )
            # input[name='q'] must self-heal to textarea[role='combobox'] via intent tokens
            await engine.execute_step(
                s.id,
                PlannedStep(step_number=2, action_type="type", target_description="input[name='q']", input_value="laptops", expected_outcome="Typed", verification_criteria="Typed"),
            )
            # button[type='submit'] must self-heal to Search button
            await engine.execute_step(
                s.id,
                PlannedStep(step_number=3, action_type="click", target_description="button[type='submit']", expected_outcome="Searched", verification_criteria="Searched"),
            )
            # Disabled Save button must be skipped in favor of enabled Save button
            await engine.execute_step(
                s.id,
                PlannedStep(step_number=4, action_type="click", target_description="Save", expected_outcome="Saved", verification_criteria="Saved"),
            )
            # Delayed button rendered after 300ms
            await engine.execute_step(
                s.id,
                PlannedStep(step_number=5, action_type="click", target_description="Load More", expected_outcome="Clicked", verification_criteria="Clicked"),
            )
            # Select + Scroll + Extract
            await engine.execute_step(
                s.id,
                PlannedStep(step_number=6, action_type="select", target_description="#cat-select", input_value="laptops", expected_outcome="Selected", verification_criteria="Selected"),
            )
            await engine.execute_step(
                s.id,
                PlannedStep(step_number=7, action_type="scroll", target_description="page", expected_outcome="Scrolled", verification_criteria="Scrolled"),
            )
            ext = await engine.execute_step(
                s.id,
                PlannedStep(step_number=8, action_type="extract", target_description=".card", expected_outcome="Extracted", verification_criteria="Extracted"),
                instruction="Extract 2 laptops",
            )
            out_txt = await engine._run_pw(s.page.locator("#out").inner_text())
            return out_txt, ext.extracted_data
        finally:
            await engine.close_all()

    out_txt, extracted = asyncio.run(_case())
    assert "Searched: laptops" in out_txt
    assert "Saved" in out_txt
    assert "Delayed" in out_txt
    assert len(extracted) == 2


def test_hidden_submit_falls_back_to_enter_on_searchbox(tmp_path: Path):
    html_file = tmp_path / "hidden_submit.html"
    html_file.write_text(HIDDEN_SUBMIT_HTML, encoding="utf-8")
    url = html_file.as_uri()

    async def _case():
        engine = PlaywrightBrowserEngine(headless=True)
        await engine.start()
        try:
            s = await engine.create_session(headless=True)
            await engine.execute_step(
                s.id,
                PlannedStep(step_number=1, action_type="navigate", target_description=url, expected_outcome="Loaded", verification_criteria="Loaded"),
            )
            await engine.execute_step(
                s.id,
                PlannedStep(step_number=2, action_type="type", target_description="Search site", input_value="headphones", expected_outcome="Typed", verification_criteria="Typed"),
            )
            await engine.execute_step(
                s.id,
                PlannedStep(step_number=3, action_type="click", target_description="button[type='submit']", expected_outcome="Submitted", verification_criteria="Submitted"),
                approved=True,
            )
            return await engine._run_pw(s.page.locator("#res").inner_text())
        finally:
            await engine.close_all()

    assert asyncio.run(_case()) == "Submitted: headphones"


OVERLAY_HTML = """<!doctype html>
<html>
<head>
<style>
  .modal-backdrop { position: fixed; inset: 0; background: rgba(0,0,0,0.5); z-index: 999; display: flex; align-items: center; justify-content: center; }
  .modal-card { background: #fff; padding: 20px; }
</style>
</head>
<body>
  <form onsubmit="event.preventDefault(); document.getElementById('out').innerText = 'Searched: ' + document.getElementById('q').value;">
    <input id="q" name="q" type="text" />
    <button type="submit">Search</button>
  </form>
  <div id="out"></div>
  <div id="login-modal" class="modal-backdrop">
    <div class="modal-card">
      <span role="button" onclick="document.getElementById('login-modal').remove()">✕</span>
      <div>Login to continue</div>
    </div>
  </div>
</body>
</html>
"""


def test_blocking_overlay_is_dismissed_verified_and_click_retried(tmp_path: Path):
    html_file = tmp_path / "overlay.html"
    html_file.write_text(OVERLAY_HTML, encoding="utf-8")
    url = html_file.as_uri()

    async def _case():
        engine = PlaywrightBrowserEngine(headless=True, action_timeout_ms=2500)
        await engine.start()
        try:
            s = await engine.create_session(headless=True)
            await engine.execute_step(
                s.id,
                PlannedStep(step_number=1, action_type="navigate", target_description=url, expected_outcome="Loaded", verification_criteria="Loaded"),
            )
            await engine.execute_step(
                s.id,
                PlannedStep(step_number=2, action_type="type", target_description="input[name='q']", input_value="oppo a78 case", expected_outcome="Typed", verification_criteria="Typed"),
            )
            await engine.execute_step(
                s.id,
                PlannedStep(step_number=3, action_type="click", target_description="button[type='submit']", expected_outcome="Searched", verification_criteria="Searched"),
                approved=True,
            )
            out_txt = await engine._run_pw(s.page.locator("#out").inner_text())
            modal_count = await engine._run_pw(s.page.locator("#login-modal").count())
            return out_txt, modal_count
        finally:
            await engine.close_all()

    out_txt, modal_count = asyncio.run(_case())
    assert out_txt == "Searched: oppo a78 case"
    assert modal_count == 0


def test_adaptive_recovery_records_timeline_notes_and_respects_captcha_guard(
    tmp_path: Path,
) -> None:
    """
    Verify Adaptive Workflow Intelligence:
    1. Heals a stale selector via semantic/DOM fallback and records recovery_notes.
    2. Stops safely on CAPTCHA / human-verification gates without bypassing.
    """
    healed_html = tmp_path / "changed_dom.html"
    healed_html.write_text(
        """<!doctype html><html><body>
        <label for="new-search">Search products</label>
        <input id="new-search" placeholder="Search products" type="search" />
        <button id="new-go" type="button" onclick="document.getElementById('res').textContent = document.getElementById('new-search').value">Go</button>
        <div id="res"></div>
        </body></html>""",
        encoding="utf-8",
    )

    captcha_html = tmp_path / "captcha.html"
    captcha_html.write_text(
        """<!doctype html><html><body>
        <div class="g-recaptcha"></div>
        <p>Please verify you are human to continue.</p>
        </body></html>""",
        encoding="utf-8",
    )

    async def _case():
        engine = PlaywrightBrowserEngine(headless=True)
        try:
            s = await engine.create_session(headless=True, label="adaptive-mvp")
            await engine.execute_step(
                s.id,
                PlannedStep(
                    step_number=1,
                    action_type="navigate",
                    target_description=healed_html.as_uri(),
                    expected_outcome="Loaded",
                    verification_criteria="Loaded",
                ),
            )
            # Stale selector fails directly, heals via semantic label/placeholder/role fallback
            type_res = await engine.execute_step(
                s.id,
                PlannedStep(
                    step_number=2,
                    action_type="type",
                    target_description="Search products",
                    input_value="laptop",
                    expected_outcome="Typed",
                    verification_criteria="Typed",
                ),
            )
            assert type_res.status == "completed"
            assert type_res.recovery_notes, "Expected recovery_notes to record fallback strategy"

            # CAPTCHA page must stop safely without bypass
            await engine.execute_step(
                s.id,
                PlannedStep(
                    step_number=3,
                    action_type="navigate",
                    target_description=captcha_html.as_uri(),
                    expected_outcome="Loaded",
                    verification_criteria="Loaded",
                ),
            )
            import pytest
            from app.services.browser_engine import BrowserActionError

            with pytest.raises(BrowserActionError, match="CAPTCHA|human"):
                await engine.execute_step(
                    s.id,
                    PlannedStep(
                        step_number=4,
                        action_type="click",
                        target_description="#missing-btn",
                        expected_outcome="Click",
                        verification_criteria="Clicked",
                    ),
                )
        finally:
            await engine.close_all()

    asyncio.run(_case())
