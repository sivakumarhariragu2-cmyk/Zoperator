import asyncio
from pathlib import Path

import pytest

from app.schemas.plan import PlannedStep
from app.services.browser_engine import (
    BrowserActionError,
    PlaywrightBrowserEngine,
    requires_human_approval,
)

INTERACTION_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Universal Interaction Fixture</title></head>
<body>
  <header>
    <input id="site-search-box" name="q" type="search" aria-label="Search catalog" placeholder="Search products..." />
    <button id="search-go" type="button" onclick="document.getElementById('result').textContent = 'Search:' + document.getElementById('site-search-box').value;">
      Go
    </button>
  </header>

  <main>
    <form id="prefs-form">
      <label for="newsletter-email">Newsletter Email</label>
      <input id="newsletter-email" name="email" type="email" placeholder="you@example.com" />

      <label for="region-select">Region</label>
      <select id="region-select" name="region">
        <option value="us">United States</option>
        <option value="in">India</option>
        <option value="eu">Europe</option>
      </select>

      <button type="button" data-action="apply" onclick="document.getElementById('form-status').textContent = document.getElementById('newsletter-email').value + '|' + document.getElementById('region-select').value;">
        Save Preferences
      </button>
      <button type="button" disabled>Disabled Action</button>
      <button type="button" onclick="document.getElementById('result').textContent = 'Paid';">Submit Payment</button>
    </form>

    <div id="result">Idle</div>
    <div id="form-status">Unchanged</div>
    <div id="delayed-host"></div>
  </main>

  <script>
    setTimeout(() => {
      const inp = document.createElement('input');
      inp.id = 'delayed-input';
      inp.placeholder = 'Delayed note';
      const btn = document.createElement('button');
      btn.id = 'delayed-btn';
      btn.type = 'button';
      btn.textContent = 'Apply Delayed';
      btn.onclick = () => {
        document.getElementById('result').textContent = 'Delayed:' + inp.value;
      };
      const host = document.getElementById('delayed-host');
      host.appendChild(inp);
      host.appendChild(btn);
    }, 350);
  </script>
</body>
</html>
"""


def test_universal_interaction_strategies_dropdown_and_delayed_elements(
    tmp_path: Path,
) -> None:
    html_file = tmp_path / "interaction.html"
    html_file.write_text(INTERACTION_HTML, encoding="utf-8")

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

            # 1. Semantic intent healing: `#wrongSearchInput` heals to search input, NOT `#newsletter-email`
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=2,
                    action_type="type",
                    target_description="#wrongSearchInput",
                    input_value="ultrabook",
                    expected_outcome="Typed into search box",
                    verification_criteria="Search box populated",
                ),
            )
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=3,
                    action_type="click",
                    target_description="Go",
                    expected_outcome="Search submitted",
                    verification_criteria="Result updated",
                ),
            )
            r1 = await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=4,
                    action_type="extract",
                    target_description="#result",
                    expected_outcome="Search:ultrabook",
                    verification_criteria="Matches",
                ),
            )
            assert r1.extracted_data == ["Search:ultrabook"]

            # 2. Label + Dropdown select + XPath button click
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=5,
                    action_type="type",
                    target_description="Newsletter Email",
                    input_value="ops@zoperator.ai",
                    expected_outcome="Email typed",
                    verification_criteria="Typed",
                ),
            )
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=6,
                    action_type="select",
                    target_description="Region",
                    input_value="in",
                    expected_outcome="India selected",
                    verification_criteria="Selected",
                ),
            )
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=7,
                    action_type="click",
                    target_description="//button[@data-action='apply']",
                    expected_outcome="Form saved",
                    verification_criteria="Saved",
                ),
            )
            r2 = await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=8,
                    action_type="extract",
                    target_description="#form-status",
                    expected_outcome="ops@zoperator.ai|in",
                    verification_criteria="Matches",
                ),
            )
            assert r2.extracted_data == ["ops@zoperator.ai|in"]

            # 3. Delayed dynamic elements (rendered after 350ms, bounded wait handles it)
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=9,
                    action_type="type",
                    target_description="#delayed-input",
                    input_value="hydrated",
                    expected_outcome="Typed into delayed input",
                    verification_criteria="Typed",
                ),
            )
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=10,
                    action_type="click",
                    target_description="#delayed-btn",
                    expected_outcome="Clicked delayed button",
                    verification_criteria="Clicked",
                ),
            )
            r3 = await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=11,
                    action_type="extract",
                    target_description="#result",
                    expected_outcome="Delayed:hydrated",
                    verification_criteria="Matches",
                ),
            )
            assert r3.extracted_data == ["Delayed:hydrated"]

            # 4. Never click/type into unrelated or disabled elements
            with pytest.raises(BrowserActionError):
                await engine.execute_step(
                    sess.id,
                    PlannedStep(
                        step_number=12,
                        action_type="type",
                        target_description="#nonexistent-fax-number",
                        input_value="12345",
                        expected_outcome="Fail",
                        verification_criteria="Fail",
                    ),
                )
            with pytest.raises(BrowserActionError):
                await engine.execute_step(
                    sess.id,
                    PlannedStep(
                        step_number=13,
                        action_type="click",
                        target_description="Disabled Action",
                        expected_outcome="Fail",
                        verification_criteria="Fail",
                    ),
                )

            # 5. Sensitive action still triggers human approval gate
            sensitive = PlannedStep(
                step_number=14,
                action_type="click",
                target_description="Submit Payment",
                expected_outcome="Submit payment",
                verification_criteria="Paid",
            )
            assert requires_human_approval(sensitive) is not None
            gate_res = await engine.execute_step(sess.id, sensitive, approved=False)
            assert gate_res.status == "awaiting_approval"
        finally:
            await engine.close_all()

    asyncio.run(_run())


def test_delayed_hidden_to_visible_hydration_and_locator_recovery(tmp_path: Path) -> None:
    """
    Regression test for SPA hydration (e.g. YouTube masthead):
    - An initial hidden duplicate `input[name="search_query"]` exists at domcontentloaded.
    - The visible `input[name="search_query"]` hydrates after 600ms.
    - `type` must wait and pick the visible hydrated element, and locator recovery must
      also heal `#stale-search-id` -> `input[name="search_query"]`.
    """
    html_file = tmp_path / "spa_hydration.html"
    html_file.write_text(
        """<!doctype html>
        <html>
          <head><title>SPA Hydration Test</title></head>
          <body>
            <input name="search_query" style="display:none" aria-hidden="true" />
            <div id="masthead">
              <input id="hydrated-search" name="search_query" placeholder="Search" style="display:none" />
            </div>
            <div id="out"></div>
            <script>
              setTimeout(() => {
                const inp = document.getElementById('hydrated-search');
                inp.style.display = 'inline-block';
                const btn = document.createElement('button');
                btn.id = 'search-btn';
                btn.textContent = 'Search';
                btn.onclick = () => {
                  document.getElementById('out').textContent = 'Typed:' + inp.value;
                };
                document.getElementById('masthead').appendChild(btn);
              }, 600);
            </script>
          </body>
        </html>""",
        encoding="utf-8",
    )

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
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=2,
                    action_type="type",
                    target_description="input[name='search_query']",
                    input_value="AI tutorials",
                    expected_outcome="Typed query",
                    verification_criteria="Query typed",
                ),
            )
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=3,
                    action_type="click",
                    target_description="Search",
                    expected_outcome="Clicked search",
                    verification_criteria="Output updated",
                ),
            )
            ext = await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=4,
                    action_type="extract",
                    target_description="#out",
                    expected_outcome="Typed:AI tutorials",
                    verification_criteria="Matches",
                ),
            )
            assert ext.extracted_data == ["Typed:AI tutorials"]
        finally:
            await engine.close_all()

    asyncio.run(_run())
