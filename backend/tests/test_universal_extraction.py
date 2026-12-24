import asyncio
from pathlib import Path

import pytest

from app.schemas.plan import PlannedStep
from app.services.browser_engine import BrowserActionError, PlaywrightBrowserEngine

# Local HTML 1: Product search-result cards (mimics a/h2/span inversion + missing price on card 2)
SEARCH_CARDS_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Search Results</title></head>
<body>
  <div class="s-main-slot">
    <div data-component-type="s-search-result">
      <a href="/dp/1"><h2><span>Laptop Alpha 14</span></h2></a>
      <span class="a-price"><span class="a-offscreen">₹54,990</span></span>
    </div>
    <div data-component-type="s-search-result">
      <a href="/dp/2"><h2><span>Laptop Beta 15 (Out of Stock)</span></h2></a>
      <!-- Deliberately missing price: must NOT steal Card 3's price -->
    </div>
    <div data-component-type="s-search-result">
      <a href="/dp/3"><h2><span>Laptop Gamma Pro</span></h2></a>
      <span class="a-price"><span class="a-offscreen">₹89,500</span></span>
    </div>
    <div data-component-type="s-search-result">
      <a href="/dp/4"><h2><span>Laptop Delta Air</span></h2></a>
      <span class="a-price"><span class="a-offscreen">₹62,000</span></span>
    </div>
    <div data-component-type="s-search-result">
      <a href="/dp/5"><h2><span>Laptop Epsilon Ultra</span></h2></a>
      <span class="a-price"><span class="a-offscreen">₹1,12,000</span></span>
    </div>
    <div data-component-type="s-search-result">
      <a href="/dp/6"><h2><span>Laptop Zeta 6th</span></h2></a>
      <span class="a-price"><span class="a-offscreen">₹45,000</span></span>
    </div>
  </div>
</body>
</html>
"""

# Local HTML 2: Generic Article + Table + Form + Dynamic Content
MULTI_LAYOUT_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Universal Layout Fixture</title></head>
<body>
  <article>
    <h1>Autonomous Web Architecture</h1>
    <p class="lead">Universal DOM inspection avoids brittle site-specific selectors.</p>
  </article>

  <table id="metrics-table">
    <thead>
      <tr><th>Provider</th><th>Model</th><th>Status</th></tr>
    </thead>
    <tbody>
      <tr><td>Gemini</td><td>gemini-3.5-flash-lite</td><td>Active</td></tr>
      <tr><td>Groq</td><td></td><td>Standby</td></tr>
    </tbody>
  </table>

  <form>
    <input id="user-query" name="search_term" placeholder="Search catalog" type="text" />
    <button id="go-btn" type="button" onclick="document.getElementById('form-out').textContent = document.getElementById('user-query').value;">
      Filter Results
    </button>
    <div id="form-out">Empty</div>
  </form>

  <div id="dynamic-slot"></div>
  <script>
    setTimeout(() => {
      const el = document.createElement('div');
      el.id = 'async-banner';
      el.textContent = 'Loaded Dynamically';
      document.getElementById('dynamic-slot').appendChild(el);
    }, 250);
  </script>
</body>
</html>
"""


def test_universal_card_extraction_pairs_fields_and_handles_missing_prices(
    tmp_path: Path,
) -> None:
    html_file = tmp_path / "search_cards.html"
    html_file.write_text(SEARCH_CARDS_HTML, encoding="utf-8")

    async def _run() -> None:
        engine = PlaywrightBrowserEngine(headless=True)
        try:
            sess = await engine.create_session()
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=1,
                    action_type="navigate",
                    target_description=html_file.as_uri(),
                    expected_outcome="Loaded",
                    verification_criteria="Loaded",
                ),
            )

            # 1. Paired card extraction returns first 5 valid products in order, with missing price = None
            card_res = await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=2,
                    action_type="extract",
                    target_description="div[data-component-type='s-search-result']",
                    expected_outcome="First 5 paired product records",
                    verification_criteria="5 records with aligned prices",
                ),
            )
            items = card_res.extracted_data or []
            assert len(items) == 5
            assert items[0]["title"] == "Laptop Alpha 14"
            assert items[0]["price"] == "₹54,990"
            assert items[1]["title"] == "Laptop Beta 15 (Out of Stock)"
            assert items[1]["price"] is None  # Must NOT steal Card 3's price
            assert items[2]["title"] == "Laptop Gamma Pro"
            assert items[2]["price"] == "₹89,500"
            assert items[4]["title"] == "Laptop Epsilon Ultra"

            # 2. Self-healing: broken `h2 a span` selector heals to `a h2 span`
            healed_res = await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=3,
                    action_type="extract",
                    target_description="div.s-main-slot div[data-component-type='s-search-result'] h2 a span",
                    expected_outcome="Self-healed title extraction",
                    verification_criteria="5 titles extracted",
                ),
            )
            assert healed_res.extracted_data is not None
            assert healed_res.extracted_data[:3] == [
                "Laptop Alpha 14",
                "Laptop Beta 15 (Out of Stock)",
                "Laptop Gamma Pro",
            ]
        finally:
            await engine.close_all()

    asyncio.run(_run())


def test_universal_article_table_form_and_dynamic_content(tmp_path: Path) -> None:
    html_file = tmp_path / "multi_layout.html"
    html_file.write_text(MULTI_LAYOUT_HTML, encoding="utf-8")

    async def _run() -> None:
        engine = PlaywrightBrowserEngine(headless=True, action_timeout_ms=4000)
        try:
            sess = await engine.create_session()
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=1,
                    action_type="navigate",
                    target_description=html_file.as_uri(),
                    expected_outcome="Loaded",
                    verification_criteria="Loaded",
                ),
            )

            # Inspect DOM summary universally
            summary = await engine.inspect_page_dom(sess.id)
            assert len(summary["headings"]) >= 1
            assert len(summary["tables"]) == 1
            assert len(summary["inputs"]) == 1

            # Article extraction
            art = await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=2,
                    action_type="extract",
                    target_description="article p.lead",
                    expected_outcome="Article lead extracted",
                    verification_criteria="Lead text present",
                ),
            )
            assert art.extracted_data == [
                "Universal DOM inspection avoids brittle site-specific selectors."
            ]

            # Table extraction (preserves empty cell as None)
            tbl = await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=3,
                    action_type="extract",
                    target_description="#metrics-table",
                    expected_outcome="Table rows extracted",
                    verification_criteria="2 rows extracted",
                ),
            )
            assert tbl.extracted_data == [
                {"Provider": "Gemini", "Model": "gemini-3.5-flash-lite", "Status": "Active"},
                {"Provider": "Groq", "Model": None, "Status": "Standby"},
            ]

            # Adaptive form interaction via placeholder/button text
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=4,
                    action_type="type",
                    target_description="Search catalog",
                    input_value="universal-test",
                    expected_outcome="Typed query",
                    verification_criteria="Typed",
                ),
            )
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=5,
                    action_type="click",
                    target_description="Filter Results",
                    expected_outcome="Form updated",
                    verification_criteria="Updated",
                ),
            )
            form_out = await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=6,
                    action_type="extract",
                    target_description="#form-out",
                    expected_outcome="Output matches",
                    verification_criteria="Matches universal-test",
                ),
            )
            assert form_out.extracted_data == ["universal-test"]

            # Dynamic async content (waits for element, then extracts)
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=7,
                    action_type="wait",
                    target_description="500ms",
                    expected_outcome="Dynamic element rendered",
                    verification_criteria="Rendered",
                ),
            )
            dyn = await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=8,
                    action_type="extract",
                    target_description="#async-banner",
                    expected_outcome="Dynamic banner extracted",
                    verification_criteria="Text matches",
                ),
            )
            assert dyn.extracted_data == ["Loaded Dynamically"]

            # Non-existent target still fails honestly
            with pytest.raises(BrowserActionError):
                await engine.execute_step(
                    sess.id,
                    PlannedStep(
                        step_number=9,
                        action_type="extract",
                        target_description="#definitely-missing-selector",
                        expected_outcome="Fail",
                        verification_criteria="Fail",
                    ),
                )
        finally:
            await engine.close_all()

    asyncio.run(_run())


NESTED_IMAGE_LINK_CARDS_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Nested Card Fixture</title></head>
<body>
  <section class="grid">
    <div class="card-item">
      <a class="thumb" href="/item/1"><img alt="Thumbnail 1" src="data:," /></a>
      <div class="body">
        <a href="/item/1"><h2><span>Nested Card One</span></h2></a>
        <div class="price-box"><span>$199.00</span></div>
      </div>
    </div>
    <div class="card-item">
      <a class="thumb" href="/item/2"><img alt="Thumbnail 2" src="data:," /></a>
      <div class="body">
        <h2>Nested Card Two (No Price)</h2>
      </div>
    </div>
    <div class="card-item">
      <div class="body">
        <h3>Nested Card Three (No Link)</h3>
        <span data-price="$49.50">$49.50</span>
      </div>
    </div>
  </section>
</body>
</html>
"""


def test_nested_dom_cards_with_empty_image_links_and_missing_fields(
    tmp_path: Path,
) -> None:
    """Regression: empty <a><img/></a> before heading must not skip card, and missing fields stay None."""
    html_file = tmp_path / "nested_cards.html"
    html_file.write_text(NESTED_IMAGE_LINK_CARDS_HTML, encoding="utf-8")

    async def _run() -> None:
        engine = PlaywrightBrowserEngine(headless=True)
        try:
            sess = await engine.create_session()
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=1,
                    action_type="navigate",
                    target_description=html_file.as_uri(),
                    expected_outcome="Loaded",
                    verification_criteria="Loaded",
                ),
            )
            res = await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=2,
                    action_type="extract",
                    target_description=".card-item",
                    expected_outcome="3 structured card records",
                    verification_criteria="Fields paired per card",
                ),
            )
            items = res.extracted_data or []
            assert len(items) == 3
            assert items[0]["title"] == "Nested Card One"
            assert items[0]["price"] == "$199.00"
            assert items[0]["url"].endswith("/item/1")

            assert items[1]["title"] == "Nested Card Two (No Price)"
            assert items[1]["price"] is None
            assert items[1]["url"].endswith("/item/2")

            assert items[2]["title"] == "Nested Card Three (No Link)"
            assert items[2]["price"] == "$49.50"
            assert items[2]["url"] is None
        finally:
            await engine.close_all()

    asyncio.run(_run())
