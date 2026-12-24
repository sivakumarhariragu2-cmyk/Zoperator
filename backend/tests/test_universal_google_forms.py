from __future__ import annotations

import asyncio
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
from typing import Any, Optional, Tuple

import pytest
from playwright.async_api import Page
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.models.task import Task
from app.schemas.plan import PlannedStep, TaskExecutionPlan
from app.services.ai_router import AIProviderRouter, BaseAIProvider
from app.services.browser_engine import PlaywrightBrowserEngine
from app.services.forms import (
    BaseFormPlatformAdapter,
    FormActionResult,
    FormFieldVerification,
    FormInspectionResult,
    FormQuestion,
    UniversalFormEngine,
)
from app.services.task_orchestrator import TaskOrchestrator


ALL_TYPES_HTML = """<!doctype html>
<html>
<head><title>Universal Student Intake Form</title></head>
<body>
  <form>
    <h1 role="heading" aria-level="1">Universal Student Intake Form</h1>

    <!-- 1. Short Answer (required via *) -->
    <div role="listitem">
      <div role="heading" aria-level="3">Student Name *</div>
      <input type="text" aria-label="Student Name" required />
    </div>

    <!-- 2. Paragraph -->
    <div role="listitem">
      <div role="heading" aria-level="3">Bio</div>
      <textarea aria-label="Bio"></textarea>
    </div>

    <!-- 3. Multiple Choice (ARIA radiogroup) -->
    <div role="listitem" aria-required="true">
      <div role="heading" aria-level="3">Department</div>
      <div role="radiogroup" aria-label="Department">
        <div role="radio" aria-label="CSE" aria-checked="false" tabindex="0">CSE</div>
        <div role="radio" aria-label="IT" aria-checked="false" tabindex="0">IT</div>
        <div role="radio" aria-label="ECE" aria-checked="false" tabindex="0">ECE</div>
      </div>
    </div>

    <!-- 4. Checkboxes -->
    <div role="listitem">
      <div role="heading" aria-level="3">Skills</div>
      <div role="group" aria-label="Skills">
        <div role="checkbox" aria-label="Java" aria-checked="false" tabindex="0">Java</div>
        <div role="checkbox" aria-label="Python" aria-checked="false" tabindex="0">Python</div>
        <div role="checkbox" aria-label="Rust" aria-checked="false" tabindex="0">Rust</div>
      </div>
    </div>

    <!-- 5. Dropdown (ARIA listbox like Google Forms) -->
    <div role="listitem">
      <div role="heading" aria-level="3">Year of Study</div>
      <div role="listbox" aria-label="Year of Study" tabindex="0">
        <div role="option" data-value="" aria-selected="true">Choose</div>
        <div role="option" data-value="1st Year" aria-selected="false">1st Year</div>
        <div role="option" data-value="2nd Year" aria-selected="false">2nd Year</div>
        <div role="option" data-value="3rd Year" aria-selected="false">3rd Year</div>
      </div>
    </div>

    <!-- 6. Linear Scale -->
    <div role="listitem">
      <div role="heading" aria-level="3">Confidence Level</div>
      <div role="radiogroup" aria-label="Confidence Level">
        <div role="radio" aria-label="1" aria-checked="false">1</div>
        <div role="radio" aria-label="2" aria-checked="false">2</div>
        <div role="radio" aria-label="3" aria-checked="false">3</div>
        <div role="radio" aria-label="4" aria-checked="false">4</div>
        <div role="radio" aria-label="5" aria-checked="false">5</div>
      </div>
    </div>

    <!-- 7. Multiple Choice Grid -->
    <div role="listitem">
      <div role="heading" aria-level="3">Proficiency Matrix</div>
      <div role="radiogroup" aria-label="Backend">
        <div role="radio" aria-label="Beginner" aria-checked="false">Beginner</div>
        <div role="radio" aria-label="Advanced" aria-checked="false">Advanced</div>
      </div>
      <div role="radiogroup" aria-label="Frontend">
        <div role="radio" aria-label="Beginner" aria-checked="false">Beginner</div>
        <div role="radio" aria-label="Advanced" aria-checked="false">Advanced</div>
      </div>
    </div>

    <!-- 8. Checkbox Grid -->
    <div role="listitem">
      <div role="heading" aria-level="3">Availability Grid</div>
      <div role="group" aria-label="Monday">
        <div role="checkbox" aria-label="Morning" aria-checked="false">Morning</div>
        <div role="checkbox" aria-label="Evening" aria-checked="false">Evening</div>
      </div>
      <div role="group" aria-label="Tuesday">
        <div role="checkbox" aria-label="Morning" aria-checked="false">Morning</div>
        <div role="checkbox" aria-label="Evening" aria-checked="false">Evening</div>
      </div>
    </div>

    <!-- 9. Date -->
    <div role="listitem">
      <div role="heading" aria-level="3">Preferred Date</div>
      <input type="date" aria-label="Preferred Date" />
    </div>

    <!-- 10. Time -->
    <div role="listitem">
      <div role="heading" aria-level="3">Preferred Time</div>
      <input type="time" aria-label="Preferred Time" />
    </div>

    <!-- 11. File Upload (must report unsupported, never falsely completed) -->
    <div role="listitem">
      <div role="heading" aria-level="3">Resume Upload</div>
      <div role="button" aria-label="Add file">Add file</div>
    </div>

    <!-- 12. Missing label variation -->
    <div role="listitem">
      <input type="text" placeholder="Optional note" />
    </div>

    <div role="button" aria-label="Submit" onclick="window.__submitted = true;">Submit</div>
  </form>
  <script>
    window.__submitted = false;
    document.querySelectorAll('[role="radio"]').forEach((el) => {
      el.addEventListener('click', () => {
        const grp = el.closest('[role="radiogroup"]');
        grp.querySelectorAll('[role="radio"]').forEach((r) => r.setAttribute('aria-checked', 'false'));
        el.setAttribute('aria-checked', 'true');
      });
    });
    document.querySelectorAll('[role="checkbox"]').forEach((el) => {
      el.addEventListener('click', () => {
        const cur = el.getAttribute('aria-checked') === 'true';
        el.setAttribute('aria-checked', cur ? 'false' : 'true');
      });
    });
    document.querySelectorAll('[role="listbox"] [role="option"]').forEach((opt) => {
      opt.addEventListener('click', (e) => {
        e.stopPropagation();
        const lb = opt.closest('[role="listbox"]');
        lb.querySelectorAll('[role="option"]').forEach((o) => o.setAttribute('aria-selected', 'false'));
        opt.setAttribute('aria-selected', 'true');
      });
    });
  </script>
</body>
</html>
"""

DELAYED_FORM_HTML = """<!doctype html>
<html>
<body>
  <form id="delayed-form"></form>
  <script>
    setTimeout(() => {
      document.getElementById('delayed-form').innerHTML = `
        <div role="listitem">
          <div role="heading" aria-level="3">Full Name *</div>
          <input type="text" aria-label="Full Name" required />
        </div>
        <div role="button" aria-label="Submit">Submit</div>
      `;
    }, 350);
  </script>
</body>
</html>
"""

UNRECOGNIZABLE_HTML = """<!doctype html>
<html>
<body>
  <div>Just some plain marketing page with no form structure at all.</div>
</body>
</html>
"""


class _StubPlanner(BaseAIProvider):
    provider_name = "gemini"

    async def generate_plan(
        self, prompt: str, context: Optional[dict[str, Any]] = None
    ) -> TaskExecutionPlan:
        target_url = (context or {}).get("target_url")
        return TaskExecutionPlan(
            task_objective="Fill and verify Google Form",
            target_url=target_url,
            ordered_steps=[
                PlannedStep(
                    step_number=1,
                    action_type="navigate",
                    target=target_url or "",
                    target_description="Google Form URL",
                    description="Open Google Form",
                    expected_outcome="Form loads",
                    verification_criteria="Form visible",
                ),
                PlannedStep(
                    step_number=2,
                    action_type="click",
                    target="Submit",
                    target_description="Form submit button",
                    description="Click Submit",
                    expected_outcome="Approval required",
                    verification_criteria="Paused before submit",
                ),
            ],
            verification_criteria="All supplied form fields verified; submit held for approval",
            provider_used="gemini",
            model_used="stub-model",
        )


def test_universal_form_engine_all_11_question_types(tmp_path: Path):
    html_file = tmp_path / "all_types_form.html"
    html_file.write_text(ALL_TYPES_HTML, encoding="utf-8")
    url = html_file.as_uri()

    async def _case():
        engine = PlaywrightBrowserEngine(headless=True)
        form_engine = UniversalFormEngine()
        await engine.start()
        try:
            session = await engine.create_session(headless=True)

            async def _run():
                await session.page.goto(url, wait_until="domcontentloaded")
                return await form_engine.run_form_workflow(
                    page=session.page,
                    url=url,
                    prompt="Fill all fields",
                    field_values={
                        "Student Name": "Hari",
                        "Bio": "Building autonomous browser agents.",
                        "Department": "IT",
                        "Skills": ["Java", "Python"],
                        "Year of Study": "3rd Year",
                        "Confidence Level": "4",
                        "Proficiency Matrix": {"Backend": "Advanced", "Frontend": "Beginner"},
                        "Availability Grid": {"Monday": ["Morning"], "Tuesday": ["Evening"]},
                        "Preferred Date": "2026-12-25",
                        "Preferred Time": "14:30",
                        "Resume Upload": "resume.pdf",
                    },
                )

            report = await engine._run_pw(_run())
            submitted = await engine._run_pw(session.page.evaluate("() => window.__submitted"))
            return report, submitted
        finally:
            await engine.close_all()

    report, submitted = asyncio.run(_case())

    detected_types = [q.question_type for q in report.inspection.questions]
    for expected_type in (
        "short_answer",
        "paragraph",
        "multiple_choice",
        "checkboxes",
        "dropdown",
        "linear_scale",
        "multiple_choice_grid",
        "checkbox_grid",
        "date",
        "time",
        "file_upload",
    ):
        assert expected_type in detected_types

    assert report.inspection.questions[0].required is True
    assert report.inspection.questions[2].required is True
    assert any("missing a visible label" in w for w in report.inspection.warnings)

    # File upload must be reported unsupported, never completed
    file_actions = [a for a in report.actions if a.question_type == "file_upload"]
    assert len(file_actions) == 1
    assert file_actions[0].status == "unsupported"
    assert len(report.unsupported_controls) == 1

    # Verified fields passed
    verified_map = {v.label: v for v in report.verifications}
    assert verified_map["Student Name"].passed is True
    assert verified_map["Department"].actual_value == "IT"
    assert set(verified_map["Skills"].actual_value) == {"Java", "Python"}
    assert verified_map["Year of Study"].actual_value == "3rd Year"
    assert verified_map["Confidence Level"].actual_value == "4"
    assert verified_map["Preferred Date"].actual_value == "2026-12-25"
    assert verified_map["Preferred Time"].actual_value == "14:30"
    assert verified_map["Resume Upload"].status == "unsupported"
    assert verified_map["Resume Upload"].passed is False

    # Never submit automatically
    assert report.awaiting_submit_approval is True
    assert report.submit_button_found is True
    assert submitted is False


def test_delayed_rendering_and_nonexistent_option_skip(tmp_path: Path):
    html_file = tmp_path / "delayed_form.html"
    html_file.write_text(DELAYED_FORM_HTML, encoding="utf-8")
    url = html_file.as_uri()

    async def _case():
        engine = PlaywrightBrowserEngine(headless=True)
        form_engine = UniversalFormEngine()
        await engine.start()
        try:
            session = await engine.create_session(headless=True)

            async def _run():
                await session.page.goto(url, wait_until="domcontentloaded")
                return await form_engine.run_form_workflow(
                    page=session.page,
                    url=url,
                    prompt="- Full Name: Hari",
                )

            return await engine._run_pw(_run())
        finally:
            await engine.close_all()

    report = asyncio.run(_case())

    assert len(report.inspection.questions) == 1
    assert report.inspection.questions[0].label == "Full Name"
    assert report.verifications[0].passed is True
    assert report.verifications[0].actual_value == "Hari"


def test_unrecognizable_form_pauses_for_human_intervention(tmp_path: Path):
    html_file = tmp_path / "unrecognizable.html"
    html_file.write_text(UNRECOGNIZABLE_HTML, encoding="utf-8")
    url = html_file.as_uri()

    async def _case():
        engine = PlaywrightBrowserEngine(headless=True)
        form_engine = UniversalFormEngine()
        await engine.start()
        try:
            session = await engine.create_session(headless=True)

            async def _run():
                await session.page.goto(url, wait_until="domcontentloaded")
                return await form_engine.run_form_workflow(
                    page=session.page,
                    url=url,
                    prompt="Fill form",
                )

            return await engine._run_pw(_run())
        finally:
            await engine.close_all()

    report = asyncio.run(_case())

    assert report.paused_for_human is True
    assert report.pause_reason is not None
    assert report.inspection.confidence == 0.0
    assert report.all_verifications_passed is False


def test_orchestrator_google_form_e2e_persistence_and_approval_gate(tmp_path: Path):
    html_file = tmp_path / "viewform.html"
    html_file.write_text(ALL_TYPES_HTML, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    url = f"http://127.0.0.1:{port}/viewform.html"

    db_path = tmp_path / "test_forms.db"
    sq_engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=sq_engine)
    SessionLocal = sessionmaker(bind=sq_engine)

    class _AnalysisStubPlanner(BaseAIProvider):
        provider_name = "gemini"

        async def generate_plan(
            self, prompt: str, context: Optional[dict[str, Any]] = None
        ) -> TaskExecutionPlan:
            return TaskExecutionPlan(
                task_objective="Analyze Google Form read-only",
                ordered_steps=[
                    PlannedStep(
                        step_number=1,
                        action_type="navigate",
                        target_description=url,
                        expected_outcome="Form loaded",
                        verification_criteria="Form visible",
                    ),
                    PlannedStep(
                        step_number=2,
                        action_type="extract",
                        target_description="form questions",
                        expected_outcome="Questions extracted",
                        verification_criteria="Questions listed",
                    ),
                ],
                verification_criteria=["All form questions extracted without filling or submitting"],
            )

    async def _case():
        browser_engine = PlaywrightBrowserEngine(headless=True)
        await browser_engine.start()
        orchestrator = TaskOrchestrator(
            ai_router=AIProviderRouter(primary=_AnalysisStubPlanner()),
            browser_engine=browser_engine,
        )

        try:
            with SessionLocal() as db:
                task = Task(
                    id="task-form-e2e",
                    prompt=(
                        f"Open this Google Form URL:\n{url}\n"
                        "- Student Name: Hari\n"
                        "- Department: IT\n"
                        "- Skills: Java, Python\n"
                        "- Year of Study: 3rd Year\n"
                        "Pause and request human approval before submitting."
                    ),
                    target_url=url,
                    status="queued",
                )
                db.add(task)
                db.commit()

                planned = await orchestrator.plan_task(db, task)
                assert planned.plan_json is not None

                result = await orchestrator.run_task(db, planned)
                assert result.status == "awaiting_approval"
                assert result.structured_results_json is not None
                assert result.structured_results_json["total_extracted"] == 5
                assert any("Unsupported control" in w for w in result.structured_results_json["warnings"])
                assert result.verifications_json is not None
        finally:
            await browser_engine.close_all()
            sq_engine.dispose()
            server.shutdown()
            server.server_close()

    asyncio.run(_case())


def test_platform_adapter_extensibility():
    class _MicrosoftFormsStub(BaseFormPlatformAdapter):
        platform_name = "microsoft_forms"

        def supports_url(self, url: str) -> bool:
            return "forms.office.com" in url.lower()

        async def wait_until_ready(self, page: Page, timeout_ms: int = 15000) -> None:
            pass

        async def inspect_form(self, page: Page) -> FormInspectionResult:
            return FormInspectionResult(platform=self.platform_name, url=page.url)

        async def fill_question(self, page: Page, question: FormQuestion, value: Any, timeout_ms: int = 10000) -> FormActionResult:
            return FormActionResult(question_id=question.question_id, label=question.label, question_type=question.question_type, status="skipped")

        async def verify_question(self, page: Page, question: FormQuestion, expected_value: Any) -> FormFieldVerification:
            return FormFieldVerification(question_id=question.question_id, label=question.label, question_type=question.question_type, passed=True, status="skipped")

        async def has_submit_control(self, page: Page) -> Tuple[bool, Optional[str]]:
            return False, None

    engine = UniversalFormEngine()
    engine.register_adapter(_MicrosoftFormsStub())
    assert engine.select_adapter("https://forms.office.com/r/abc").platform_name == "microsoft_forms"
    assert engine.select_adapter("https://docs.google.com/forms/d/e/123/viewform").platform_name == "google_forms"


def test_form_analysis_only_detection_and_readonly_completion(tmp_path: Path):
    from app.services.task_orchestrator import _is_form_analysis_only

    assert _is_form_analysis_only("Analyze this Google Form and list all questions, options, types and required status") is True
    assert _is_form_analysis_only("Inspect https://docs.google.com/forms/d/e/123/viewform without filling or submitting") is True
    assert _is_form_analysis_only("Fill and submit this Google Form: Name: Hari") is False

    html_file = tmp_path / "viewform.html"
    html_file.write_text(ALL_TYPES_HTML, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    url = f"http://127.0.0.1:{port}/viewform.html"

    db_path = tmp_path / "test_form_analysis.db"
    sq_engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=sq_engine)
    SessionLocal = sessionmaker(bind=sq_engine)

    class _AnalysisStubPlanner(BaseAIProvider):
        provider_name = "gemini"

        async def generate_plan(
            self, prompt: str, context: Optional[dict[str, Any]] = None
        ) -> TaskExecutionPlan:
            return TaskExecutionPlan(
                task_objective="Analyze Google Form read-only",
                ordered_steps=[
                    PlannedStep(
                        step_number=1,
                        action_type="navigate",
                        target_description=url,
                        expected_outcome="Form loaded",
                        verification_criteria="Form visible",
                    ),
                    PlannedStep(
                        step_number=2,
                        action_type="extract",
                        target_description="form questions",
                        expected_outcome="Questions extracted",
                        verification_criteria="Questions listed",
                    ),
                ],
                verification_criteria=["All form questions extracted without filling or submitting"],
            )

    async def _case():
        browser_engine = PlaywrightBrowserEngine(headless=True)
        await browser_engine.start()
        orchestrator = TaskOrchestrator(
            ai_router=AIProviderRouter(primary=_AnalysisStubPlanner()),
            browser_engine=browser_engine,
        )
        try:
            with SessionLocal() as db:
                task = Task(
                    id="task-form-analysis-only",
                    prompt=f"Analyze this Google Form URL and extract all questions, options, types, and required status without filling or submitting:\n{url}",
                    target_url=url,
                    status="queued",
                )
                db.add(task)
                db.commit()
                planned = await orchestrator.plan_task(db, task)
                result = await orchestrator.run_task(db, planned)
                assert result.status == "completed", result.error_message
                assert result.pending_approval_step is None
                assert result.structured_results_json is not None
                assert result.structured_results_json["total_extracted"] == 5
                assert result.verifications_json[0]["status"] == "passed"
                assert "Read-Only Form Analysis" in result.verifications_json[0]["label"]
        finally:
            await browser_engine.close_all()
            sq_engine.dispose()
            server.shutdown()
            server.server_close()

    asyncio.run(_case())
