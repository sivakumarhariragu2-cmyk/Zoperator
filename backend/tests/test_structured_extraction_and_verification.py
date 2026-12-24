import asyncio
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi.testclient import TestClient

from app.api.routes.tasks import get_task_orchestrator
from app.main import app as fastapi_app
from app.schemas.plan import PlannedStep, TaskExecutionPlan
from app.services.ai_router import AIProviderRouter, BaseAIProvider
from app.services.browser_engine import PlaywrightBrowserEngine, get_browser_engine
from app.services.dom_intelligence import deduplicate_records, extract_structured_universal
from app.services.task_orchestrator import TaskOrchestrator

PRODUCTS_6_HTML = """<!doctype html>
<html><head><title>Products</title></head><body>
  <div class="results">
    <div class="prod-card">
      <a href="/p/1"><h2><span>Laptop One</span></h2></a>
      <span class="price">₹39,000</span>
      <p class="desc">8GB RAM, 512GB SSD</p>
    </div>
    <div class="prod-card">
      <a href="/p/2"><h2><span>Laptop Two (Missing Price)</span></h2></a>
    </div>
    <div class="prod-card">
      <a href="/p/1"><h2><span>Laptop One</span></h2></a>
      <span class="price">₹39,000</span>
    </div>
    <div class="prod-card">
      <a href="/p/3"><h2><span>Laptop Three</span></h2></a>
      <span class="price">₹52,990</span>
    </div>
    <div class="prod-card">
      <h2><span>Laptop Four (No URL)</span></h2>
      <span class="price">₹61,000</span>
    </div>
    <div class="prod-card">
      <a href="/p/5"><h2><span>Laptop Five</span></h2></a>
      <span class="price">₹74,500</span>
    </div>
  </div>
</body></html>
"""

ARTICLES_HTML = """<!doctype html>
<html><head><title>Tech News</title></head><body>
  <article class="story">
    <h2><a href="https://news.local/1">First Autonomous Browser Release</a></h2>
    <p class="summary">Details on deterministic verification.</p>
  </article>
  <article class="story">
    <h2><a href="https://news.local/2">Second Article Headline</a></h2>
    <p class="summary">Summary of second story.</p>
  </article>
</body></html>
"""

TABLE_HTML = """<!doctype html>
<html><head><title>Dataset</title></head><body>
  <table id="data-tbl">
    <thead><tr><th>City</th><th>Temp</th></tr></thead>
    <tbody>
      <tr><td>Bengaluru</td><td>26C</td></tr>
      <tr><td>Delhi</td><td>18C</td></tr>
    </tbody>
  </table>
</body></html>
"""


class _StubPlanner(BaseAIProvider):
    provider_name = "gemini"

    def __init__(self, plan: TaskExecutionPlan) -> None:
        self._plan = plan

    async def generate_plan(
        self, instruction: str, context: Optional[Dict[str, Any]] = None
    ) -> TaskExecutionPlan:
        return self._plan


def _override_orchestrator(plan: TaskExecutionPlan) -> None:
    router = AIProviderRouter(primary=_StubPlanner(plan))
    orch = TaskOrchestrator(ai_router=router, browser_engine=get_browser_engine())
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch


def test_structured_product_extraction_dedup_missing_fields_and_pairing(
    tmp_path: Path,
) -> None:
    f = tmp_path / "products.html"
    f.write_text(PRODUCTS_6_HTML, encoding="utf-8")

    async def _run() -> None:
        engine = PlaywrightBrowserEngine(headless=True)
        try:
            sess = await engine.create_session()
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=1,
                    action_type="navigate",
                    target_description=f.as_uri(),
                    expected_outcome="Loaded",
                    verification_criteria="Loaded",
                ),
            )
            res = await extract_structured_universal(
                sess.page,
                ".prod-card",
                instruction="Extract the first 5 product names and prices",
            )
            assert res.type == "product"
            assert res.requested_count == 5
            assert res.total_extracted == 5
            assert len(res.records) == 5

            # Duplicate Laptop One was rejected; Laptop Two has price=None; Laptop Three has ₹52,990
            titles = [r["title"] for r in res.records]
            assert titles == [
                "Laptop One",
                "Laptop Two (Missing Price)",
                "Laptop Three",
                "Laptop Four (No URL)",
                "Laptop Five",
            ]
            assert res.records[0]["price"] == "39000"
            assert res.records[0]["currency"] == "INR"
            assert res.records[0]["description"] == "8GB RAM, 512GB SSD"
            assert res.records[1]["price"] is None
            assert res.records[2]["price"] == "52990"
            assert res.records[3]["url"] is None
            assert len(res.warnings) >= 2
        finally:
            await engine.close_all()

    asyncio.run(_run())


def test_structured_articles_and_table_and_deduplicate_helper(tmp_path: Path) -> None:
    art_f = tmp_path / "articles.html"
    art_f.write_text(ARTICLES_HTML, encoding="utf-8")
    tbl_f = tmp_path / "table.html"
    tbl_f.write_text(TABLE_HTML, encoding="utf-8")

    deduped = deduplicate_records(
        [
            {"title": "Item A", "url": "https://a.test"},
            {"title": "Item A", "url": "https://a.test"},
            {"title": "Item B", "url": "https://b.test"},
        ]
    )
    assert len(deduped) == 2

    async def _run() -> None:
        engine = PlaywrightBrowserEngine(headless=True)
        try:
            sess = await engine.create_session()
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=1,
                    action_type="navigate",
                    target_description=art_f.as_uri(),
                    expected_outcome="Loaded",
                    verification_criteria="Loaded",
                ),
            )
            art_res = await extract_structured_universal(
                sess.page,
                "article.story",
                instruction="Extract top 2 news articles",
            )
            assert art_res.type == "article"
            assert art_res.total_extracted == 2
            assert art_res.records[0]["headline"] == "First Autonomous Browser Release"
            assert art_res.records[0]["url"] == "https://news.local/1"

            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=2,
                    action_type="navigate",
                    target_description=tbl_f.as_uri(),
                    expected_outcome="Loaded",
                    verification_criteria="Loaded",
                ),
            )
            tbl_res = await extract_structured_universal(
                sess.page,
                "#data-tbl",
                instruction="Extract table rows",
            )
            assert tbl_res.type == "table"
            assert tbl_res.records == [
                {"City": "Bengaluru", "Temp": "26C"},
                {"City": "Delhi", "Temp": "18C"},
            ]
        finally:
            await engine.close_all()

    asyncio.run(_run())


def test_incomplete_extraction_fails_verification_and_persists_structured_results(
    client: TestClient, tmp_path: Path
) -> None:
    # Only 2 articles exist, but user requests 5 -> verification MUST FAIL
    art_f = tmp_path / "two_articles.html"
    art_f.write_text(ARTICLES_HTML, encoding="utf-8")

    fail_plan = TaskExecutionPlan(
        task_objective="Extract 5 articles.",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="navigate",
                target_description=art_f.as_uri(),
                expected_outcome="Loaded",
                verification_criteria="Loaded",
            ),
            PlannedStep(
                step_number=2,
                action_type="extract",
                target_description="article.story",
                expected_outcome="5 articles extracted",
                verification_criteria="5 articles present",
            ),
        ],
        verification_criteria=["5 articles extracted"],
    )
    _override_orchestrator(fail_plan)
    try:
        c = client.post(
            "/api/tasks",
            json={"prompt": "Extract the top 5 news articles", "mode": "autonomous"},
        )
        tid = c.json()["id"]
        r = client.post(f"/api/tasks/{tid}/run")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "failed"
        assert "Requested 5 records, but extracted only 2" in (body["errorMessage"] or "")
        assert body["structuredResults"]["totalExtracted"] == 2
        assert body["structuredResults"]["requestedCount"] == 5
        assert any(v["status"] == "failed" for v in body["verifications"])

        # Verify persisted reload via GET /api/tasks/{id}
        reloaded = client.get(f"/api/tasks/{tid}").json()
        assert reloaded["status"] == "failed"
        assert reloaded["structuredResults"]["totalExtracted"] == 2
        assert len(reloaded["structuredResults"]["records"]) == 2
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)

    # Now request 2 articles when 2 exist -> verification PASSES
    pass_plan = TaskExecutionPlan(
        task_objective="Extract 2 articles.",
        ordered_steps=fail_plan.ordered_steps,
        verification_criteria=["2 articles extracted"],
    )
    _override_orchestrator(pass_plan)
    try:
        c2 = client.post(
            "/api/tasks",
            json={"prompt": "Extract the top 2 news articles", "mode": "autonomous"},
        )
        tid2 = c2.json()["id"]
        r2 = client.post(f"/api/tasks/{tid2}/run")
        assert r2.status_code == 200
        body2 = r2.json()
        assert body2["status"] == "completed"
        assert body2["structuredResults"]["totalExtracted"] == 2
        assert all(v["status"] == "passed" for v in body2["verifications"])
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_hacker_news_external_url_and_article_title_grouping(tmp_path: Path) -> None:
    hn_html = tmp_path / "hn.html"
    hn_html.write_text(
        """<!doctype html><html><head><title>Hacker News</title></head><body>
        <table>
          <tr class="athing" id="101">
            <td class="title"><span class="rank">1.</span></td>
            <td class="votelinks"><a id="up_101" href="vote?id=101&how=up&goto=news">▲</a></td>
            <td class="title"><span class="titleline"><a href="https://example.org/deep-dive">Deep Dive Story</a> <span class="sitebit">(example.org)</span></span></td>
          </tr>
          <tr><td colspan="2"></td><td class="subtext"><span class="score">142 points</span> by <a class="hnuser" href="user?id=pg">pg</a> <a href="item?id=101">42 comments</a></td></tr>
          <tr class="athing" id="102">
            <td class="title"><span class="rank">2.</span></td>
            <td class="votelinks"><a id="up_102" href="vote?id=102&how=up&goto=news">▲</a></td>
            <td class="title"><span class="titleline"><a href="https://news.ycombinator.com/item?id=102">Ask HN: Favorite local tools?</a></span></td>
          </tr>
          <tr><td colspan="2"></td><td class="subtext"><a href="item?id=102">18 comments</a></td></tr>
        </table></body></html>""",
        encoding="utf-8",
    )

    wiki_html = tmp_path / "wiki.html"
    wiki_html.write_text(
        """<!doctype html><html><head><title>Artificial intelligence - Wiki</title></head><body>
        <h1>Artificial intelligence</h1>
        <div class="mw-parser-output">
          <p>First paragraph defining artificial intelligence.</p>
          <p>Second paragraph describing applications of AI.</p>
        </div></body></html>""",
        encoding="utf-8",
    )

    async def _run() -> None:
        engine = PlaywrightBrowserEngine(headless=True)
        try:
            sess = await engine.create_session(headless=True, label="hn-wiki")
            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=1,
                    action_type="navigate",
                    target_description=hn_html.as_uri(),
                    expected_outcome="Loaded",
                    verification_criteria="Loaded",
                ),
            )
            hn_res = await extract_structured_universal(
                sess.page,
                "tr.athing",
                instruction="Extract top 2 stories from Hacker News",
            )
            assert hn_res.type == "article"
            assert hn_res.total_extracted == 2
            assert hn_res.records[0]["headline"] == "Deep Dive Story"
            assert hn_res.records[0]["url"] == "https://example.org/deep-dive"
            assert hn_res.records[0]["listing_url"] != hn_res.records[0]["url"]
            assert hn_res.records[0].get("source") != hn_res.records[0]["listing_url"]
            assert hn_res.records[0].get("points") == "142 points"
            assert hn_res.records[0].get("author") == "pg"
            assert "vote?id=" not in hn_res.records[0]["url"]
            assert hn_res.records[1]["headline"] == "Ask HN: Favorite local tools?"
            assert hn_res.records[1]["url"] == "https://news.ycombinator.com/item?id=102"
            assert hn_res.records[1]["url_type"] == "discussion"

            await engine.execute_step(
                sess.id,
                PlannedStep(
                    step_number=2,
                    action_type="navigate",
                    target_description=wiki_html.as_uri(),
                    expected_outcome="Loaded",
                    verification_criteria="Loaded",
                ),
            )
            wiki_res = await extract_structured_universal(
                sess.page,
                ".mw-parser-output > p",
                instruction="Extract the first 2 paragraphs from the article",
            )
            assert wiki_res.type == "article"
            assert wiki_res.total_extracted == 2
            assert wiki_res.records[0]["article_title"] == "Artificial intelligence"
            assert wiki_res.records[0]["summary"] == "First paragraph defining artificial intelligence."
            assert wiki_res.records[1]["article_title"] == "Artificial intelligence"
            assert wiki_res.records[1]["summary"] == "Second paragraph describing applications of AI."
        finally:
            await engine.close_all()

    asyncio.run(_run())


def test_multi_step_article_paragraph_merge_clears_false_count_warning(
    client: TestClient, tmp_path: Path
) -> None:
    wiki_html = tmp_path / "wiki_multi.html"
    wiki_html.write_text(
        """<!doctype html><html><head><title>Artificial intelligence</title></head><body>
        <h1 id="firstHeading">Artificial intelligence</h1>
        <div id="mw-content-text"><div class="mw-parser-output">
          <p>Artificial intelligence is the capability of computational systems to perform complex tasks.</p>
          <p>Prominent applications include advanced web search engines, chatbots, and autonomous vehicles.</p>
        </div></div></body></html>""",
        encoding="utf-8",
    )

    # 1. Multi-step extraction of 2 paragraphs -> NO false "only 1 were extracted" warning
    ok_plan = TaskExecutionPlan(
        task_objective="Extract title and 2 paragraphs",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="navigate",
                target_description=wiki_html.as_uri(),
                expected_outcome="Loaded",
                verification_criteria="Loaded",
            ),
            PlannedStep(
                step_number=2,
                action_type="extract",
                target_description="#firstHeading",
                expected_outcome="Title",
                verification_criteria="Title",
            ),
            PlannedStep(
                step_number=3,
                action_type="extract",
                target_description=".mw-parser-output > p:nth-of-type(1)",
                expected_outcome="Para 1",
                verification_criteria="Para 1",
            ),
            PlannedStep(
                step_number=4,
                action_type="extract",
                target_description=".mw-parser-output > p:nth-of-type(2)",
                expected_outcome="Para 2",
                verification_criteria="Para 2",
            ),
        ],
        verification_criteria=["Extracted 2 paragraphs"],
    )
    _override_orchestrator(ok_plan)
    try:
        r = client.post(
            "/api/tasks",
            json={
                "prompt": "Open page and extract the article title and first 2 main article paragraphs.",
                "mode": "autonomous",
                "auto_run": True,
            },
        )
        assert r.status_code == 201
        body = r.json()
        assert body["status"] == "completed"
        assert body["structuredResults"]["totalExtracted"] == 2
        assert body["structuredResults"]["requestedCount"] == 2
        assert body["structuredResults"]["warnings"] == []
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)

    # 2. Genuinely incomplete extraction (request 3 when only 2 exist) -> MUST warn and fail
    _override_orchestrator(ok_plan)
    try:
        r2 = client.post(
            "/api/tasks",
            json={
                "prompt": "Open page and extract the article title and first 3 main article paragraphs.",
                "mode": "autonomous",
                "auto_run": True,
            },
        )
        assert r2.status_code == 201
        body2 = r2.json()
        assert body2["status"] == "failed"
        assert body2["structuredResults"]["totalExtracted"] == 2
        assert body2["structuredResults"]["requestedCount"] == 3
        assert "Requested 3 records, but only 2 were extracted." in body2["structuredResults"]["warnings"]
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_youtube_canonical_deduplication_and_structured_verify_steps(
    client: TestClient, tmp_path: Path
) -> None:
    # 1. Unit check: YouTube canonical video ID deduplication across tracking params
    dup_videos = [
        {"title": "AI Course 1", "url": "https://www.youtube.com/watch?v=JMUxmLyrhSk&pp=aaa"},
        {"title": "AI Course 1 (alt)", "url": "https://www.youtube.com/watch?v=JMUxmLyrhSk&pp=bbb"},
        {"title": "AI Course 1 short", "url": "https://youtu.be/JMUxmLyrhSk"},
        {"title": "AI Course 2", "url": "https://www.youtube.com/watch?v=D1eL1EnxXXQ"},
    ]
    unique_videos = deduplicate_records(dup_videos)
    assert len(unique_videos) == 2
    assert unique_videos[0]["title"] == "AI Course 1"
    assert unique_videos[1]["title"] == "AI Course 2"

    # 2. Five unique videos with duplicate extract steps + `verify extracted_titles` + DOM `verify h1`
    yt_5_html = tmp_path / "yt_5.html"
    yt_5_html.write_text(
        """<!doctype html><html><head><title>YouTube Results</title></head><body>
        <h1 id="page-hdr">Search Results</h1>
        <div>
          <h3><a href="https://www.youtube.com/watch?v=vid11111111&pp=1">Video One</a></h3>
          <h3><a href="https://www.youtube.com/watch?v=vid22222222&pp=1">Video Two</a></h3>
          <h3><a href="https://www.youtube.com/watch?v=vid33333333&pp=1">Video Three</a></h3>
          <h3><a href="https://www.youtube.com/watch?v=vid44444444&pp=1">Video Four</a></h3>
          <h3><a href="https://www.youtube.com/watch?v=vid55555555&pp=1">Video Five</a></h3>
        </div></body></html>""",
        encoding="utf-8",
    )

    plan_5 = TaskExecutionPlan(
        task_objective="Extract 5 YouTube videos and verify extracted_titles.",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="navigate",
                target_description=yt_5_html.as_uri(),
                expected_outcome="Loaded",
                verification_criteria="Loaded",
            ),
            PlannedStep(
                step_number=2,
                action_type="verify",
                target_description="#page-hdr",
                expected_outcome="DOM header visible",
                verification_criteria="Header visible in DOM",
            ),
            PlannedStep(
                step_number=3,
                action_type="extract",
                target_description="h3 a",
                expected_outcome="Titles extracted",
                verification_criteria="5 titles",
            ),
            PlannedStep(
                step_number=4,
                action_type="extract",
                target_description="h3 a",
                expected_outcome="URLs extracted",
                verification_criteria="5 URLs",
            ),
            PlannedStep(
                step_number=5,
                action_type="verify",
                target_description="extracted_titles",
                expected_outcome="5 unique titles verified",
                verification_criteria="5 unique videos",
            ),
        ],
        verification_criteria=["5 unique videos extracted and verified"],
    )

    _override_orchestrator(plan_5)
    try:
        r = client.post(
            "/api/tasks",
            json={
                "prompt": "Extract the first 5 video titles and URLs.",
                "mode": "autonomous",
                "auto_run": True,
            },
        )
        assert r.status_code == 201
        body = r.json()
        assert body["status"] == "completed"
        assert body["structuredResults"]["totalExtracted"] == 5
        assert len(body["structuredResults"]["records"]) == 5
        assert body["structuredResults"]["warnings"] == []
        assert all(s["status"] == "completed" for s in body["steps"])
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)

    # 3. Four unique videos + 1 duplicate (5 total raw) when 5 requested -> MUST FAIL
    yt_4_plus_dup = tmp_path / "yt_4_dup.html"
    yt_4_plus_dup.write_text(
        """<!doctype html><html><head><title>YouTube Results</title></head><body>
        <h1 id="page-hdr">Search Results</h1>
        <div>
          <h3><a href="https://www.youtube.com/watch?v=vid11111111&pp=1">Video One</a></h3>
          <h3><a href="https://www.youtube.com/watch?v=vid11111111&pp=2">Video One Duplicate</a></h3>
          <h3><a href="https://www.youtube.com/watch?v=vid22222222&pp=1">Video Two</a></h3>
          <h3><a href="https://www.youtube.com/watch?v=vid33333333&pp=1">Video Three</a></h3>
          <h3><a href="https://www.youtube.com/watch?v=vid44444444&pp=1">Video Four</a></h3>
        </div></body></html>""",
        encoding="utf-8",
    )

    plan_4_dup = TaskExecutionPlan(
        task_objective="Extract 5 YouTube videos.",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="navigate",
                target_description=yt_4_plus_dup.as_uri(),
                expected_outcome="Loaded",
                verification_criteria="Loaded",
            ),
            PlannedStep(
                step_number=2,
                action_type="extract",
                target_description="h3 a",
                expected_outcome="Extract videos",
                verification_criteria="5 videos",
            ),
            PlannedStep(
                step_number=3,
                action_type="verify",
                target_description="extracted_titles",
                expected_outcome="Verify 5 unique videos",
                verification_criteria="5 unique",
            ),
        ],
        verification_criteria=["5 unique videos"],
    )

    _override_orchestrator(plan_4_dup)
    try:
        r2 = client.post(
            "/api/tasks",
            json={
                "prompt": "Extract the first 5 video titles and URLs.",
                "mode": "autonomous",
                "auto_run": True,
            },
        )
        assert r2.status_code == 201
        body2 = r2.json()
        assert body2["status"] == "failed"
        assert body2["structuredResults"]["totalExtracted"] == 4
        assert "got 4" in (body2["errorMessage"] or "")
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_youtube_cooking_recipe_structured_verification_and_unavailable_fields(
    client: TestClient, tmp_path: Path
) -> None:
    # 1. Valid 5 unique YouTube recipe videos + #description + dummy `verify body` data assertion
    recipe_html = tmp_path / "yt_recipe.html"
    recipe_html.write_text(
        """<!doctype html><html><head><title>YouTube Recipes</title></head><body>
        <div id="banner">Recipes</div>
        <div>
          <ytd-video-renderer>
            <h3><a id="video-title" href="https://www.youtube.com/watch?v=rec11111111">Easy Paneer Butter Masala Recipe</a></h3>
            <ytd-channel-name><span id="text">Chef Ranveer</span></ytd-channel-name>
          </ytd-video-renderer>
          <ytd-video-renderer>
            <h3><a id="video-title" href="https://www.youtube.com/watch?v=rec22222222">Quick Dal Tadka Recipe</a></h3>
            <ytd-channel-name><span id="text">Hebbars Kitchen</span></ytd-channel-name>
          </ytd-video-renderer>
          <ytd-video-renderer>
            <h3><a id="video-title" href="https://www.youtube.com/watch?v=rec33333333">15 Min Jeera Rice</a></h3>
            <ytd-channel-name><span id="text">Kabitas Kitchen</span></ytd-channel-name>
          </ytd-video-renderer>
          <ytd-video-renderer>
            <h3><a id="video-title" href="https://www.youtube.com/watch?v=rec44444444">Simple Aloo Gobi</a></h3>
            <ytd-channel-name><span id="text">Your Food Lab</span></ytd-channel-name>
          </ytd-video-renderer>
          <ytd-video-renderer>
            <h3><a id="video-title" href="https://www.youtube.com/watch?v=rec55555555">Masala Chai</a></h3>
            <ytd-channel-name><span id="text">CookingShooking</span></ytd-channel-name>
          </ytd-video-renderer>
        </div>
        <div id="description" style="display:none">Ingredients: Paneer, Butter, Tomato. Instructions: Simmer 15 mins. Cooking Time: 20 mins</div>
        </body></html>""",
        encoding="utf-8",
    )

    plan_ok = TaskExecutionPlan(
        task_objective="Extract 5 YouTube Indian cooking recipe videos and verify.",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="navigate",
                target_description=recipe_html.as_uri(),
                expected_outcome="Loaded",
                verification_criteria="Loaded",
            ),
            PlannedStep(
                step_number=2,
                action_type="verify",
                target_description="#banner",
                expected_outcome="DOM banner visible",
                verification_criteria="Banner element is visible",
            ),
            PlannedStep(
                step_number=3,
                action_type="extract",
                target_description="ytd-video-renderer",
                expected_outcome="5 recipe videos extracted",
                verification_criteria="5 videos",
            ),
            PlannedStep(
                step_number=4,
                action_type="verify",
                target_description="body",
                expected_outcome="All 5 unique video records with titles, channel names, URLs, and recipe fields compiled.",
                verification_criteria="Data collection contains exactly 5 records with valid URLs and recipe information.",
            ),
        ],
        verification_criteria=["5 unique YouTube recipe videos verified"],
    )

    _override_orchestrator(plan_ok)
    try:
        r = client.post(
            "/api/tasks",
            json={
                "prompt": "Search YouTube for Top 5 easy Indian cooking recipes, extract 5 videos with titles, channel names, URLs, recipe names, ingredients, instructions, and cooking times.",
                "mode": "autonomous",
                "auto_run": True,
            },
        )
        assert r.status_code == 201
        body = r.json()
        assert body["status"] == "completed"
        assert body["structuredResults"]["totalExtracted"] == 5
        recs = body["structuredResults"]["records"]
        assert recs[0]["channel_name"] == "Chef Ranveer"
        assert recs[0]["recipe_name"] == "Unavailable"
        assert recs[0]["ingredients"] == "Unavailable"
        assert recs[0]["instructions"] == "Unavailable"
        assert recs[0]["cooking_time"] == "Unavailable"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)

    # 2. Invalid non-YouTube URL when YouTube URLs are requested -> MUST FAIL
    bad_url_html = tmp_path / "bad_yt_url.html"
    bad_url_html.write_text(
        """<!doctype html><html><body><div>
          <ytd-video-renderer><h3><a href="https://notyoutube.example/1">Recipe 1</a></h3></ytd-video-renderer>
          <ytd-video-renderer><h3><a href="https://www.youtube.com/watch?v=rec22222222">Recipe 2</a></h3></ytd-video-renderer>
          <ytd-video-renderer><h3><a href="https://www.youtube.com/watch?v=rec33333333">Recipe 3</a></h3></ytd-video-renderer>
          <ytd-video-renderer><h3><a href="https://www.youtube.com/watch?v=rec44444444">Recipe 4</a></h3></ytd-video-renderer>
          <ytd-video-renderer><h3><a href="https://www.youtube.com/watch?v=rec55555555">Recipe 5</a></h3></ytd-video-renderer>
        </div></body></html>""",
        encoding="utf-8",
    )
    plan_bad = TaskExecutionPlan(
        task_objective="Extract 5 YouTube videos.",
        ordered_steps=[
            PlannedStep(step_number=1, action_type="navigate", target_description=bad_url_html.as_uri(), expected_outcome="Loaded", verification_criteria="Loaded"),
            PlannedStep(step_number=2, action_type="extract", target_description="ytd-video-renderer", expected_outcome="5 videos", verification_criteria="5 videos"),
            PlannedStep(step_number=3, action_type="verify", target_description="body", expected_outcome="All 5 unique video records compiled.", verification_criteria="5 records with valid YouTube URLs."),
        ],
        verification_criteria=["5 valid YouTube URLs"],
    )
    _override_orchestrator(plan_bad)
    try:
        r2 = client.post(
            "/api/tasks",
            json={
                "prompt": "Search YouTube for 5 cooking recipes and extract titles, channel names, URLs, recipe names, ingredients, instructions, and cooking times.",
                "mode": "autonomous",
                "auto_run": True,
            },
        )
        assert r2.status_code == 201
        body2 = r2.json()
        assert body2["status"] == "failed"
        assert "invalid youtube video url" in (body2["errorMessage"] or "").lower()
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)
