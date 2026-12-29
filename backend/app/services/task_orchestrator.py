import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Set
import uuid

from fastapi import status
from openpyxl.utils import column_index_from_string, get_column_letter
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.db.session import release_db_session
from app.models.browser_session import BrowserSession
from app.models.execution_log import ExecutionLog
from app.models.task import Task, TaskExecutionStep
from app.schemas.common import CamelModel
from app.schemas.cross_website import (
    CrossWebsiteComparisonReport,
    CrossWebsiteSiteResult,
)
from app.schemas.extraction import StructuredExtractionResult
from app.schemas.plan import PlannedStep, TaskExecutionPlan
from app.services.ai_router import AIProviderError, AIProviderRouter
from app.services.browser_engine import (
    BrowserActionError,
    BrowserEngineError,
    BrowserSessionNotFoundError,
    BrowserTimeoutError,
    PlaywrightBrowserEngine,
    StepExecutionResult,
    _is_amazon_domain,
    _is_amazon_search_target,
    requires_human_approval,
)
from app.services.browser_use_engine import (
    BrowserUseEngine,
    BrowserUseUnavailableError,
)
from app.services.extension_bridge import (
    ALLOWED_EXTENSION_ACTIONS,
    ExtensionBridge,
    ExtensionError,
    get_extension_bridge,
)
from app.services.dom_intelligence import (
    deduplicate_records,
    is_promotional_or_banner_record,
    normalize_rating_value,
    normalize_review_count_value,
    normalize_url_value,
    parse_requested_count,
    record_matches_search_query,
    sanitize_missing_value,
)
from app.services.excel_engine import (
    ALLOWED_EXCEL_EXTENSIONS,
    ExcelAutomationEngine,
    ExcelEngineError,
    get_excel_engine,
)
from app.services.gmail_service import (
    GmailAuthError,
    GmailDraftGenerationError,
    GmailIntegrationError,
    GmailService,
    get_gmail_service,
)
from app.services.forms import FormExecutionReport, FormSubmitResult, UniversalFormEngine

logger = logging.getLogger("zoperator.orchestrator")

_EXCEL_DESTRUCTIVE_RE = re.compile(
    r"\b(?:delete|remove|clear|drop|truncate|overwrite)\b",
    re.IGNORECASE,
)


_PLACEHOLDER_URL_PATTERNS = (
    "sample-form",
    "example-form",
    "your-form",
    "your_form",
    "placeholder",
    "insert-",
    "dummy",
    "fake-form",
    "forms.gle/sample",
    "forms.gle/xxx",
    "forms.gle/example",
)


def _is_gmail_task(prompt: str) -> bool:
    low = (prompt or "").lower()
    if _is_google_form_task(prompt, None):
        return False
    return bool(
        re.search(
            r"\b(?:send|write|compose|draft)\b.*\b(?:e-?mail|gmail)\b|\b(?:e-?mail|gmail)\b.*\bto\b",
            low,
        )
    )


def _is_google_form_task(prompt: str, target_url: Optional[str]) -> bool:
    combined = f"{prompt} {target_url or ''}".lower()
    return any(
        kw in combined
        for kw in ("google form", "forms.gle", "docs.google.com/forms")
    )


def _is_form_task(prompt: str, target_url: Optional[str]) -> bool:
    if _is_google_form_task(prompt, target_url):
        return True
    if not (target_url or _extract_urls(prompt)):
        return False
    low = (prompt or "").lower()
    # Never hijack locator-recovery / selector-healing / single-field visibility tasks into the form-question pipeline
    if any(
        kw in low
        for kw in (
            "locator recovery",
            "recover",
            "recovery",
            "stale selector",
            "fallback",
            "self-heal",
            "visible and enabled",
        )
    ):
        return False
    return bool(
        re.search(
            r"\b(?:fill(?:\s+out|\s+in)?|submit|complete)\b.*\bform\b|\bform\b.*\b(?:fill|submit|fields|answers|questions|options)\b",
            low,
        )
    )


def _is_form_analysis_only(prompt: str) -> bool:
    """
    Return True when the user explicitly requests read-only form analysis/inspection
    (listing questions, options, types, required status) without filling or submitting.
    """
    low = (prompt or "").lower()
    explicit_no_fill = bool(
        re.search(
            r"\b(?:do\s+not\s+fill|don't\s+fill|without\s+filling|read[\s-]?only|analysis[\s-]?only|inspect[\s-]?only)\b",
            low,
        )
    )
    if explicit_no_fill:
        return True
    has_analysis_verb = bool(
        re.search(
            r"\b(?:analy[sz]e|inspect|audit|list|extract|summari[sz]e|describe|read|show|check)\b",
            low,
        )
    )
    has_fill_verb = bool(
        re.search(
            r"\b(?:fill(?:\s+out|\s+in)?|submit|complete|answer|enter\s+details|send\s+response)\b",
            low,
        )
    )
    return has_analysis_verb and not has_fill_verb


def _extract_urls(text: str) -> List[str]:
    return re.findall(r"https?://[^\s\"'<>]+", text or "", flags=re.IGNORECASE)


def _is_placeholder_url(url: str) -> bool:
    low = (url or "").strip().lower()
    return any(pat in low for pat in _PLACEHOLDER_URL_PATTERNS)


ALLOWED_CROSS_WEBSITE_ACTIONS = frozenset(
    {"navigate", "click", "type", "select", "scroll", "wait", "extract", "verify", "assert"}
)


def sanitize_cross_website_plan(
    plan: TaskExecutionPlan, objective: str
) -> tuple[TaskExecutionPlan, List[str]]:
    """Strip Excel, Gmail, and non-comparison actions from a Cross-Website plan."""
    disallowed = [
        s.action_type
        for s in plan.ordered_steps
        if s.action_type not in ALLOWED_CROSS_WEBSITE_ACTIONS or _is_excel_step(s)
    ]
    raw_allowed = [
        s
        for s in plan.ordered_steps
        if s.action_type in ALLOWED_CROSS_WEBSITE_ACTIONS and not _is_excel_step(s)
    ]
    sanitized_steps = [
        s.model_copy(update={"step_number": idx})
        for idx, s in enumerate(raw_allowed, 1)
    ]
    if not sanitized_steps:
        sanitized_steps = [
            PlannedStep(
                step_number=1,
                action_type="extract",
                target_description="body",
                expected_outcome=objective,
                verification_criteria="Extracted comparison data",
            )
        ]
    sanitized_plan = TaskExecutionPlan(
        task_objective=plan.task_objective,
        ordered_steps=sanitized_steps,
        verification_criteria=plan.verification_criteria,
        provider=plan.provider,
        model=plan.model,
    )
    return sanitized_plan, disallowed


def _get_structured_records(structured: Any) -> List[Dict[str, Any]]:
    """Safely read records from either a StructuredExtractionResult model/dataclass or a dict."""
    if structured is None:
        return []
    if isinstance(structured, dict):
        recs = structured.get("records")
        return list(recs) if isinstance(recs, list) else []
    recs = getattr(structured, "records", None)
    return list(recs) if isinstance(recs, list) else []


def _get_structured_requested_count(structured: Any) -> Optional[int]:
    if structured is None:
        return None
    if isinstance(structured, dict):
        val = structured.get("requested_count")
        return int(val) if isinstance(val, int) else None
    val = getattr(structured, "requested_count", None)
    return int(val) if isinstance(val, int) else None


def _get_structured_type(structured: Any) -> str:
    if structured is None:
        return "generic"
    if isinstance(structured, dict):
        return str(structured.get("type") or "generic")
    return str(getattr(structured, "type", None) or "generic")


def _dump_structured(
    structured: Any,
    generated_file_meta: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Serialize StructuredExtractionResult or dict while preserving generated_file metadata."""
    if structured is None and generated_file_meta is None:
        return None
    if structured is None:
        payload: Dict[str, Any] = {}
    elif isinstance(structured, dict):
        payload = dict(structured)
    elif hasattr(structured, "model_dump"):
        payload = structured.model_dump(mode="json")
    else:
        payload = {
            "type": _get_structured_type(structured),
            "records": _get_structured_records(structured),
            "total_extracted": len(_get_structured_records(structured)),
            "requested_count": _get_structured_requested_count(structured),
            "warnings": list(getattr(structured, "warnings", []) or []),
        }
    if generated_file_meta is not None:
        payload["generated_file"] = dict(generated_file_meta)
    return payload


def _map_record_value_for_header(rec: Dict[str, Any], header: str) -> Any:
    """Map an extracted record field to its matching Excel column header without type confusion."""
    h = (header or "").strip().lower()
    if any(k in h for k in ("url", "link", "href", "website")):
        url_val = normalize_url_value(rec.get("url") or rec.get("product_url") or rec.get("website"))
        return url_val or "N/A"
    if any(k in h for k in ("rating", "star", "score")):
        rat_val = normalize_rating_value(rec.get("rating") or rec.get("stars"))
        return rat_val or "N/A"
    if any(k in h for k in ("review", "reviews", "review_count")):
        rev_val = normalize_review_count_value(rec.get("review_count") or rec.get("reviews"))
        return rev_val or "N/A"
    if any(k in h for k in ("price", "cost", "amount", "mrp")):
        raw_p = rec.get("mrp") if "mrp" in h else (rec.get("price") or rec.get("current_price") or rec.get("selling_price"))
        if raw_p is None or (isinstance(raw_p, str) and raw_p.strip().lower().startswith(("http://", "https://"))):
            return "N/A"
        cur = str(rec.get("currency") or "").strip()
        if isinstance(raw_p, (int, float)) and cur:
            return f"{cur}{raw_p:g}"
        return sanitize_missing_value(raw_p, "N/A")
    if any(k in h for k in ("avail", "stock")):
        return sanitize_missing_value(rec.get("availability"), "N/A")
    if any(k in h for k in ("desc", "summary", "snippet")):
        return sanitize_missing_value(rec.get("description") or rec.get("summary"), "N/A")
    if any(k in h for k in ("title", "name", "product", "item", "company", "headline")):
        return sanitize_missing_value(
            rec.get("title") or rec.get("product_name") or rec.get("company_name") or rec.get("headline") or rec.get("name"),
            "N/A",
        )
    return sanitize_missing_value(rec.get(header) or rec.get(h), "N/A")


def _sanitize_excel_write_values(values: Any) -> Any:
    """Ensure missing/#N/A placeholders are safely converted to 'N/A' before Excel write."""
    if isinstance(values, list):
        return [_sanitize_excel_write_values(row) for row in values]
    if isinstance(values, str) and values.strip().upper() == "#N/A":
        return "N/A"
    return values


def _is_excel_step(step: PlannedStep) -> bool:
    return step.action_type.startswith("excel_")


def _parse_excel_input(raw_value: Optional[str], target_range: str = "") -> Any:
    if raw_value is None:
        return ""
    stripped = raw_value.strip()
    if (stripped.startswith("[") and stripped.endswith("]")) or (
        stripped.startswith("{") and stripped.endswith("}")
    ):
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            pass
    if ":" in target_range and (";" in stripped or "\n" in stripped or "," in stripped):
        row_sep = "\n" if "\n" in stripped else ";"
        raw_rows = [r.strip() for r in stripped.split(row_sep) if r.strip()]
        parsed_rows = [
            [c.strip() for c in row.split(",")]
            for row in raw_rows
        ]
        return parsed_rows
    if re.fullmatch(r"-?\d+", stripped):
        return int(stripped)
    if re.fullmatch(r"-?\d+\.\d+", stripped):
        return float(stripped)
    return raw_value


def _expand_written_cells(cell_or_range: str, value: Any) -> Dict[str, Any]:
    """Map an A1, A1:D4, or Sheet!A1:D4 range + written value(s) into {coord: value} for verification."""
    cleaned = cell_or_range.strip()
    sheet_prefix = ""
    if "!" in cleaned:
        raw_sheet, range_part = cleaned.rsplit("!", 1)
        raw_sheet = raw_sheet.strip()
        if raw_sheet.startswith("'") and raw_sheet.endswith("'") and len(raw_sheet) >= 2:
            raw_sheet = raw_sheet[1:-1].replace("''", "'").strip()
        if raw_sheet:
            sheet_prefix = f"{raw_sheet}!"
        cleaned = range_part.strip()

    start_coord = cleaned.split(":")[0]
    m = re.match(r"^([A-Za-z]+)([1-9][0-9]*)$", start_coord)
    if not m:
        return {}
    start_col = column_index_from_string(m.group(1).upper())
    start_row = int(m.group(2))

    if isinstance(value, list):
        if value and not isinstance(value[0], list):
            rows: List[List[Any]] = [value]
        else:
            rows = value
        out: Dict[str, Any] = {}
        for r_idx, row in enumerate(rows):
            if not isinstance(row, (list, tuple)):
                out[f"{sheet_prefix}{get_column_letter(start_col)}{start_row + r_idx}"] = row
            else:
                for c_idx, cell_val in enumerate(row):
                    out[f"{sheet_prefix}{get_column_letter(start_col + c_idx)}{start_row + r_idx}"] = cell_val
        return out
    return {f"{sheet_prefix}{start_coord.upper()}": value}


class TaskOrchestrator:
    """
    Coordinates end-to-end autonomous task execution:
    Natural-language prompt -> AIProviderRouter (Gemini -> Groq) -> PlaywrightBrowserEngine / ExcelAutomationEngine.
    Never fabricates plans or execution results.
    """

    def __init__(
        self,
        ai_router: AIProviderRouter,
        browser_engine: PlaywrightBrowserEngine,
        excel_engine: Optional[ExcelAutomationEngine] = None,
        form_engine: Optional[UniversalFormEngine] = None,
        gmail_service: Optional[GmailService] = None,
        browser_use_engine: Optional[BrowserUseEngine] = None,
        extension_bridge: Optional[ExtensionBridge] = None,
    ) -> None:
        self.ai_router = ai_router
        self.browser_engine = browser_engine
        self.browser_use_engine = browser_use_engine or BrowserUseEngine()
        self.extension_bridge = extension_bridge or get_extension_bridge()
        self.excel_engine = excel_engine or get_excel_engine()
        self.form_engine = form_engine or UniversalFormEngine()
        self.gmail_service = gmail_service or get_gmail_service()
        # Bind per-task Excel state to the engine instance so state survives across
        # FastAPI requests (e.g. pause for approval -> approve_and_resume).
        if not hasattr(self.excel_engine, "_task_sessions"):
            self.excel_engine._task_sessions = {}
        if not hasattr(self.excel_engine, "_task_written"):
            self.excel_engine._task_written = {}
        if not hasattr(self.excel_engine, "_task_paths"):
            self.excel_engine._task_paths = {}
        if not hasattr(self.excel_engine, "_task_sheets"):
            self.excel_engine._task_sheets = {}
        self._task_excel_sessions: Dict[str, str] = self.excel_engine._task_sessions
        self._task_excel_written: Dict[str, Dict[str, Any]] = self.excel_engine._task_written
        self._task_excel_paths: Dict[str, Path] = self.excel_engine._task_paths
        self._task_excel_sheets: Dict[str, Optional[str]] = self.excel_engine._task_sheets

    @staticmethod
    def _reattach_task(db: Session, task: Task) -> Task:
        """Re-attach a detached Task instance after release_db_session(db) preserving the caller's reference."""
        if task in db:
            return task
        try:
            db.add(task)
            return task
        except Exception:
            return db.merge(task)

    def _add_log(
        self,
        db: Session,
        task_id: str,
        level: str,
        source: str,
        message: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        db.add(
            ExecutionLog(
                task_id=task_id,
                level=level,
                source=source,
                message=message,
                metadata_json=metadata,
            )
        )

    async def plan_task(self, db: Session, task: Task) -> Task:
        """Generate and persist a validated TaskExecutionPlan for a queued task."""
        if task.status == "cancelled":
            raise AppError("Cannot plan a cancelled task.", status.HTTP_409_CONFLICT)

        if _is_gmail_task(task.prompt):
            task.status = "planning"
            task.started_at = task.started_at or datetime.now(timezone.utc)
            plan = TaskExecutionPlan(
                task_objective="Compose Gmail message, preview with operator, and send after explicit approval",
                ordered_steps=[
                    PlannedStep(
                        step_number=1,
                        action_type="extract",
                        target_description="Compose Gmail draft & verify recipient",
                        expected_outcome="Email draft generated with recipient, subject, and body",
                        verification_criteria="Valid recipient email, subject, and body prepared",
                    ),
                    PlannedStep(
                        step_number=2,
                        action_type="click",
                        target_description="Approve & Send email via Gmail API",
                        expected_outcome="Email sent via official Gmail API after operator approval",
                        verification_criteria="Gmail API returns sent message ID",
                    ),
                ],
                verification_criteria=[
                    "Gmail account connected via Google OAuth 2.0",
                    "Editable email preview approved by operator before sending",
                    "Official Gmail API confirms message delivery",
                ],
            )
            task.plan_json = plan.model_dump(mode="json")
            task.steps.clear()
            for p_step in plan.ordered_steps:
                task.steps.append(
                    TaskExecutionStep(
                        task_id=task.id,
                        step_index=p_step.step_number,
                        action=p_step.action_type,
                        target=p_step.target_description,
                        status="pending",
                        note=p_step.expected_outcome,
                    )
                )
            task.status = "queued"
            self._add_log(db, task.id, "INFO", "gmail", "Generated 2-step Gmail approval workflow.")
            db.commit()
            db.refresh(task)
            return task

        is_google_form = _is_google_form_task(task.prompt, task.target_url)
        provided_urls = [
            u
            for u in _extract_urls(f"{task.target_url or ''} {task.prompt}")
            if not _is_placeholder_url(u)
        ]
        if is_google_form and not provided_urls:
            msg = (
                "A real Google Form URL (e.g. https://docs.google.com/forms/... or "
                "https://forms.gle/...) is required before planning. Please provide the exact form URL."
            )
            task.status = "paused"
            task.error_message = msg
            self._add_log(db, task.id, "INFO", "orchestrator", msg)
            db.commit()
            db.refresh(task)
            return task

        if is_google_form and provided_urls and not task.target_url:
            task.target_url = provided_urls[0]

        task.status = "planning"
        task.started_at = task.started_at or datetime.now(timezone.utc)
        self._add_log(db, task.id, "INFO", "ai_router", "Generating execution plan.")
        db.commit()

        context: Dict[str, Any] = {"mode": task.mode, "max_steps": task.max_steps}
        if task.target_url:
            context["target_url"] = task.target_url
        prompt_text = task.prompt
        db.commit()
        release_db_session(db)

        try:
            plan = await self.ai_router.plan_task(prompt_text, context=context)
        except AIProviderError as exc:
            task = self._reattach_task(db, task)
            task.status = "failed"
            task.completed_at = datetime.now(timezone.utc)
            task.error_message = exc.message
            self._add_log(db, task.id, "ERROR", "ai_router", exc.message)
            db.commit()
            db.refresh(task)
            return task

        task = self._reattach_task(db, task)

        # Reject or replace any fabricated placeholder URLs generated by the planner
        for step in plan.ordered_steps:
            if step.action_type == "navigate":
                if _is_placeholder_url(step.target_description):
                    if provided_urls:
                        step.target_description = provided_urls[0]
                    else:
                        msg = (
                            f"Planner generated a placeholder URL ('{step.target_description}'). "
                            "Please provide a real URL to continue."
                        )
                        task.status = "paused"
                        task.error_message = msg
                        self._add_log(db, task.id, "WARNING", "orchestrator", msg)
                        db.commit()
                        db.refresh(task)
                        return task
                elif is_google_form and provided_urls:
                    # Preserve exact user-provided Google Form URL verbatim
                    step.target_description = provided_urls[0]

        if len(plan.ordered_steps) > task.max_steps:
            msg = (
                f"Generated plan has {len(plan.ordered_steps)} steps, "
                f"exceeding max_steps={task.max_steps}."
            )
            task.status = "failed"
            task.completed_at = datetime.now(timezone.utc)
            task.error_message = msg
            self._add_log(db, task.id, "ERROR", "orchestrator", msg)
            db.commit()
            db.refresh(task)
            return task

        task.plan_json = plan.model_dump(mode="json")
        task.steps.clear()
        db.flush()

        for planned in plan.ordered_steps:
            db.add(
                TaskExecutionStep(
                    task_id=task.id,
                    step_index=planned.step_number,
                    action=planned.action_type,
                    target=planned.target_description,
                    status="pending",
                    note=planned.expected_outcome,
                )
            )

        task.verifications_json = [
            {
                "id": f"ver-{uuid.uuid4().hex[:8]}",
                "label": criterion,
                "type": "assertion",
                "status": "pending",
                "detail": "Awaiting browser execution",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
            for criterion in plan.verification_criteria
        ]
        self._add_log(
            db,
            task.id,
            "INFO",
            "ai_router",
            f"Plan generated by '{plan.provider}' ({plan.model}).",
            {"provider": plan.provider, "model": plan.model, "step_count": len(plan.ordered_steps)},
        )
        db.commit()
        db.refresh(task)
        return task

    async def run_task(
        self,
        db: Session,
        task: Task,
        approved_steps: Optional[Set[int]] = None,
        start_from_step: int = 1,
    ) -> Task:
        """
        Execute a task end-to-end with guaranteed lifecycle finalization so tasks
        never remain stuck in 'running' or leave verification assertions 'pending'.
        """
        started_perf = time.perf_counter()
        try:
            return await self._run_task_core(
                db,
                task,
                approved_steps=approved_steps,
                start_from_step=start_from_step,
            )
        except Exception as exc:
            logger.exception("Unhandled task execution failure for %s: %s", getattr(task, "id", "?"), exc)
            try:
                task = self._reattach_task(db, task)
                if task.status in ("running", "planning", "queued"):
                    plan_obj = None
                    if task.plan_json:
                        try:
                            plan_obj = TaskExecutionPlan.model_validate(task.plan_json)
                        except Exception:
                            plan_obj = None
                    if task.session_id:
                        await self._cleanup_session(db, task.session_id)
                    return self._finalize_unhandled_failure(
                        db,
                        task,
                        plan_obj,
                        f"Task execution failed unexpectedly: {exc}",
                        started_perf,
                    )
            except Exception as finalize_exc:
                logger.error("Failed to finalize failed task state: %s", finalize_exc)
            raise

    async def _run_task_core(
        self,
        db: Session,
        task: Task,
        approved_steps: Optional[Set[int]] = None,
        start_from_step: int = 1,
    ) -> Task:
        """
        Execute a task end-to-end: plan if needed, then execute steps sequentially
        in Playwright while enforcing human approval gates and failure stops.
        """
        if task.status == "cancelled":
            return task

        selected_engine = (getattr(task, "browser_engine", "playwright") or "playwright").strip().lower()
        self._add_log(
            db,
            task.id,
            "INFO",
            "orchestrator",
            f"Selected browser engine '{selected_engine}' (start_from_step={start_from_step}, mode={task.mode}).",
            {"browser_engine": selected_engine, "start_from_step": start_from_step, "mode": task.mode},
        )
        db.commit()

        if start_from_step == 1:
            from app.services.cross_website import (
                detect_cross_website_intent,
                validate_cross_website_urls,
            )

            cw_match = detect_cross_website_intent(
                task.prompt or "",
                mode=task.mode,
                structured_results=task.structured_results_json,
            )
            if cw_match is not None:
                cw_objective, cw_raw_urls = cw_match
                try:
                    cw_urls = validate_cross_website_urls(cw_raw_urls)
                except ValueError:
                    cw_urls = []
                if len(cw_urls) >= 2:
                    task.mode = "cross_website"
                    preplanned = (
                        TaskExecutionPlan.model_validate(task.plan_json)
                        if task.plan_json
                        else None
                    )
                    await self.run_cross_website_task(
                        db=db,
                        task=task,
                        objective=cw_objective,
                        urls=cw_urls,
                        preplanned_plan=preplanned,
                    )
                    db.refresh(task)
                    return task

            if (
                (getattr(task, "browser_engine", "playwright") or "playwright") == "browser_use"
                and task.mode == "autonomous"
                and not _is_gmail_task(task.prompt)
                and not _is_form_task(task.prompt, task.target_url)
                and not any(
                    kw in (task.prompt or "").lower()
                    for kw in ("excel", "spreadsheet", "workbook", ".xlsx")
                )
            ):
                handled_task = await self._run_browser_use_task(db, task)
                if handled_task is not None:
                    return handled_task

            if (
                (getattr(task, "browser_engine", "playwright") or "playwright") == "chrome_extension"
                and not _is_gmail_task(task.prompt)
                and not _is_form_task(task.prompt, task.target_url)
            ):
                return await self._run_chrome_extension_task(
                    db,
                    task,
                    approved_steps=approved_steps,
                    start_from_step=start_from_step,
                )

        if (
            start_from_step > 1
            and (getattr(task, "browser_engine", "playwright") or "playwright") == "chrome_extension"
        ):
            return await self._run_chrome_extension_task(
                db,
                task,
                approved_steps=approved_steps,
                start_from_step=start_from_step,
            )

        if task.plan_json is None:
            task = await self.plan_task(db, task)
            if task.status in ("failed", "cancelled") or task.plan_json is None:
                return task

        plan = TaskExecutionPlan.model_validate(task.plan_json)
        approved: Set[int] = set(task.approved_steps_json or [])
        if approved_steps:
            approved.update(approved_steps)
        task.approved_steps_json = sorted(approved)

        task.status = "running"
        task.pending_approval_step = None
        task.error_message = None
        db.commit()

        steps_to_run: List[PlannedStep] = [
            s for s in plan.ordered_steps if s.step_number >= start_from_step
        ]
        if _is_gmail_task(task.prompt):
            return await self._run_gmail_pipeline(
                db=db,
                task=task,
                plan=plan,
                approved_send=(2 in approved and start_from_step >= 2),
            )

        needs_browser = any(not _is_excel_step(s) for s in steps_to_run)

        session_id = task.session_id
        created_new_session = False
        if needs_browser:
            if session_id:
                try:
                    self.browser_engine.get_session(session_id)
                except BrowserSessionNotFoundError:
                    session_id = None

            if not session_id:
                created_new_session = True
                task_id_val = task.id
                task_headless_val = task.headless
                db.commit()
                release_db_session(db)
                try:
                    handle = await self.browser_engine.create_session(
                        headless=task_headless_val,
                        label=f"Task {task_id_val}",
                    )
                except Exception as exc:
                    task = self._reattach_task(db, task)
                    msg = f"Failed to start browser session: {exc}"
                    task.status = "failed"
                    task.completed_at = datetime.now(timezone.utc)
                    task.error_message = msg
                    task.verifications_json = self._build_verifications(
                        plan, task.steps, passed=False, failure_reason=msg
                    )
                    self._add_log(db, task.id, "ERROR", "browser_engine", msg)
                    db.commit()
                    db.refresh(task)
                    return task

                session_id = handle.id
                task = self._reattach_task(db, task)
                task.session_id = session_id
                db.add(
                    BrowserSession(
                        id=handle.id,
                        label=handle.label,
                        engine=handle.engine,
                        status=handle.status,
                        current_url=handle.current_url,
                        page_title=handle.page_title,
                        viewport=handle.viewport,
                        last_heartbeat=handle.last_heartbeat,
                    )
                )
                db.commit()
        else:
            session_id = None

        started_perf = time.perf_counter()
        if (
            start_from_step > 1
            and created_new_session
            and session_id is not None
            and steps_to_run
            and steps_to_run[0].action_type != "navigate"
            and not _is_excel_step(steps_to_run[0])
            and not _is_form_task(task.prompt, task.target_url)
        ):
            restore_url = task.target_url
            if not restore_url:
                for prev_step in reversed(plan.ordered_steps):
                    if (
                        prev_step.step_number < start_from_step
                        and prev_step.action_type == "navigate"
                        and prev_step.target_description.strip().startswith(
                            ("http://", "https://", "file://")
                        )
                    ):
                        restore_url = prev_step.target_description.strip()
                        break
            if restore_url:
                try:
                    await self.browser_engine.navigate_session(session_id, restore_url)
                    self._add_log(
                        db,
                        task.id,
                        "INFO",
                        "step_replay",
                        f"Restored browser URL '{restore_url}' before replaying from step {start_from_step}.",
                        {"start_from_step": start_from_step, "restore_url": restore_url},
                    )
                    db.commit()
                except BrowserEngineError as exc:
                    elapsed = int((time.perf_counter() - started_perf) * 1000)
                    msg = f"Failed to restore browser URL '{restore_url}' for step {start_from_step}: {exc.message}"
                    task.status = "failed"
                    task.completed_at = datetime.now(timezone.utc)
                    task.duration_ms = (task.duration_ms or 0) + elapsed
                    task.error_message = msg
                    task.verifications_json = self._build_verifications(
                        plan, task.steps, passed=False, failure_reason=msg
                    )
                    self._add_log(db, task.id, "ERROR", "step_replay", msg)
                    await self._cleanup_session(db, session_id)
                    self._cleanup_excel_session(task.id)
                    db.commit()
                    db.refresh(task)
                    return task

        if _is_form_task(task.prompt, task.target_url) and session_id is not None:
            if start_from_step == 1:
                return await self._run_google_form_pipeline(
                    db=db,
                    task=task,
                    plan=plan,
                    session_id=session_id,
                    started_perf=started_perf,
                )
            return await self._resume_google_form_submit(
                db=db,
                task=task,
                session_id=session_id,
                step_number=start_from_step,
                approved_steps=approved,
                started_perf=started_perf,
            )

        extracted_items: List[Any] = list(task.extracted_data_json or []) if start_from_step > 1 else []
        merged_structured: Optional[StructuredExtractionResult] = (
            StructuredExtractionResult.model_validate(task.structured_results_json)
            if start_from_step > 1 and task.structured_results_json and "records" in (task.structured_results_json or {})
            else None
        )
        generated_file_meta: Optional[Dict[str, Any]] = (
            dict(task.structured_results_json.get("generated_file"))
            if start_from_step > 1
            and isinstance(task.structured_results_json, dict)
            and isinstance(task.structured_results_json.get("generated_file"), dict)
            else None
        )
        step_by_index = {s.step_index: s for s in task.steps}

        for planned_step in steps_to_run:
            db.refresh(task)
            if task.status == "cancelled":
                await self._cleanup_session(db, session_id)
                self._cleanup_excel_session(task.id)
                return task

            db_step = step_by_index.get(planned_step.step_number)
            if db_step is not None:
                db_step.status = "running"
                db.commit()

            if _is_excel_step(planned_step):
                if (task.prompt or "").startswith("[Cross-Website]"):
                    msg = f"Disallowed Excel action '{planned_step.action_type}' rejected in Cross-Website mode."
                    if db_step is not None:
                        db_step.status = "failed"
                        db_step.note = msg
                    task.status = "failed"
                    task.completed_at = datetime.now(timezone.utc)
                    task.error_message = msg
                    self._add_log(db, task.id, "ERROR", "cross_website", msg)
                    await self._cleanup_session(db, session_id)
                    db.commit()
                    db.refresh(task)
                    return task
                approval_reason = self._requires_excel_approval(task.id, planned_step)
                if approval_reason and planned_step.step_number not in approved:
                    elapsed = int((time.perf_counter() - started_perf) * 1000)
                    if db_step is not None:
                        db_step.status = "awaiting_approval"
                        db_step.note = approval_reason
                    task.status = "awaiting_approval"
                    task.pending_approval_step = planned_step.step_number
                    task.duration_ms = (task.duration_ms or 0) + elapsed
                    if merged_structured is not None:
                        task.extracted_data_json = _get_structured_records(merged_structured)
                        task.structured_results_json = _dump_structured(merged_structured, generated_file_meta)
                    else:
                        task.extracted_data_json = extracted_items
                    task.error_message = approval_reason
                    self._add_log(
                        db,
                        task.id,
                        "INFO",
                        "approval_gate",
                        approval_reason,
                        {"step_number": planned_step.step_number},
                    )
                    db.commit()
                    db.refresh(task)
                    return task

                try:
                    excel_note, excel_data = self._execute_excel_step(
                        task.id,
                        planned_step,
                        merged_structured=merged_structured,
                    )
                    if planned_step.action_type == "excel_save":
                        saved_path = self._task_excel_paths.get(task.id)
                        if saved_path is not None:
                            from app.services.generated_files import persist_generated_excel

                            gen_file = persist_generated_excel(db, task, saved_path)
                            if gen_file is not None:
                                generated_file_meta = {
                                    "id": gen_file.id,
                                    "originalFilename": gen_file.original_filename,
                                    "fileType": gen_file.file_type,
                                    "sizeBytes": gen_file.size_bytes,
                                    "storageStatus": gen_file.storage_status,
                                    "createdAt": gen_file.created_at.isoformat(),
                                }
                                task.structured_results_json = _dump_structured(
                                    merged_structured, generated_file_meta
                                )
                                if gen_file.storage_status == "stored_supabase":
                                    excel_note = (
                                        f"Saved workbook '{gen_file.original_filename}' "
                                        f"to persistent storage (Generated Files)."
                                    )
                except (ExcelEngineError, AppError) as exc:
                    elapsed = int((time.perf_counter() - started_perf) * 1000)
                    if db_step is not None:
                        db_step.status = "failed"
                        db_step.duration_ms = elapsed
                        db_step.note = exc.message
                    task.status = "failed"
                    task.completed_at = datetime.now(timezone.utc)
                    task.duration_ms = (task.duration_ms or 0) + elapsed
                    task.error_message = exc.message
                    task.extracted_data_json = extracted_items
                    task.verifications_json = self._build_verifications(
                        plan, task.steps, passed=False, failure_reason=exc.message
                    )
                    self._add_log(db, task.id, "ERROR", "excel_engine", exc.message)
                    await self._cleanup_session(db, session_id)
                    self._cleanup_excel_session(task.id)
                    db.commit()
                    db.refresh(task)
                    return task

                if excel_data:
                    extracted_items.extend(excel_data)
                if db_step is not None:
                    db_step.status = "completed"
                    db_step.note = excel_note
                self._add_log(
                    db,
                    task.id,
                    "INFO",
                    "excel_engine",
                    excel_note,
                    {"step_number": planned_step.step_number, "action": planned_step.action_type},
                )
                db.commit()
                continue

            if planned_step.action_type in ("verify", "assert") and self._is_extracted_data_verification(
                planned_step, merged_structured
            ):
                ver_ok, ver_note = self._verify_structured_step(
                    planned_step, task.prompt, merged_structured
                )
                if not ver_ok:
                    elapsed = int((time.perf_counter() - started_perf) * 1000)
                    if db_step is not None:
                        db_step.status = "failed"
                        db_step.duration_ms = elapsed
                        db_step.note = ver_note
                    task.status = "failed"
                    task.completed_at = datetime.now(timezone.utc)
                    task.duration_ms = (task.duration_ms or 0) + elapsed
                    task.error_message = ver_note
                    if merged_structured is not None:
                        task.extracted_data_json = _get_structured_records(merged_structured)
                        task.structured_results_json = _dump_structured(merged_structured, generated_file_meta)
                    else:
                        task.extracted_data_json = extracted_items
                    task.verifications_json = self._build_verifications(
                        plan, task.steps, passed=False, failure_reason=ver_note
                    )
                    self._add_log(db, task.id, "ERROR", "verification", ver_note)
                    await self._cleanup_session(db, session_id)
                    self._cleanup_excel_session(task.id)
                    db.commit()
                    db.refresh(task)
                    return task

                if db_step is not None:
                    db_step.status = "completed"
                    db_step.note = ver_note
                self._add_log(
                    db,
                    task.id,
                    "INFO",
                    "verification",
                    ver_note,
                    {"step_number": planned_step.step_number},
                )
                db.commit()
                continue

            task_prompt_val = task.prompt
            db.commit()
            release_db_session(db)
            try:
                step_result: StepExecutionResult = await self.browser_engine.execute_step(
                    session_id=session_id,
                    step=planned_step,
                    approved=planned_step.step_number in approved,
                    instruction=task_prompt_val,
                )
            except BrowserEngineError as exc:
                task = self._reattach_task(db, task)
                step_by_index = {s.step_index: s for s in task.steps}
                db_step = step_by_index.get(planned_step.step_number)
                elapsed = int((time.perf_counter() - started_perf) * 1000)
                if db_step is not None:
                    db_step.status = "failed"
                    db_step.duration_ms = elapsed
                    db_step.note = exc.message
                task.status = "failed"
                task.completed_at = datetime.now(timezone.utc)
                task.duration_ms = (task.duration_ms or 0) + elapsed
                task.error_message = exc.message
                if merged_structured is not None:
                    task.extracted_data_json = _get_structured_records(merged_structured)
                    task.structured_results_json = _dump_structured(merged_structured, generated_file_meta)
                else:
                    task.extracted_data_json = extracted_items
                task.verifications_json = self._build_verifications(
                    plan, task.steps, passed=False, failure_reason=exc.message
                )
                self._add_log(db, task.id, "ERROR", "browser_engine", exc.message)
                await self._cleanup_session(db, session_id)
                self._cleanup_excel_session(task.id)
                db.commit()
                db.refresh(task)
                return task

            task = self._reattach_task(db, task)
            step_by_index = {s.step_index: s for s in task.steps}
            db_step = step_by_index.get(planned_step.step_number)
            if step_result.status == "login_required":
                elapsed = int((time.perf_counter() - started_perf) * 1000)
                has_next_step = any(
                    s.step_number > planned_step.step_number for s in plan.ordered_steps
                )
                resume_step = (
                    planned_step.step_number + 1
                    if planned_step.action_type == "navigate" and has_next_step
                    else planned_step.step_number
                )
                if db_step is not None:
                    db_step.status = (
                        "completed"
                        if planned_step.action_type == "navigate" and has_next_step
                        else "login_required"
                    )
                    db_step.note = step_result.approval_reason
                task.status = "login_required"
                task.pending_approval_step = resume_step
                task.duration_ms = (task.duration_ms or 0) + elapsed
                base_structured = (
                    _dump_structured(merged_structured, generated_file_meta)
                    if merged_structured is not None
                    else dict(task.structured_results_json or {})
                )
                base_structured["login_context"] = {
                    "login_url": step_result.current_url,
                    "resume_step": resume_step,
                    "reason": step_result.approval_reason,
                }
                task.structured_results_json = base_structured
                if merged_structured is not None:
                    task.extracted_data_json = _get_structured_records(merged_structured)
                else:
                    task.extracted_data_json = extracted_items
                task.error_message = step_result.approval_reason
                self._add_log(
                    db,
                    task.id,
                    "INFO",
                    "auth_gate",
                    step_result.approval_reason or "Login Required: waiting for user authentication.",
                    {"step_number": planned_step.step_number, "resume_step": resume_step, "url": step_result.current_url},
                )
                db.commit()
                db.refresh(task)
                return task

            if step_result.status == "awaiting_approval":
                elapsed = int((time.perf_counter() - started_perf) * 1000)
                if db_step is not None:
                    db_step.status = "awaiting_approval"
                    db_step.note = step_result.approval_reason
                task.status = "awaiting_approval"
                task.pending_approval_step = planned_step.step_number
                task.duration_ms = (task.duration_ms or 0) + elapsed
                if merged_structured is not None:
                    task.extracted_data_json = _get_structured_records(merged_structured)
                    task.structured_results_json = _dump_structured(merged_structured, generated_file_meta)
                else:
                    task.extracted_data_json = extracted_items
                task.error_message = step_result.approval_reason
                self._add_log(
                    db,
                    task.id,
                    "INFO",
                    "approval_gate",
                    step_result.approval_reason or "Awaiting human approval",
                    {"step_number": planned_step.step_number},
                )
                db.commit()
                db.refresh(task)
                return task

            if step_result.structured_extraction is not None:
                se = step_result.structured_extraction
                if merged_structured is None:
                    merged_structured = se
                elif (
                    planned_step.target_description.strip().lower() in ("#description", "description")
                    and merged_structured.records
                    and len(se.records) == 1
                    and not se.records[0].get("url")
                ):
                    desc_text = str(
                        se.records[0].get("title") or se.records[0].get("description") or ""
                    ).strip()
                    self._attach_description_to_next_video(
                        merged_structured.records, desc_text
                    )
                else:
                    combined = deduplicate_records(merged_structured.records + se.records)
                    if any(r.get("article_title") and r.get("summary") for r in combined):
                        combined = [
                            r
                            for r in combined
                            if not (r.get("article_title") and r.get("summary") is None)
                        ]
                    req_cnt = merged_structured.requested_count or se.requested_count
                    if req_cnt is not None:
                        combined = combined[:req_cnt]
                    combined_warnings = [
                        w
                        for w in dict.fromkeys(merged_structured.warnings + se.warnings)
                        if not re.match(r"^Requested \d+ records?, but only \d+ were extracted\.$", w)
                    ]
                    if req_cnt is not None and len(combined) < req_cnt:
                        combined_warnings.append(
                            f"Requested {req_cnt} records, but only {len(combined)} were extracted."
                        )
                    merged_structured = StructuredExtractionResult(
                        type=se.type if merged_structured.type == "generic" else merged_structured.type,
                        records=combined,
                        total_extracted=len(combined),
                        requested_count=req_cnt,
                        warnings=combined_warnings,
                    )

            if step_result.extracted_data:
                extracted_items.extend(step_result.extracted_data)

            if db_step is not None:
                db_step.status = "completed"
                db_step.duration_ms = step_result.duration_ms
                if step_result.structured_extraction is not None:
                    base_note = (
                        f"Extracted {step_result.structured_extraction.total_extracted} "
                        f"{step_result.structured_extraction.type} record(s)."
                    )
                elif step_result.extracted_data:
                    base_note = f"Extracted {len(step_result.extracted_data)} item(s)."
                else:
                    base_note = step_result.page_title or planned_step.expected_outcome
                if step_result.recovery_notes:
                    recovery_summary = "; ".join(step_result.recovery_notes)
                    db_step.note = f"{base_note} [Adaptive Recovery: {recovery_summary}]"
                    self._add_log(
                        db,
                        task.id,
                        "INFO",
                        "adaptive_recovery",
                        f"Step {planned_step.step_number} recovered: {recovery_summary}",
                        {"step_number": planned_step.step_number, "action": planned_step.action_type},
                    )
                else:
                    db_step.note = base_note

            if step_result.current_url and not task.target_url:
                task.target_url = step_result.current_url

            db.commit()

        # Verify extraction completeness & Excel persistence before marking completed
        elapsed = int((time.perf_counter() - started_perf) * 1000)
        task.completed_at = datetime.now(timezone.utc)
        task.duration_ms = (task.duration_ms or 0) + elapsed

        has_excel_steps = any(_is_excel_step(s) for s in plan.ordered_steps)
        saved_excel_path = self._task_excel_paths.get(task.id)
        written_cells = dict(self._task_excel_written.get(task.id, {}))
        active_sheet = self._task_excel_sheets.get(task.id)

        # Close COM session before independent openpyxl verification on disk
        self._cleanup_excel_session(task.id)

        # Ensure any saved workbook on disk is registered in Generated Files even if verification fails later
        if saved_excel_path is not None and saved_excel_path.is_file() and saved_excel_path.stat().st_size > 0:
            try:
                from app.services.generated_files import persist_generated_excel

                gen_file = persist_generated_excel(db, task, saved_excel_path)
                if gen_file is not None:
                    generated_file_meta = {
                        "id": gen_file.id,
                        "originalFilename": gen_file.original_filename,
                        "fileType": gen_file.file_type,
                        "sizeBytes": gen_file.size_bytes,
                        "storageStatus": gen_file.storage_status,
                        "createdAt": gen_file.created_at.isoformat(),
                    }
            except Exception as reg_exc:
                logger.warning("Generated file registration at finalization skipped: %s", reg_exc)

        excel_ver_ok = True
        excel_ver_error: Optional[str] = None
        excel_ver_check: Optional[Dict[str, Any]] = None
        has_excel_save = any(s.action_type == "excel_save" for s in plan.ordered_steps)
        if has_excel_save and saved_excel_path is None:
            excel_ver_ok = False
            excel_ver_error = "Excel save step did not produce a saved workbook path on disk."
            logger.error(excel_ver_error)

        if has_excel_steps and saved_excel_path is not None:
            has_excel_write = any(s.action_type == "excel_write" for s in plan.ordered_steps)
            if not saved_excel_path.is_file() or saved_excel_path.stat().st_size == 0:
                excel_ver_ok = False
                excel_ver_error = f"Expected saved workbook missing or empty on disk: '{saved_excel_path}'."
                logger.error(excel_ver_error)
            elif has_excel_save and has_excel_write and not written_cells:
                excel_ver_ok = False
                excel_ver_error = "No written Excel cells were recorded for independent openpyxl verification."
                logger.error(excel_ver_error)
            elif written_cells:
                try:
                    ver_res = self.excel_engine.verify_saved_values(
                        saved_excel_path,
                        expected_cells=written_cells,
                        sheet_name=active_sheet,
                    )
                    excel_ver_ok = ver_res.verified
                    if not ver_res.verified:
                        excel_ver_error = (
                            f"Excel openpyxl verification failed with {len(ver_res.mismatches)} mismatch(es): "
                            f"{ver_res.mismatches[:3]}"
                        )
                    excel_ver_check = {
                        "id": f"ver-{uuid.uuid4().hex[:8]}",
                        "label": f"Independent openpyxl Verification ({ver_res.checked_cells} cells)",
                        "type": "assertion",
                        "status": "passed" if ver_res.verified else "failed",
                        "detail": (
                            f"Verified {ver_res.checked_cells} saved cell(s) in '{ver_res.file_path}' (sheet '{ver_res.sheet_name}')."
                            if ver_res.verified
                            else excel_ver_error
                        ),
                        "confidence": 1.0 if ver_res.verified else 0.0,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                    if ver_res.verified:
                        if merged_structured is None:
                            summary_record: Dict[str, Any] = {
                                "workbook_path": ver_res.file_path,
                                "sheet": ver_res.sheet_name,
                                "verified_cells_count": ver_res.checked_cells,
                                **ver_res.actual_values,
                            }
                            extracted_items = [summary_record]
                            merged_structured = StructuredExtractionResult(
                                type="table",
                                records=[summary_record],
                                total_extracted=1,
                                requested_count=1,
                                warnings=[],
                            )
                            task.target_url = ver_res.file_path
                except ExcelEngineError as exc:
                    excel_ver_ok = False
                    excel_ver_error = exc.message

        if merged_structured is not None:
            recs = _get_structured_records(merged_structured)
            self._finalize_requested_metadata_fields(task.prompt, recs)
            task.extracted_data_json = recs
            task.structured_results_json = _dump_structured(merged_structured, generated_file_meta)
        else:
            task.extracted_data_json = extracted_items
            if generated_file_meta is not None:
                task.structured_results_json = _dump_structured(None, generated_file_meta)

        has_extract_step = any(s.action_type == "extract" for s in plan.ordered_steps)
        ver_passed, ver_list, failure_reason = self._verify_execution_and_extraction(
            prompt=task.prompt,
            plan=plan,
            structured=merged_structured,
            has_extract_step=has_extract_step,
        )
        if excel_ver_check is not None:
            ver_list.insert(0, excel_ver_check)
        if not excel_ver_ok:
            ver_passed = False
            failure_reason = excel_ver_error or failure_reason

        if not ver_passed:
            task.status = "failed"
            task.error_message = failure_reason
            task.verifications_json = ver_list
            self._add_log(db, task.id, "ERROR", "verification", failure_reason or "Verification failed.")
        else:
            task.status = "completed"
            task.error_message = None
            task.verifications_json = ver_list
            self._add_log(
                db,
                task.id,
                "INFO",
                "orchestrator",
                "Task completed successfully with all steps and verification passed.",
            )

        await self._cleanup_session(db, session_id)
        db.commit()
        db.refresh(task)
        return task

    def _finalize_unhandled_failure(
        self,
        db: Session,
        task: Task,
        plan: Optional[TaskExecutionPlan],
        error_message: str,
        started_perf: float,
    ) -> Task:
        """Guarantee tasks never remain stuck in 'running' or with 'pending' verifications."""
        if task.status in ("completed", "failed", "cancelled"):
            return task
        elapsed = int((time.perf_counter() - started_perf) * 1000)
        for st in task.steps:
            if st.status in ("running", "pending"):
                st.status = "failed"
                if not st.note:
                    st.note = error_message
        task.status = "failed"
        task.completed_at = task.completed_at or datetime.now(timezone.utc)
        task.duration_ms = (task.duration_ms or 0) + elapsed
        task.error_message = error_message
        if plan is not None:
            task.verifications_json = self._build_verifications(
                plan, task.steps, passed=False, failure_reason=error_message
            )
        else:
            existing = list(task.verifications_json or [])
            now_iso = datetime.now(timezone.utc).isoformat()
            task.verifications_json = [
                {
                    **v,
                    "status": "failed" if v.get("status") == "pending" else v.get("status", "failed"),
                    "detail": error_message if v.get("status") == "pending" else v.get("detail"),
                    "timestamp": now_iso,
                }
                for v in existing
            ]
        self._cleanup_excel_session(task.id)
        self._add_log(db, task.id, "ERROR", "orchestrator", error_message)
        db.commit()
        db.refresh(task)
        return task

    async def _run_google_form_pipeline(
        self,
        db: Session,
        task: Task,
        plan: TaskExecutionPlan,
        session_id: str,
        started_perf: float,
        field_values: Optional[Dict[str, Any]] = None,
    ) -> Task:
        """Execute a Google Form task via UniversalFormEngine: inspect -> fill -> verify -> pre-submit gate."""
        urls = _extract_urls(task.prompt)
        form_url = task.target_url or (urls[0] if urls else None)
        if not form_url:
            task.status = "paused"
            task.error_message = "No Google Form URL found. Please provide a valid form URL."
            self._add_log(db, task.id, "WARNING", "form_intelligence", task.error_message)
            await self._cleanup_session(db, session_id)
            db.commit()
            db.refresh(task)
            return task

        analysis_only = field_values is None and _is_form_analysis_only(task.prompt)
        if analysis_only:
            async def _inspect_only_on_page() -> Any:
                handle = self.browser_engine.get_session(session_id)
                nav_timeout = max(self.browser_engine.navigation_timeout_ms, 30000)
                await handle.page.goto(
                    form_url,
                    wait_until="commit",
                    timeout=nav_timeout,
                )
                adapter = self.form_engine.select_adapter(form_url)
                await adapter.wait_until_ready(
                    handle.page, timeout_ms=max(self.browser_engine.action_timeout_ms, 15000)
                )
                return await adapter.inspect_form(handle.page)

            try:
                inspection = await self.browser_engine._run_pw(_inspect_only_on_page())
            except Exception as exc:
                elapsed = int((time.perf_counter() - started_perf) * 1000)
                msg = f"Form analysis failed: {exc}"
                task.status = "failed"
                task.completed_at = datetime.now(timezone.utc)
                task.duration_ms = (task.duration_ms or 0) + elapsed
                task.error_message = msg
                task.verifications_json = self._build_verifications(
                    plan, task.steps, passed=False, failure_reason=msg
                )
                self._add_log(db, task.id, "ERROR", "form_intelligence", msg)
                await self._cleanup_session(db, session_id)
                db.commit()
                db.refresh(task)
                return task

            elapsed = int((time.perf_counter() - started_perf) * 1000)
            task.duration_ms = (task.duration_ms or 0) + elapsed
            records = [
                {
                    "title": q.label,
                    "question_id": q.question_id,
                    "question_type": q.question_type,
                    "required": q.required,
                    "options": [o.label for o in q.options] if q.options else None,
                    "grid_rows": [r.row_label for r in q.grid_rows] if q.grid_rows else None,
                    "supported": q.supported,
                    "note": q.unsupported_reason or f"Read-only inspection ({q.question_type})",
                }
                for q in inspection.questions
            ]
            structured = StructuredExtractionResult(
                type="generic",
                records=records,
                total_extracted=len(records),
                requested_count=len(records),
                warnings=list(inspection.warnings),
            )
            task.extracted_data_json = records
            task.structured_results_json = structured.model_dump(mode="json")
            now_iso = datetime.now(timezone.utc).isoformat()
            passed_analysis = len(records) > 0
            task.verifications_json = [
                {
                    "id": f"ver-{uuid.uuid4().hex[:8]}",
                    "label": f"Read-Only Form Analysis ({len(records)} questions)",
                    "type": "dom",
                    "status": "passed" if passed_analysis else "failed",
                    "detail": (
                        f"Extracted {len(records)} question(s) from '{inspection.title or form_url}' without filling or submitting."
                        if passed_analysis
                        else "No form questions were detected on the page."
                    ),
                    "confidence": inspection.confidence if passed_analysis else 0.0,
                    "timestamp": now_iso,
                }
            ]
            for s in sorted(task.steps, key=lambda x: x.step_index):
                s.status = "completed" if passed_analysis else "failed"
                s.duration_ms = elapsed
                s.note = f"Read-only form analysis: {len(records)} question(s) extracted."
            if passed_analysis:
                task.status = "completed"
                task.error_message = None
                self._add_log(
                    db,
                    task.id,
                    "INFO",
                    "form_intelligence",
                    f"Read-only form analysis completed ({len(records)} questions extracted; no fields filled or submitted).",
                )
            else:
                task.status = "failed"
                task.error_message = "Form analysis found 0 questions."
                self._add_log(db, task.id, "ERROR", "form_intelligence", task.error_message)
            task.completed_at = datetime.now(timezone.utc)
            await self._cleanup_session(db, session_id)
            db.commit()
            db.refresh(task)
            return task

        async def _run_on_page() -> FormExecutionReport:
            handle = self.browser_engine.get_session(session_id)
            nav_timeout = max(self.browser_engine.navigation_timeout_ms, 30000)
            await handle.page.goto(
                form_url,
                wait_until="commit",
                timeout=nav_timeout,
            )
            return await self.form_engine.run_form_workflow(
                page=handle.page,
                url=form_url,
                prompt=task.prompt,
                field_values=field_values,
                timeout_ms=max(self.browser_engine.action_timeout_ms, 15000),
            )

        try:
            report: FormExecutionReport = await self.browser_engine._run_pw(_run_on_page())
        except Exception as exc:
            elapsed = int((time.perf_counter() - started_perf) * 1000)
            msg = f"Google Form execution failed: {exc}"
            task.status = "failed"
            task.completed_at = datetime.now(timezone.utc)
            task.duration_ms = (task.duration_ms or 0) + elapsed
            task.error_message = msg
            task.verifications_json = self._build_verifications(
                plan, task.steps, passed=False, failure_reason=msg
            )
            self._add_log(db, task.id, "ERROR", "form_intelligence", msg)
            await self._cleanup_session(db, session_id)
            db.commit()
            db.refresh(task)
            return task

        elapsed = int((time.perf_counter() - started_perf) * 1000)
        task.duration_ms = (task.duration_ms or 0) + elapsed

        action_by_qid = {a.question_id: a for a in report.actions}
        ver_by_qid = {v.question_id: v for v in report.verifications}
        records: List[Dict[str, Any]] = []
        for q in report.inspection.questions:
            act = action_by_qid.get(q.question_id)
            ver = ver_by_qid.get(q.question_id)
            records.append(
                {
                    "title": q.label,
                    "question_id": q.question_id,
                    "question_type": q.question_type,
                    "required": q.required,
                    "options": [o.label for o in q.options] if q.options else None,
                    "grid_rows": [r.row_label for r in q.grid_rows] if q.grid_rows else None,
                    "supported": q.supported,
                    "action_status": "missing" if (act and act.status == "skipped") else (act.status if act else "missing"),
                    "requested_value": act.requested_value if act else None,
                    "actual_value": ver.actual_value if ver and ver.actual_value is not None else (act.actual_value if act else None),
                    "verification_status": "missing" if (ver and ver.status == "skipped") else (ver.status if ver else "missing"),
                    "verification_passed": bool(ver.passed) if ver else False,
                    "note": (ver.note if ver and ver.note else (act.note if act else q.unsupported_reason)),
                }
            )

        warnings = list(report.inspection.warnings)
        for uc in report.unsupported_controls:
            warnings.append(f"Unsupported control: {uc}")
            self._add_log(db, task.id, "WARNING", "form_intelligence", f"Unsupported control: {uc}")

        structured = StructuredExtractionResult(
            type="generic",
            records=records,
            total_extracted=len(records),
            requested_count=len(records),
            warnings=warnings,
        )
        task.extracted_data_json = records
        task.structured_results_json = structured.model_dump(mode="json")

        now_iso = datetime.now(timezone.utc).isoformat()
        ver_list: List[Dict[str, Any]] = []
        for v in report.verifications:
            if v.status == "verified" and v.passed:
                ver_status = "passed"
                display_state = "Verified"
            elif v.status == "skipped" or (
                report.paused_for_human
                and v.note
                and "missing an answer" in v.note.lower()
            ):
                ver_status = "pending"
                display_state = "Missing"
            else:
                ver_status = "failed"
                display_state = "Failed"
            detail_parts = [
                f"state={display_state}",
                f"expected={v.expected_value if v.expected_value is not None else 'n/a'}",
                f"actual={v.actual_value if v.actual_value is not None else 'none'}",
            ]
            if v.note:
                detail_parts.append(v.note)
            ver_list.append(
                {
                    "id": f"ver-{uuid.uuid4().hex[:8]}",
                    "label": f"{v.label} ({v.question_type})",
                    "type": "dom",
                    "status": ver_status,
                    "detail": "; ".join(detail_parts),
                    "confidence": 1.0 if ver_status == "passed" else 0.0,
                    "timestamp": now_iso,
                }
            )
        task.verifications_json = ver_list

        if report.paused_for_human:
            for s in sorted(task.steps, key=lambda x: x.step_index):
                act_low = (s.action or "").lower()
                if any(k in act_low for k in ("navigate", "extract", "wait")):
                    s.status = "completed"
                    s.duration_ms = elapsed
                elif "verify" in act_low or "assert" in act_low:
                    s.status = "pending"
                    s.note = "Pending user input for missing required answers."
                else:
                    s.status = "pending"
            task.status = "paused"
            task.error_message = report.pause_reason
            self._add_log(
                db,
                task.id,
                "WARNING",
                "form_intelligence",
                report.pause_reason or "Paused for human intervention.",
            )
            await self._cleanup_session(db, session_id)
            db.commit()
            db.refresh(task)
            return task

        # Update planned steps honestly; hold any submit step for human approval
        submit_step_num: Optional[int] = None
        for s in sorted(task.steps, key=lambda x: x.step_index):
            if "submit" in f"{s.action} {s.target or ''} {s.note or ''}".lower() and "click" in (s.action or "").lower():
                submit_step_num = s.step_index
                s.status = "awaiting_approval" if report.awaiting_submit_approval else "skipped"
                s.note = "Human approval required before clicking Submit."
            else:
                s.status = "completed" if report.all_verifications_passed else "failed"
                s.duration_ms = elapsed

        if report.awaiting_submit_approval:
            if submit_step_num is None and task.steps:
                last_step = max(task.steps, key=lambda x: x.step_index)
                submit_step_num = last_step.step_index
                last_step.status = "awaiting_approval"
                last_step.note = "Form filled and verified. Human approval required before submission."
            task.status = "awaiting_approval"
            task.pending_approval_step = submit_step_num or 1
            task.error_message = None if report.all_verifications_passed else "One or more form fields failed verification."
            self._add_log(
                db,
                task.id,
                "WARNING",
                "approval_gate",
                "Form inspected, filled, and verified. Awaiting human approval before submission.",
                {"questions_detected": len(records), "unsupported": len(report.unsupported_controls)},
            )
            db.commit()
            db.refresh(task)
            return task

        if not report.all_verifications_passed:
            task.status = "failed"
            task.completed_at = datetime.now(timezone.utc)
            task.error_message = "One or more form field verifications failed."
            self._add_log(db, task.id, "ERROR", "form_intelligence", task.error_message)
        else:
            task.status = "completed"
            task.completed_at = datetime.now(timezone.utc)
            task.error_message = None
            self._add_log(
                db,
                task.id,
                "INFO",
                "form_intelligence",
                f"Form workflow completed ({len(records)} questions inspected).",
            )

        await self._cleanup_session(db, session_id)
        db.commit()
        db.refresh(task)
        return task

    def _finalize_unhandled_failure(
        self,
        db: Session,
        task: Task,
        plan: Optional[TaskExecutionPlan],
        error_message: str,
        started_perf: float,
    ) -> Task:
        """Guarantee tasks never remain stuck in 'running' or with 'pending' verifications."""
        if task.status in ("completed", "failed", "cancelled"):
            return task
        elapsed = int((time.perf_counter() - started_perf) * 1000)
        for st in task.steps:
            if st.status in ("running", "pending"):
                st.status = "failed"
                if not st.note:
                    st.note = error_message
        task.status = "failed"
        task.completed_at = task.completed_at or datetime.now(timezone.utc)
        task.duration_ms = (task.duration_ms or 0) + elapsed
        task.error_message = error_message
        if plan is not None:
            task.verifications_json = self._build_verifications(
                plan, task.steps, passed=False, failure_reason=error_message
            )
        else:
            existing = list(task.verifications_json or [])
            now_iso = datetime.now(timezone.utc).isoformat()
            task.verifications_json = [
                {
                    **v,
                    "status": "failed" if v.get("status") == "pending" else v.get("status", "failed"),
                    "detail": error_message if v.get("status") == "pending" else v.get("detail"),
                    "timestamp": now_iso,
                }
                for v in existing
            ]
        self._cleanup_excel_session(task.id)
        self._add_log(db, task.id, "ERROR", "orchestrator", error_message)
        db.commit()
        db.refresh(task)
        return task

    async def _resume_google_form_submit(
        self,
        db: Session,
        task: Task,
        session_id: str,
        step_number: int,
        approved_steps: Set[int],
        started_perf: float,
    ) -> Task:
        """Resume a Google Form task from the approved submission step without re-running earlier steps."""
        if step_number not in approved_steps:
            task.status = "awaiting_approval"
            task.pending_approval_step = step_number
            db.commit()
            db.refresh(task)
            return task

        urls = _extract_urls(task.prompt)
        form_url = task.target_url or (urls[0] if urls else "")

        async def _submit_on_page() -> FormSubmitResult:
            handle = self.browser_engine.get_session(session_id)
            current_url = (handle.page.url or "").strip()
            if form_url and (not current_url or current_url == "about:blank"):
                # Session was recreated (e.g. after server restart); re-open and re-apply verified answers before submitting.
                await handle.page.goto(
                    form_url,
                    wait_until="domcontentloaded",
                    timeout=self.browser_engine.navigation_timeout_ms,
                )
                saved_answers: Dict[str, Any] = {}
                for rec in (task.structured_results_json or {}).get("records", []):
                    if isinstance(rec, dict) and rec.get("title") and rec.get("actual_value") is not None:
                        saved_answers[str(rec["title"])] = rec["actual_value"]
                if saved_answers:
                    rep = await self.form_engine.run_form_workflow(
                        page=handle.page,
                        url=form_url,
                        prompt=task.prompt,
                        field_values=saved_answers,
                        timeout_ms=self.browser_engine.action_timeout_ms,
                    )
                    if not rep.all_verifications_passed:
                        return FormSubmitResult(
                            submitted=False,
                            confirmed=False,
                            error="Re-filling saved answers after session recovery failed verification.",
                        )
            return await self.form_engine.submit_form(
                page=handle.page,
                url=form_url,
                timeout_ms=self.browser_engine.action_timeout_ms,
            )

        try:
            submit_res: FormSubmitResult = await self.browser_engine._run_pw(_submit_on_page())
        except Exception as exc:
            submit_res = FormSubmitResult(
                submitted=False,
                confirmed=False,
                error=f"Post-approval submission failed: {exc}",
            )

        elapsed = int((time.perf_counter() - started_perf) * 1000)
        task.duration_ms = (task.duration_ms or 0) + elapsed
        task.pending_approval_step = None

        step_by_index = {s.step_index: s for s in task.steps}
        db_step = step_by_index.get(step_number)
        now_iso = datetime.now(timezone.utc).isoformat()
        existing_vers = list(task.verifications_json or [])

        if submit_res.confirmed:
            if db_step is not None:
                db_step.status = "completed"
                db_step.duration_ms = elapsed
                db_step.note = submit_res.confirmation_message or "Form submission confirmed."
            existing_vers.append(
                {
                    "id": f"ver-{uuid.uuid4().hex[:8]}",
                    "label": "Google Form Submission Confirmation",
                    "type": "dom",
                    "status": "passed",
                    "detail": (
                        f"{submit_res.confirmation_message or 'Response recorded'} "
                        f"(url={submit_res.confirmation_url or form_url})"
                    ),
                    "confidence": 1.0,
                    "timestamp": now_iso,
                }
            )
            task.verifications_json = existing_vers
            task.status = "completed"
            task.completed_at = datetime.now(timezone.utc)
            task.error_message = None
            self._add_log(
                db,
                task.id,
                "INFO",
                "form_intelligence",
                f"Form submitted and confirmed: {submit_res.confirmation_message}",
                {"confirmation_url": submit_res.confirmation_url},
            )
            await self._cleanup_session(db, session_id)
        else:
            err_msg = submit_res.error or "Form submission could not be confirmed."
            if db_step is not None:
                db_step.status = "failed"
                db_step.duration_ms = elapsed
                db_step.note = err_msg
            existing_vers.append(
                {
                    "id": f"ver-{uuid.uuid4().hex[:8]}",
                    "label": "Google Form Submission Confirmation",
                    "type": "dom",
                    "status": "failed",
                    "detail": err_msg,
                    "confidence": 0.0,
                    "timestamp": now_iso,
                }
            )
            task.verifications_json = existing_vers
            task.status = "failed"
            task.completed_at = datetime.now(timezone.utc)
            task.error_message = err_msg
            self._add_log(
                db,
                task.id,
                "ERROR",
                "form_intelligence",
                err_msg,
                {"session_preserved": True, "url": submit_res.confirmation_url},
            )

        db.commit()
        db.refresh(task)
        return task

    async def _run_gmail_pipeline(
        self,
        db: Session,
        task: Task,
        plan: TaskExecutionPlan,
        draft_overrides: Optional[Dict[str, Any]] = None,
        approved_send: bool = False,
    ) -> Task:
        """
        Execute Gmail workflow safely:
        1. Verify Gmail OAuth connection (never ask for or store passwords).
        2. Compose / update editable draft (recipient, subject, body).
        3. Pause if recipient email is missing.
        4. Hold at awaiting_approval until operator explicitly clicks Approve & Send.
        5. Send via official Gmail API and record actual message_id/thread_id.
        """
        started_perf = time.perf_counter()
        gmail_st = self.gmail_service.get_status()
        step_by_index = {s.step_index: s for s in task.steps}
        step1 = step_by_index.get(1)
        step2 = step_by_index.get(2)
        now_iso = datetime.now(timezone.utc).isoformat()

        existing_draft: Dict[str, Any] = {}
        for rec in (task.structured_results_json or {}).get("records", []):
            if isinstance(rec, dict) and rec.get("type") == "gmail_draft":
                existing_draft = dict(rec)
                break

        overrides = draft_overrides or {}
        found_email, extracted_name = GmailService.extract_recipient_and_name(task.prompt)
        to_val = (
            overrides.get("to")
            or overrides.get("Email")
            or overrides.get("recipient_email")
            or existing_draft.get("to")
            or found_email
            or ""
        )
        to_val = str(to_val).strip()
        recipient_name = existing_draft.get("recipient_name") or extracted_name

        if not gmail_st.connected:
            draft_record: Dict[str, Any] = {
                "type": "gmail_draft",
                "title": "Gmail Draft",
                "to": to_val or None,
                "recipient_name": recipient_name,
                "subject": existing_draft.get("subject") or "",
                "body": existing_draft.get("body") or "",
                "sender": None,
                "connected": False,
            }
            task.extracted_data_json = [draft_record]
            task.structured_results_json = StructuredExtractionResult(
                type="generic", records=[draft_record], total_extracted=1, requested_count=1, warnings=[]
            ).model_dump(mode="json")
            if step1 is not None:
                step1.status = "completed"
                step1.note = "Waiting for Gmail OAuth 2.0 connection."
            if step2 is not None:
                step2.status = "pending"
            task.status = "paused"
            task.pending_approval_step = None
            task.error_message = (
                gmail_st.message
                or "Gmail account is not connected. Click 'Connect Gmail' in the header to authorize via Google OAuth 2.0."
            )
            task.verifications_json = [
                {
                    "id": f"ver-{uuid.uuid4().hex[:8]}",
                    "label": "Gmail OAuth Connection",
                    "type": "assertion",
                    "status": "pending",
                    "detail": task.error_message,
                    "confidence": 0.0,
                    "timestamp": now_iso,
                }
            ]
            self._add_log(db, task.id, "WARNING", "gmail", task.error_message)
            db.commit()
            db.refresh(task)
            return task

        if not to_val or not re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", to_val):
            draft_record = {
                "type": "gmail_draft",
                "title": "Gmail Draft",
                "to": None,
                "recipient_name": recipient_name,
                "subject": existing_draft.get("subject") or "",
                "body": existing_draft.get("body") or "",
                "sender": gmail_st.email,
                "connected": True,
            }
            task.extracted_data_json = [draft_record]
            task.structured_results_json = StructuredExtractionResult(
                type="generic", records=[draft_record], total_extracted=1, requested_count=1, warnings=[]
            ).model_dump(mode="json")
            if step1 is not None:
                step1.status = "completed"
                step1.note = "Receiver email address is required."
            if step2 is not None:
                step2.status = "pending"
            task.status = "paused"
            task.pending_approval_step = None
            who = f" for {recipient_name}" if recipient_name else ""
            task.error_message = f"Receiver's email address is missing{who}. Enter the recipient email in Task Centre to generate and preview the email."
            task.verifications_json = [
                {
                    "id": f"ver-{uuid.uuid4().hex[:8]}",
                    "label": "Recipient Email Required",
                    "type": "assertion",
                    "status": "pending",
                    "detail": task.error_message,
                    "confidence": 0.0,
                    "timestamp": now_iso,
                }
            ]
            self._add_log(db, task.id, "INFO", "gmail", task.error_message)
            db.commit()
            db.refresh(task)
            return task

        # Generate / regenerate email subject & body using Gemini AI unless operator explicitly edited them for Approve & Send
        has_explicit_edits = bool(
            overrides.get("subject") is not None
            and str(overrides.get("subject")).strip()
            and overrides.get("body") is not None
            and str(overrides.get("body")).strip()
        )
        if has_explicit_edits:
            subject_val = str(overrides["subject"]).strip()
            body_val = str(overrides["body"]).strip()
        else:
            try:
                ai_draft = await self.gmail_service.compose_draft_with_gemini(
                    task.prompt, recipient_email=to_val
                )
            except GmailDraftGenerationError as exc:
                if step1 is not None:
                    step1.status = "failed"
                    step1.note = exc.message
                if step2 is not None:
                    step2.status = "pending"
                task.status = "failed"
                task.pending_approval_step = None
                task.completed_at = datetime.now(timezone.utc)
                task.error_message = exc.message
                task.verifications_json = [
                    {
                        "id": f"ver-{uuid.uuid4().hex[:8]}",
                        "label": "Gemini AI Email Draft Generation",
                        "type": "assertion",
                        "status": "failed",
                        "detail": exc.message,
                        "confidence": 0.0,
                        "timestamp": now_iso,
                    }
                ]
                self._add_log(db, task.id, "ERROR", "gmail", exc.message)
                db.commit()
                db.refresh(task)
                return task
            subject_val = ai_draft["subject"]
            body_val = ai_draft["body"]
            recipient_name = ai_draft.get("recipient_name") or recipient_name

        draft_record = {
            "type": "gmail_draft",
            "title": subject_val or "Gmail Draft",
            "to": to_val,
            "recipient_name": recipient_name,
            "subject": subject_val,
            "body": body_val,
            "sender": gmail_st.email,
            "connected": gmail_st.connected,
        }
        structured_draft = StructuredExtractionResult(
            type="generic",
            records=[draft_record],
            total_extracted=1,
            requested_count=1,
            warnings=[],
        )
        task.extracted_data_json = [draft_record]
        task.structured_results_json = structured_draft.model_dump(mode="json")

        if not approved_send:
            if step1 is not None:
                step1.status = "completed"
                step1.note = f"Prepared email preview for {to_val}."
            if step2 is not None:
                step2.status = "awaiting_approval"
                step2.note = "Waiting for operator to review preview and click Approve & Send."
            task.status = "awaiting_approval"
            task.pending_approval_step = 2
            task.error_message = "Review the editable email preview and click 'Approve & Send' to send via Gmail."
            task.verifications_json = [
                {
                    "id": f"ver-{uuid.uuid4().hex[:8]}",
                    "label": "Gmail Account Connected",
                    "type": "assertion",
                    "status": "passed",
                    "detail": f"Authorized via OAuth 2.0 as {gmail_st.email or 'connected account'}",
                    "confidence": 1.0,
                    "timestamp": now_iso,
                },
                {
                    "id": f"ver-{uuid.uuid4().hex[:8]}",
                    "label": "Email Draft Ready for Approval",
                    "type": "assertion",
                    "status": "pending",
                    "detail": f"To: {to_val} | Subject: {subject_val}",
                    "confidence": 1.0,
                    "timestamp": now_iso,
                },
            ]
            self._add_log(db, task.id, "INFO", "approval_gate", f"Awaiting Approve & Send for {to_val}.")
            db.commit()
            db.refresh(task)
            return task

        # Operator explicitly approved: send via official Gmail API
        try:
            send_res = await self.gmail_service.send_email(
                to=to_val,
                subject=subject_val,
                body=body_val,
            )
        except GmailAuthError as exc:
            if step2 is not None:
                step2.status = "pending"
                step2.note = exc.message
            task.status = "paused"
            task.pending_approval_step = None
            task.error_message = exc.message
            self._add_log(db, task.id, "WARNING", "gmail", exc.message)
            db.commit()
            db.refresh(task)
            return task
        except GmailIntegrationError as exc:
            if step2 is not None:
                step2.status = "failed"
                step2.note = exc.message
            task.status = "failed"
            task.pending_approval_step = None
            task.completed_at = datetime.now(timezone.utc)
            task.error_message = exc.message
            task.verifications_json = [
                {
                    "id": f"ver-{uuid.uuid4().hex[:8]}",
                    "label": "Gmail API Send Confirmation",
                    "type": "assertion",
                    "status": "failed",
                    "detail": exc.message,
                    "confidence": 0.0,
                    "timestamp": now_iso,
                }
            ]
            self._add_log(db, task.id, "ERROR", "gmail", exc.message)
            db.commit()
            db.refresh(task)
            return task

        elapsed = int((time.perf_counter() - started_perf) * 1000)
        sent_record: Dict[str, Any] = {
            "type": "gmail_sent",
            "title": f"Sent: {send_res.subject}",
            "to": send_res.to,
            "subject": send_res.subject,
            "body": body_val,
            "sender": send_res.sender_email,
            "message_id": send_res.message_id,
            "thread_id": send_res.thread_id,
            "label_ids": send_res.label_ids,
        }
        structured_sent = StructuredExtractionResult(
            type="generic",
            records=[sent_record],
            total_extracted=1,
            requested_count=1,
            warnings=[],
        )
        task.extracted_data_json = [sent_record]
        task.structured_results_json = structured_sent.model_dump(mode="json")
        if step2 is not None:
            step2.status = "completed"
            step2.duration_ms = elapsed
            step2.note = f"Sent via Gmail API (message_id={send_res.message_id})."
        task.status = "completed"
        task.pending_approval_step = None
        task.completed_at = datetime.now(timezone.utc)
        task.duration_ms = (task.duration_ms or 0) + elapsed
        task.error_message = None
        task.verifications_json = [
            {
                "id": f"ver-{uuid.uuid4().hex[:8]}",
                "label": "Gmail API Send Confirmation",
                "type": "assertion",
                "status": "passed",
                "detail": f"Sent to {send_res.to} (message_id={send_res.message_id}, thread_id={send_res.thread_id})",
                "confidence": 1.0,
                "timestamp": now_iso,
            }
        ]
        self._add_log(
            db,
            task.id,
            "INFO",
            "gmail",
            f"Email sent via Gmail API to {send_res.to} (message_id={send_res.message_id}).",
        )
        db.commit()
        db.refresh(task)
        return task

    async def _run_browser_use_task(self, db: Session, task: Task) -> Optional[Task]:
        """
        Execute an autonomous browser task via BrowserUseEngine.
        Returns the updated Task, or None to fall back to Playwright when Browser Use is unavailable.
        """
        task.status = "running"
        task.started_at = task.started_at or datetime.now(timezone.utc)
        task.error_message = None
        task.pending_approval_step = None
        self._add_log(
            db,
            task.id,
            "INFO",
            "browser_use",
            "Dispatching autonomous task to Browser Use engine.",
            {"target_url": task.target_url, "headless": task.headless},
        )
        db.commit()
        task_prompt = task.prompt
        task_target_url = task.target_url
        task_headless = task.headless
        task_max_steps = task.max_steps
        release_db_session(db)

        cdp_url = getattr(self.browser_engine, "_cdp_url", None)
        try:
            res = await self.browser_use_engine.run_task(
                instruction=task_prompt,
                target_url=task_target_url,
                headless=task_headless,
                max_steps=task_max_steps,
                cdp_url=cdp_url,
            )
        except BrowserUseUnavailableError as exc:
            task = self._reattach_task(db, task)
            self._add_log(
                db,
                task.id,
                "WARNING",
                "browser_use",
                f"Browser Use unavailable ({exc.message}); falling back to Playwright engine.",
            )
            db.commit()
            return None
        except Exception as exc:
            task = self._reattach_task(db, task)
            err_msg = f"Browser Use execution failed unexpectedly: {exc}"
            task.status = "failed"
            task.completed_at = datetime.now(timezone.utc)
            task.error_message = err_msg
            self._add_log(db, task.id, "ERROR", "browser_use", err_msg)
            db.commit()
            db.refresh(task)
            return task

        task = self._reattach_task(db, task)

        now_iso = datetime.now(timezone.utc).isoformat()
        task.duration_ms = res.duration_ms
        if res.current_url and not task.target_url:
            task.target_url = res.current_url

        db.query(TaskExecutionStep).filter(TaskExecutionStep.task_id == task.id).delete()
        step_status = (
            "completed"
            if res.status == "completed"
            else ("login_required" if res.status == "login_required" else "failed")
        )
        db.add(
            TaskExecutionStep(
                task_id=task.id,
                step_index=1,
                action="browser_use_autonomous",
                target=res.current_url or task.target_url or "autonomous",
                status=step_status,
                duration_ms=res.duration_ms,
                note=(
                    res.login_reason
                    if res.status == "login_required"
                    else (res.error_message or f"Completed in {res.steps_taken} step(s) via {res.provider}/{res.model}")
                ),
            )
        )

        if res.status == "login_required":
            task.status = "login_required"
            task.pending_approval_step = 1
            task.error_message = res.login_reason or "Login Required: website authentication required."
            self._add_log(
                db,
                task.id,
                "INFO",
                "auth_gate",
                task.error_message,
                {"engine": "browser_use", "steps_taken": res.steps_taken, "url": res.current_url},
            )
            db.commit()
            db.refresh(task)
            return task

        if res.status in ("blocked", "failed"):
            task.status = "failed"
            task.completed_at = datetime.now(timezone.utc)
            task.error_message = res.error_message or "Browser Use task failed."
            task.verifications_json = [
                {
                    "id": f"ver-{uuid.uuid4().hex[:8]}",
                    "label": "Browser Use Execution",
                    "type": "dom",
                    "status": "failed",
                    "detail": task.error_message,
                    "confidence": 0.0,
                    "timestamp": now_iso,
                }
            ]
            self._add_log(
                db,
                task.id,
                "ERROR",
                "browser_use",
                task.error_message,
                {
                    "steps_taken": res.steps_taken,
                    "llm_calls": res.llm_calls,
                    "usage": res.usage,
                    "errors": res.errors,
                },
            )
            db.commit()
            db.refresh(task)
            return task

        # Completed with verified DOM extraction
        task.extracted_data_json = res.extracted_data
        task.structured_results_json = (
            res.structured_extraction.model_dump(mode="json")
            if res.structured_extraction is not None
            else None
        )
        uv = res.url_verification or {}
        ver_detail = (
            f"Extracted {len(res.extracted_data)} verified DOM record(s) from '{res.current_url}' "
            f"(urls_verified={uv.get('all_urls_verified', False)}, checked={uv.get('total_dom_hrefs_checked', 0)} hrefs)."
        )
        task.verifications_json = [
            {
                "id": f"ver-{uuid.uuid4().hex[:8]}",
                "label": f"Browser Use DOM Extraction ({res.current_url or 'target'})",
                "type": "dom",
                "status": "passed",
                "detail": ver_detail,
                "confidence": 1.0 if uv.get("all_urls_verified") else 0.7,
                "timestamp": now_iso,
            }
        ]
        task.status = "completed"
        task.completed_at = datetime.now(timezone.utc)
        task.error_message = None
        self._add_log(
            db,
            task.id,
            "INFO",
            "browser_use",
            ver_detail,
            {
                "provider": res.provider,
                "model": res.model,
                "steps_taken": res.steps_taken,
                "llm_calls": res.llm_calls,
                "duration_ms": res.duration_ms,
                "usage": res.usage,
                "url_verification": uv,
            },
        )
        db.commit()
        db.refresh(task)
        return task

    async def _run_chrome_extension_task(
        self,
        db: Session,
        task: Task,
        approved_steps: Optional[Set[int]] = None,
        start_from_step: int = 1,
    ) -> Task:
        """
        Execute an autonomous browser task inside the user's paired Chrome Extension
        session, enforcing allowlisted actions, human approval gates, URL verification,
        and login pause/resume on the same Chrome tab.
        """
        ext = self.extension_bridge.get_active_extension(user_id=task.user_id)
        if ext is None:
            msg = (
                "Chrome Extension is not connected. Open the Z-Operator Chrome Extension "
                "popup in Chrome and pair it with a pairing code first."
            )
            task.status = "failed"
            task.completed_at = datetime.now(timezone.utc)
            task.error_message = msg
            self._add_log(db, task.id, "ERROR", "chrome_extension", msg)
            db.commit()
            db.refresh(task)
            return task

        if task.plan_json is None:
            if not task.target_url and ext.active_tab_url and ext.active_tab_url.startswith(("http://", "https://")):
                task.target_url = ext.active_tab_url
            task = await self.plan_task(db, task)
            if task.status in ("failed", "cancelled", "paused") or task.plan_json is None:
                return task

        plan = TaskExecutionPlan.model_validate(task.plan_json)
        approved: Set[int] = set(task.approved_steps_json or [])
        if approved_steps:
            approved.update(approved_steps)
        task.approved_steps_json = sorted(approved)

        task.status = "running"
        task.started_at = task.started_at or datetime.now(timezone.utc)
        task.pending_approval_step = None
        task.error_message = None
        self._add_log(
            db,
            task.id,
            "INFO",
            "chrome_extension",
            f"Executing via paired Chrome Extension '{ext.extension_id}' from step {start_from_step}.",
            {"extension_id": ext.extension_id, "active_tab_url": ext.active_tab_url},
        )
        db.commit()

        started_perf = time.perf_counter()
        steps_to_run = [s for s in plan.ordered_steps if s.step_number >= start_from_step]
        extracted_records: List[Dict[str, Any]] = list(task.extracted_data_json or [])
        structured_result: Optional[StructuredExtractionResult] = None
        last_url = task.target_url or ext.active_tab_url or ""

        for planned_step in steps_to_run:
            db.refresh(task)
            if task.status == "cancelled":
                return task

            step_by_index = {s.step_index: s for s in task.steps}
            db_step = step_by_index.get(planned_step.step_number)

            # Sensitive action approval gate (purchases, payments, credentials, etc.)
            approval_reason = requires_human_approval(planned_step)
            if approval_reason and planned_step.step_number not in approved:
                elapsed = int((time.perf_counter() - started_perf) * 1000)
                if db_step is not None:
                    db_step.status = "awaiting_approval"
                    db_step.note = approval_reason
                task.status = "awaiting_approval"
                task.pending_approval_step = planned_step.step_number
                task.duration_ms = (task.duration_ms or 0) + elapsed
                task.error_message = approval_reason
                self._add_log(
                    db,
                    task.id,
                    "WARNING",
                    "approval_gate",
                    approval_reason,
                    {"step_number": planned_step.step_number, "engine": "chrome_extension"},
                )
                db.commit()
                db.refresh(task)
                return task

            action_name = planned_step.action_type.strip().lower()
            if _is_excel_step(planned_step):
                try:
                    excel_note, excel_data = self._execute_excel_step(
                        task.id,
                        planned_step,
                        merged_structured=structured_result,
                    )
                    if planned_step.action_type == "excel_save":
                        saved_path = self._task_excel_paths.get(task.id)
                        if saved_path is not None:
                            from app.services.generated_files import persist_generated_excel

                            gen_file = persist_generated_excel(db, task, saved_path)
                            if gen_file is not None:
                                base_sr = (
                                    _dump_structured(structured_result)
                                    if structured_result is not None
                                    else dict(task.structured_results_json or {})
                                )
                                base_sr["generated_file"] = {
                                    "id": gen_file.id,
                                    "originalFilename": gen_file.original_filename,
                                    "fileType": gen_file.file_type,
                                    "sizeBytes": gen_file.size_bytes,
                                    "storageStatus": gen_file.storage_status,
                                    "createdAt": gen_file.created_at.isoformat(),
                                }
                                task.structured_results_json = base_sr
                    if db_step is not None:
                        db_step.status = "completed"
                        db_step.note = excel_note
                    self._add_log(db, task.id, "INFO", "excel_engine", excel_note)
                    db.commit()
                    continue
                except (ExcelEngineError, AppError) as exc:
                    if db_step is not None:
                        db_step.status = "failed"
                        db_step.note = exc.message
                    task.status = "failed"
                    task.completed_at = datetime.now(timezone.utc)
                    task.error_message = exc.message
                    task.verifications_json = self._build_verifications(
                        plan, task.steps, passed=False, failure_reason=exc.message
                    )
                    self._cleanup_excel_session(task.id)
                    self._add_log(db, task.id, "ERROR", "excel_engine", exc.message)
                    db.commit()
                    db.refresh(task)
                    return task

            if action_name in ("verify", "assert") and (
                extracted_records
                or any(
                    tok in (planned_step.target_description or "").lower()
                    for tok in ("extract", "product", "record", "result", "item", "data", "price")
                )
            ):
                if extracted_records:
                    ver_msg = f"Verified {len(extracted_records)} structured record(s) extracted."
                    if db_step is not None:
                        db_step.status = "completed"
                        db_step.note = ver_msg
                    self._add_log(
                        db,
                        task.id,
                        "INFO",
                        "verification",
                        ver_msg,
                        {"step_number": planned_step.step_number, "count": len(extracted_records)},
                    )
                    db.commit()
                    continue
                err_msg = "Verification failed: 0 structured records were extracted."
                if db_step is not None:
                    db_step.status = "failed"
                    db_step.note = err_msg
                task.status = "failed"
                task.completed_at = datetime.now(timezone.utc)
                task.error_message = err_msg
                task.verifications_json = self._build_verifications(
                    plan, task.steps, passed=False, failure_reason=err_msg
                )
                self._add_log(db, task.id, "ERROR", "verification", err_msg)
                db.commit()
                db.refresh(task)
                return task

            if action_name not in ALLOWED_EXTENSION_ACTIONS:
                msg = f"Action '{action_name}' is not allowed in Chrome Extension mode."
                if db_step is not None:
                    db_step.status = "failed"
                    db_step.note = msg
                task.status = "failed"
                task.completed_at = datetime.now(timezone.utc)
                task.error_message = msg
                self._add_log(db, task.id, "ERROR", "chrome_extension", msg)
                db.commit()
                db.refresh(task)
                return task

            if db_step is not None:
                db_step.status = "running"
            task_id_val = task.id
            task_user_id = task.user_id
            db.commit()
            release_db_session(db)

            dispatch_value = planned_step.input_value
            if action_name == "wait":
                raw_wait = str(planned_step.input_value or planned_step.target_description or "").strip().lower()
                ms_m = re.match(r"^(\d+(?:\.\d+)?)\s*ms$", raw_wait)
                sec_m = re.match(r"^(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)?$", raw_wait)
                if ms_m:
                    clamped_ms = max(250, min(int(float(ms_m.group(1))), 15000))
                    dispatch_value = f"{clamped_ms}ms"
                elif sec_m:
                    n = float(sec_m.group(1))
                    clamped_ms = max(250, min(int(n if n >= 100 else n * 1000), 15000))
                    dispatch_value = f"{clamped_ms}ms"

            try:
                ext_res = await self.extension_bridge.dispatch_command(
                    task_id=task_id_val,
                    step_number=planned_step.step_number,
                    action=action_name,
                    target=planned_step.target_description,
                    value=dispatch_value,
                    expected_outcome=planned_step.expected_outcome,
                    user_id=task_user_id,
                    timeout_seconds=45.0,
                )
            except ExtensionError as exc:
                task = self._reattach_task(db, task)
                step_by_index = {s.step_index: s for s in task.steps}
                db_step = step_by_index.get(planned_step.step_number)
                elapsed = int((time.perf_counter() - started_perf) * 1000)
                if db_step is not None:
                    db_step.status = "failed"
                    db_step.duration_ms = elapsed
                    db_step.note = exc.message
                task.status = "failed"
                task.completed_at = datetime.now(timezone.utc)
                task.duration_ms = (task.duration_ms or 0) + elapsed
                task.error_message = exc.message
                task.verifications_json = self._build_verifications(
                    plan, task.steps, passed=False, failure_reason=exc.message
                )
                self._add_log(db, task.id, "ERROR", "chrome_extension", exc.message)
                db.commit()
                db.refresh(task)
                return task

            # Direct Amazon search URL fallback if Chrome Extension search input was unavailable on a normal Amazon page
            if (
                ext_res.status == "failed"
                and action_name == "type"
                and _is_amazon_domain(ext_res.current_url or last_url)
                and _is_amazon_search_target(planned_step.target_description, planned_step.expected_outcome)
                and (dispatch_value or "").strip()
                and not any(
                    k in (ext_res.error_message or "").lower()
                    for k in ("captcha", "robot", "blocked", "anti-bot")
                )
            ):
                from urllib.parse import quote_plus, urlparse

                amz_parsed = urlparse(ext_res.current_url or last_url)
                if amz_parsed.netloc:
                    fallback_search_url = (
                        f"{amz_parsed.scheme or 'https'}://{amz_parsed.netloc}"
                        f"/s?k={quote_plus(str(dispatch_value).strip())}"
                    )
                    ext_res = await self.extension_bridge.dispatch_command(
                        task_id=task_id_val,
                        step_number=planned_step.step_number,
                        action="navigate",
                        target=fallback_search_url,
                        value=None,
                        expected_outcome=planned_step.expected_outcome,
                        user_id=task_user_id,
                        timeout_seconds=45.0,
                    )
                    if ext_res.status == "completed":
                        ext_res.note = (
                            f"Amazon search input unavailable; navigated directly to '{fallback_search_url}'."
                        )

            task = self._reattach_task(db, task)
            step_by_index = {s.step_index: s for s in task.steps}
            db_step = step_by_index.get(planned_step.step_number)
            if ext_res.current_url:
                last_url = ext_res.current_url
                if not task.target_url:
                    task.target_url = ext_res.current_url

            if ext_res.status == "login_required":
                elapsed = int((time.perf_counter() - started_perf) * 1000)
                has_next_step = any(
                    s.step_number > planned_step.step_number for s in plan.ordered_steps
                )
                resume_step = (
                    planned_step.step_number + 1
                    if action_name == "navigate" and has_next_step
                    else planned_step.step_number
                )
                reason = (
                    ext_res.login_reason
                    or f"Login Required: please sign in directly in your Chrome tab at '{last_url}'."
                )
                if db_step is not None:
                    db_step.status = (
                        "completed" if action_name == "navigate" and has_next_step else "login_required"
                    )
                    db_step.note = reason
                task.status = "login_required"
                task.pending_approval_step = resume_step
                task.duration_ms = (task.duration_ms or 0) + elapsed
                base_sr = dict(task.structured_results_json or {})
                base_sr["login_context"] = {
                    "login_url": last_url,
                    "resume_step": resume_step,
                    "reason": reason,
                    "engine": "chrome_extension",
                }
                task.structured_results_json = base_sr
                task.error_message = reason
                self._add_log(
                    db,
                    task.id,
                    "INFO",
                    "auth_gate",
                    reason,
                    {"engine": "chrome_extension", "resume_step": resume_step, "url": last_url},
                )
                db.commit()
                db.refresh(task)
                return task

            if ext_res.status in ("blocked", "failed"):
                elapsed = int((time.perf_counter() - started_perf) * 1000)
                err_msg = ext_res.error_message or f"Chrome Extension step {planned_step.step_number} failed."
                if ext_res.diagnostics:
                    try:
                        from app.services.diagnostics import save_failure_diagnostics

                        d = ext_res.diagnostics
                        saved_diag = save_failure_diagnostics(
                            engine="chrome_extension",
                            stage=f"step_{planned_step.step_number}_{action_name}",
                            task_id=task.id,
                            url=str(d.get("url") or last_url or ""),
                            title=str(d.get("title") or ext_res.page_title or ""),
                            ready_state=str(d.get("readyState") or ""),
                            total_cards=int(d.get("totalCards") or 0),
                            visible_cards=int(d.get("visibleCards") or 0),
                            html=d.get("html"),
                            screenshot_data_url=d.get("screenshotDataUrl"),
                            timings_ms=d.get("timingsMs") if isinstance(d.get("timingsMs"), dict) else None,
                            extra={"error_message": err_msg, "nav_race": d.get("navRace")},
                        )
                        self._add_log(
                            db,
                            task.id,
                            "INFO",
                            "diagnostics",
                            f"Saved Chrome Extension failure diagnostics to '{saved_diag.get('jsonPath')}'.",
                            saved_diag,
                        )
                    except Exception as diag_exc:
                        logger.warning("Failed to save Chrome Extension diagnostics: %s", diag_exc)
                if db_step is not None:
                    db_step.status = "failed"
                    db_step.duration_ms = elapsed
                    db_step.note = err_msg
                task.status = "failed"
                task.completed_at = datetime.now(timezone.utc)
                task.duration_ms = (task.duration_ms or 0) + elapsed
                task.error_message = err_msg
                task.verifications_json = self._build_verifications(
                    plan, task.steps, passed=False, failure_reason=err_msg
                )
                self._add_log(db, task.id, "ERROR", "chrome_extension", err_msg)
                self.extension_bridge.mark_task_finished(task.id, user_id=task.user_id)
                db.commit()
                db.refresh(task)
                return task

            if ext_res.extracted_data:
                req_count = parse_requested_count(task.prompt)
                is_product = (ext_res.record_type or "product") == "product"
                record_limit = (
                    min(max(req_count, 1), 10)
                    if is_product and req_count is not None
                    else (5 if is_product else max(len(ext_res.extracted_data), 40))
                )
                raw_dom = {
                    "record_type": ext_res.record_type or "product",
                    "page_url": last_url,
                    "page_title": ext_res.page_title or "",
                    "dom_hrefs": ext_res.dom_hrefs or [],
                    "records": ext_res.extracted_data,
                }
                v_rep = BrowserUseEngine.validate_and_normalize_records(
                    raw_dom,
                    limit=record_limit,
                )
                extracted_records = v_rep["verified_records"]
                structured_result = StructuredExtractionResult(
                    type="product" if v_rep["record_type"] == "product" else "generic",
                    records=extracted_records,
                    total_extracted=len(extracted_records),
                    requested_count=req_count,
                    warnings=(
                        [f"Rejected {len(v_rep['rejected_candidates'])} unverified or duplicate links."]
                        if v_rep["rejected_candidates"]
                        else []
                    ),
                )
                task.extracted_data_json = extracted_records
                task.structured_results_json = structured_result.model_dump(mode="json")

            if db_step is not None:
                db_step.status = "completed"
                db_step.note = ext_res.note or f"Completed {action_name} in Chrome Extension."
            self._add_log(
                db,
                task.id,
                "INFO",
                "chrome_extension",
                f"Step {planned_step.step_number} ({action_name}) completed on '{last_url}'.",
                {"step_number": planned_step.step_number, "url": last_url},
            )
            db.commit()

        self._cleanup_excel_session(task.id)
        total_elapsed = int((time.perf_counter() - started_perf) * 1000)
        task.duration_ms = (task.duration_ms or 0) + total_elapsed
        task.extracted_data_json = extracted_records
        if structured_result is not None:
            task.structured_results_json = structured_result.model_dump(mode="json")
        task.verifications_json = self._build_verifications(plan, task.steps, passed=True)
        task.status = "completed"
        task.completed_at = datetime.now(timezone.utc)
        task.error_message = None
        self._add_log(
            db,
            task.id,
            "INFO",
            "chrome_extension",
            f"Chrome Extension task completed ({len(extracted_records)} verified record(s)).",
        )
        self.extension_bridge.mark_task_finished(task.id, user_id=task.user_id)
        db.commit()
        db.refresh(task)
        return task

    async def check_and_resume_after_login(
        self,
        db: Session,
        task: Task,
    ) -> Dict[str, Any]:
        """
        Check whether user-completed authentication has succeeded on the existing
        paused browser session and automatically resume execution from the exact
        saved step without restarting or opening a new browser session.
        """
        if task.status != "login_required":
            return {
                "authenticated": task.status == "completed",
                "resumed": False,
                "message": f"Task is currently in '{task.status}' state.",
                "current_url": task.target_url,
                "task": task,
            }

        sr = dict(task.structured_results_json or {})
        login_ctx = sr.get("login_context") if isinstance(sr.get("login_context"), dict) else {}
        pre_login_url = str(login_ctx.get("login_url") or "")
        resume_step = int(task.pending_approval_step or login_ctx.get("resume_step") or 1)

        if (getattr(task, "browser_engine", "playwright") or "playwright") == "chrome_extension":
            task_id_val = task.id
            task_user_id = task.user_id
            release_db_session(db)
            try:
                ext_res = await self.extension_bridge.dispatch_command(
                    task_id=task_id_val,
                    step_number=resume_step,
                    action="check_auth",
                    target=pre_login_url,
                    user_id=task_user_id,
                    timeout_seconds=15.0,
                )
            except ExtensionError as exc:
                task = self._reattach_task(db, task)
                task.error_message = exc.message
                db.commit()
                db.refresh(task)
                return {
                    "authenticated": False,
                    "resumed": False,
                    "message": exc.message,
                    "current_url": None,
                    "task": task,
                }

            task = self._reattach_task(db, task)
            is_authed = bool(ext_res.authenticated and ext_res.status == "completed")
            if not is_authed:
                err_msg = str(
                    ext_res.login_reason
                    or ext_res.error_message
                    or "Waiting for user to finish signing in in their Chrome tab."
                )
                task.error_message = err_msg
                db.commit()
                db.refresh(task)
                return {
                    "authenticated": False,
                    "resumed": False,
                    "message": err_msg,
                    "current_url": ext_res.current_url,
                    "task": task,
                }

            if "login_context" in sr:
                sr.pop("login_context", None)
                task.structured_results_json = sr or None
            task.error_message = None
            self._add_log(
                db,
                task.id,
                "INFO",
                "auth_gate",
                f"Chrome Extension verified authentication; resuming task from step {resume_step}.",
                {"resume_step": resume_step, "url": ext_res.current_url},
            )
            db.commit()
            resumed_task = await self.run_task(db, task, start_from_step=resume_step)
            return {
                "authenticated": True,
                "resumed": True,
                "message": f"Authentication succeeded; resumed from step {resume_step}.",
                "current_url": ext_res.current_url,
                "task": resumed_task,
            }

        if not task.session_id:
            return {
                "authenticated": False,
                "resumed": False,
                "message": "Browser session for login is no longer active.",
                "current_url": task.target_url,
                "task": task,
            }

        task_session_id = task.session_id
        release_db_session(db)
        try:
            auth_res = await self.browser_engine.check_session_auth_status(
                task_session_id,
                pre_login_url=pre_login_url,
            )
        except BrowserEngineError as exc:
            task = self._reattach_task(db, task)
            task.error_message = exc.message
            db.commit()
            db.refresh(task)
            return {
                "authenticated": False,
                "resumed": False,
                "message": exc.message,
                "current_url": None,
                "task": task,
            }

        task = self._reattach_task(db, task)

        if not auth_res.get("authenticated"):
            err_msg = str(
                auth_res.get("error")
                or "Waiting for user to finish signing in on the browser session."
            )
            task.error_message = err_msg
            db.commit()
            db.refresh(task)
            return {
                "authenticated": False,
                "resumed": False,
                "message": err_msg,
                "current_url": auth_res.get("current_url"),
                "task": task,
            }

        if "login_context" in sr:
            sr.pop("login_context", None)
            task.structured_results_json = sr or None
        task.error_message = None
        self._add_log(
            db,
            task.id,
            "INFO",
            "auth_gate",
            f"Authentication verified; resuming task from step {resume_step} on existing session '{task.session_id}'.",
            {"resume_step": resume_step, "url": auth_res.get("current_url")},
        )
        db.commit()

        resumed_task = await self.run_task(db, task, start_from_step=resume_step)
        return {
            "authenticated": True,
            "resumed": True,
            "message": f"Authentication succeeded; resumed from step {resume_step}.",
            "current_url": auth_res.get("current_url"),
            "task": resumed_task,
        }

    async def approve_and_resume(
        self,
        db: Session,
        task: Task,
        approve: bool = True,
        step_number: Optional[int] = None,
    ) -> Task:
        """Handle human approval decision for a paused task."""
        if task.status != "awaiting_approval":
            raise AppError(
                f"Task '{task.id}' is not awaiting approval (status={task.status}).",
                status.HTTP_409_CONFLICT,
            )

        target_step = step_number or task.pending_approval_step
        if target_step is None:
            raise AppError("No pending approval step found.", status.HTTP_400_BAD_REQUEST)

        if not approve:
            task.status = "cancelled"
            task.completed_at = datetime.now(timezone.utc)
            task.error_message = f"Human operator rejected step {target_step}."
            self._add_log(db, task.id, "INFO", "approval_gate", task.error_message)
            if task.session_id:
                await self._cleanup_session(db, task.session_id)
            self._cleanup_excel_session(task.id)
            db.commit()
            db.refresh(task)
            return task

        approved = set(task.approved_steps_json or [])
        approved.add(target_step)
        task.approved_steps_json = sorted(approved)
        self._add_log(
            db,
            task.id,
            "INFO",
            "approval_gate",
            f"Human operator approved step {target_step}; resuming execution.",
        )
        db.commit()
        return await self.run_task(
            db=db,
            task=task,
            approved_steps=approved,
            start_from_step=target_step,
        )

    async def submit_answers_and_resume(
        self,
        db: Session,
        task: Task,
        answers: Dict[str, Any],
    ) -> Task:
        """Save user-provided form answers onto a paused task and resume filling & verification."""
        if _is_gmail_task(task.prompt):
            if task.status not in ("paused", "awaiting_approval"):
                raise AppError(
                    f"Gmail task '{task.id}' cannot be updated in status '{task.status}'.",
                    status.HTTP_409_CONFLICT,
                )
            plan = TaskExecutionPlan.model_validate(task.plan_json)
            approve_send = str(answers.get("approve_and_send", "")).lower() in ("true", "1", "yes")
            return await self._run_gmail_pipeline(
                db=db,
                task=task,
                plan=plan,
                draft_overrides=answers,
                approved_send=approve_send,
            )

        if task.status != "paused":
            raise AppError(
                f"Task '{task.id}' is not paused awaiting answers (status={task.status}).",
                status.HTTP_409_CONFLICT,
            )

        cleaned_answers: Dict[str, Any] = {}
        for k, v in (answers or {}).items():
            key = str(k).strip()
            if not key:
                continue
            if isinstance(v, list):
                vals = [str(item).strip() for item in v if str(item).strip()]
                if vals:
                    cleaned_answers[key] = vals
            elif v is not None and str(v).strip():
                cleaned_answers[key] = str(v).strip()

        if not cleaned_answers:
            raise AppError("Please provide at least one answer before submitting.", status.HTTP_400_BAD_REQUEST)

        existing = self.form_engine.extract_field_values_from_prompt(task.prompt)
        merged = dict(existing)
        merged.update(cleaned_answers)

        answer_lines = []
        for k, v in cleaned_answers.items():
            val_str = ", ".join(v) if isinstance(v, list) else str(v)
            answer_lines.append(f"- {k}: {val_str}")
        task.prompt = f"{task.prompt.rstrip()}\n" + "\n".join(answer_lines)
        task.status = "running"
        task.error_message = None
        self._add_log(
            db,
            task.id,
            "INFO",
            "form_intelligence",
            f"Received {len(cleaned_answers)} user answer(s) in Task Centre; resuming form execution.",
            {"keys": list(cleaned_answers.keys())},
        )
        db.commit()

        if (
            start_from_step > 1
            and (getattr(task, "browser_engine", "playwright") or "playwright") == "chrome_extension"
        ):
            return await self._run_chrome_extension_task(
                db,
                task,
                approved_steps=approved_steps,
                start_from_step=start_from_step,
            )

        if task.plan_json is None:
            if not task.target_url and ext.active_tab_url and ext.active_tab_url.startswith(("http://", "https://")):
                task.target_url = ext.active_tab_url
            task = await self.plan_task(db, task)
            if task.status == "paused" or task.plan_json is None:
                return task

        plan = TaskExecutionPlan.model_validate(task.plan_json)
        handle = await self.browser_engine.create_session(
            headless=task.headless,
            label=f"Task {task.id}",
        )
        task.session_id = handle.id
        db.add(
            BrowserSession(
                id=handle.id,
                label=handle.label,
                engine=handle.engine,
                status=handle.status,
                current_url=handle.current_url,
                page_title=handle.page_title,
                viewport=handle.viewport,
                last_heartbeat=handle.last_heartbeat,
            )
        )
        db.commit()

        return await self._run_google_form_pipeline(
            db=db,
            task=task,
            plan=plan,
            session_id=handle.id,
            started_perf=time.perf_counter(),
            field_values=merged,
        )

    async def cancel_task(self, db: Session, task: Task) -> Task:
        """Safely cancel a task and terminate any active browser session."""
        if task.status in ("completed", "failed", "cancelled"):
            return task

        task.status = "cancelled"
        task.completed_at = datetime.now(timezone.utc)
        task.error_message = "Task cancelled by operator."
        for step in task.steps:
            if step.status in ("running", "awaiting_approval"):
                step.status = "failed"
                step.note = "Cancelled by operator"

        self._add_log(db, task.id, "INFO", "orchestrator", "Task cancelled by operator.")
        if task.session_id:
            await self._cleanup_session(db, task.session_id)
        self._cleanup_excel_session(task.id)

        db.commit()
        db.refresh(task)
        return task

    def _resolve_excel_save_path(self, task_id: str, step: PlannedStep) -> Path:
        candidates = [step.input_value, step.target_description]
        for raw in candidates:
            if raw:
                cleaned = raw.strip()
                if any(cleaned.lower().endswith(ext) for ext in ALLOWED_EXCEL_EXTENSIONS):
                    return self.excel_engine.resolve_workbook_path(cleaned, must_exist=False)
        existing = self._task_excel_paths.get(task_id)
        if existing is not None:
            return existing
        return self.excel_engine.resolve_workbook_path(f"{task_id}.xlsx", must_exist=False)

    def _requires_excel_approval(self, task_id: str, step: PlannedStep) -> Optional[str]:
        haystack = " ".join(
            filter(
                None,
                [
                    step.target_description,
                    step.expected_outcome,
                    step.verification_criteria,
                    step.input_value,
                ],
            )
        )
        match = _EXCEL_DESTRUCTIVE_RE.search(haystack)
        if match:
            return f"Destructive Excel operation ('{match.group(0)}') in step {step.step_number} requires human approval."

        if step.action_type == "excel_open":
            raw_path = (step.input_value or step.target_description).strip()
            if raw_path.lower().endswith(".xlsm"):
                return f"Opening macro-enabled workbook '{raw_path}' in step {step.step_number} requires human approval."

        if step.action_type == "excel_save":
            try:
                target_path = self._resolve_excel_save_path(task_id, step)
                if target_path.is_file():
                    return (
                        f"Overwriting existing Excel workbook '{target_path.name}' "
                        f"in step {step.step_number} requires human approval."
                    )
            except ExcelEngineError:
                pass
        return None

    def _execute_excel_step(
        self,
        task_id: str,
        step: PlannedStep,
        merged_structured: Optional[StructuredExtractionResult] = None,
    ) -> tuple[str, List[Any]]:
        action = step.action_type
        excel_sid = self._task_excel_sessions.get(task_id)
        if excel_sid and not self.excel_engine.has_session(excel_sid):
            excel_sid = None

        if action == "excel_create":
            if (
                merged_structured is not None
                and merged_structured.requested_count is not None
                and len(merged_structured.records) < merged_structured.requested_count
            ):
                raise ExcelEngineError(
                    f"Insufficient validated records before Excel creation: "
                    f"requested {merged_structured.requested_count}, found {len(merged_structured.records)}."
                )
            raw_target = step.target_description.strip()
            raw_input = (step.input_value or "").strip()
            target_is_file = any(raw_target.lower().endswith(ext) for ext in ALLOWED_EXCEL_EXTENSIONS)
            input_is_file = any(raw_input.lower().endswith(ext) for ext in ALLOWED_EXCEL_EXTENSIONS)

            file_candidate: Optional[str] = None
            sheet_name: Optional[str] = None
            if target_is_file:
                file_candidate = raw_target
                if raw_input and not input_is_file:
                    sheet_name = raw_input[:31]
            else:
                sheet_name = raw_target[:31]
                if input_is_file:
                    file_candidate = raw_input

            if excel_sid is None:
                excel_sid = self.excel_engine.create_workbook(sheet_name=sheet_name)
                self._task_excel_sessions[task_id] = excel_sid
            if file_candidate:
                self._task_excel_paths[task_id] = self.excel_engine.resolve_workbook_path(
                    file_candidate, must_exist=False
                )
            self._task_excel_sheets[task_id] = sheet_name
            return f"Created isolated Excel workbook (sheet={sheet_name or 'default'}).", []

        if action == "excel_open":
            raw_path = (step.input_value or step.target_description).strip()
            resolved = self.excel_engine.resolve_workbook_path(raw_path, must_exist=True)
            if excel_sid is not None:
                self.excel_engine.close_session(excel_sid)
            excel_sid = self.excel_engine.open_workbook(resolved)
            self._task_excel_sessions[task_id] = excel_sid
            self._task_excel_paths[task_id] = resolved
            return f"Opened Excel workbook '{resolved.name}'.", []

        if excel_sid is None:
            if action in ("excel_save", "excel_read", "excel_format"):
                raise ExcelEngineError(
                    f"Cannot execute {action}: no active Excel workbook session exists for task '{task_id}'."
                )
            excel_sid = self.excel_engine.create_workbook()
            self._task_excel_sessions[task_id] = excel_sid

        sheet_name = self._task_excel_sheets.get(task_id)

        if action == "excel_write":
            raw_val = (step.input_value or "").strip()
            is_placeholder = (
                not raw_val
                or "${" in raw_val
                or ("<" in raw_val and ">" in raw_val)
                or "extracted" in raw_val.lower()
                or ("company" in raw_val.lower() and "data" in raw_val.lower())
            )
            merged_records = _get_structured_records(merged_structured)
            if (
                merged_records
                and (
                    is_placeholder
                    or (
                        ":" in step.target_description
                        and not isinstance(
                            _parse_excel_input(step.input_value, step.target_description),
                            list,
                        )
                    )
                )
            ):
                # Read existing Row 1 headers if available so fields align by column semantics
                sheet_headers: List[str] = []
                try:
                    hdr_raw = self.excel_engine.read_cells(excel_sid, "A1:Z1", sheet_name=sheet_name)
                    if isinstance(hdr_raw, list) and hdr_raw:
                        first_row = hdr_raw[0] if isinstance(hdr_raw[0], (list, tuple)) else hdr_raw
                        sheet_headers = [str(c).strip() for c in first_row if c is not None and str(c).strip()]
                except Exception:
                    sheet_headers = []

                coord_part = step.target_description.split("!")[-1].strip()
                range_m = re.match(r"^([A-Za-z]+)[0-9]+:([A-Za-z]+)[0-9]+$", coord_part)
                col_count = 2
                if range_m:
                    col_count = max(
                        2,
                        column_index_from_string(range_m.group(2).upper())
                        - column_index_from_string(range_m.group(1).upper())
                        + 1,
                    )
                elif sheet_headers:
                    col_count = len(sheet_headers)

                rows_to_write: List[List[Any]] = []
                if sheet_headers and len(sheet_headers) >= 2:
                    use_headers = sheet_headers[:col_count] if range_m else sheet_headers
                    for rec in merged_records:
                        row_vals = [_map_record_value_for_header(rec, hdr) for hdr in use_headers]
                        if any(str(v).strip() not in ("", "N/A") for v in row_vals):
                            rows_to_write.append(row_vals)
                else:
                    has_prices = any(rec.get("price") is not None for rec in merged_records)
                    for rec in merged_records:
                        name = sanitize_missing_value(rec.get("title") or rec.get("company_name") or rec.get("name"), "")
                        site = normalize_url_value(rec.get("url") or rec.get("website")) or "N/A"
                        price = rec.get("price")
                        price_txt = "N/A" if price is None else str(price)
                        if col_count >= 3 or has_prices:
                            if name and (site != "N/A" or price_txt != "N/A"):
                                rows_to_write.append([name, price_txt, site])
                        elif name and site != "N/A":
                            rows_to_write.append([name, site])
                if not rows_to_write:
                    raise ExcelEngineError(
                        "No valid extracted records available to write to Excel."
                    )
                # If target is a single-row start cell like Companies!A2..A6, write the matching record row
                row_m = re.match(r"^[A-Za-z]+([1-9][0-9]*)$", coord_part)
                if row_m and int(row_m.group(1)) >= 2:
                    rec_idx = int(row_m.group(1)) - 2
                    parsed = [rows_to_write[rec_idx]] if rec_idx < len(rows_to_write) else rows_to_write
                else:
                    parsed = rows_to_write
            else:
                parsed = _sanitize_excel_write_values(_parse_excel_input(step.input_value, step.target_description))
            self.excel_engine.write_cells(
                excel_sid,
                step.target_description,
                parsed,
                sheet_name=sheet_name,
            )
            written_map = _expand_written_cells(step.target_description, parsed)
            self._task_excel_written.setdefault(task_id, {}).update(written_map)
            return f"Wrote {len(written_map)} cell(s) to {step.target_description}.", []

        if action == "excel_read":
            val = self.excel_engine.read_cells(
                excel_sid,
                step.target_description,
                sheet_name=sheet_name,
            )
            return f"Read {step.target_description}.", [{"range": step.target_description, "values": val}]

        if action == "excel_format":
            res = self.excel_engine.format_cells(
                excel_sid,
                step.target_description,
                format_spec=step.input_value,
                sheet_name=sheet_name,
            )
            return f"Formatted {step.target_description} ({', '.join(res['applied'])}).", []

        if action == "excel_save":
            target_path = self._resolve_excel_save_path(task_id, step)
            saved_path = self.excel_engine.save_workbook(excel_sid, target_path)
            self._task_excel_paths[task_id] = saved_path
            return f"Saved workbook to '{saved_path}'.", []

        if action == "excel_verify":
            saved_path = self._task_excel_paths.get(task_id)
            written = self._task_excel_written.get(task_id, {})
            if saved_path and saved_path.is_file() and written:
                ver_res = self.excel_engine.verify_saved_values(
                    saved_path,
                    expected_cells=written,
                    sheet_name=sheet_name,
                )
                if not ver_res.verified:
                    raise ExcelEngineError(
                        f"Excel verification failed: {ver_res.mismatches}"
                    )
                return f"Verified {ver_res.checked_cells} cell(s) via openpyxl.", []
            live_val = self.excel_engine.read_cells(
                excel_sid,
                step.target_description,
                sheet_name=sheet_name,
            )
            return f"Verified live range {step.target_description}: {live_val}.", []

        raise ExcelEngineError(f"Unsupported Excel action: {action}")

    def _cleanup_excel_session(self, task_id: str) -> None:
        excel_sid = self._task_excel_sessions.pop(task_id, None)
        if excel_sid:
            try:
                self.excel_engine.close_session(excel_sid)
            except Exception as exc:
                logger.warning("Failed to close Excel session %s: %s", excel_sid, exc)
        self._task_excel_written.pop(task_id, None)
        self._task_excel_paths.pop(task_id, None)
        self._task_excel_sheets.pop(task_id, None)

    async def _cleanup_session(self, db: Session, session_id: Optional[str]) -> None:
        if not session_id:
            return
        try:
            await self.browser_engine.close_session(session_id)
        except BrowserSessionNotFoundError:
            pass
        sess_row = db.get(BrowserSession, session_id)
        if sess_row is not None:
            sess_row.status = "terminated"
            sess_row.last_heartbeat = datetime.now(timezone.utc)

    @staticmethod
    def _attach_description_to_next_video(
        records: List[Dict[str, Any]], desc_text: str
    ) -> None:
        """Attach extracted video description & parsed recipe fields to the next unenriched video record."""
        for rec in records:
            if rec.get("_desc_attached"):
                continue
            rec["_desc_attached"] = True
            if desc_text:
                rec["description"] = desc_text[:500]
                low = desc_text.lower()
                ing_match = re.search(
                    r"(?:ingredients?\s*:?)(.+?)(?:instructions?|method|steps|directions|prep|cook|$)",
                    desc_text,
                    re.IGNORECASE | re.DOTALL,
                )
                inst_match = re.search(
                    r"(?:instructions?|method|steps|directions)\s*:?(.+?)(?:notes?|subscribe|$)",
                    desc_text,
                    re.IGNORECASE | re.DOTALL,
                )
                time_match = re.search(
                    r"(?:cook(?:ing)?\s*time|prep\s*time|total\s*time)\s*:?\s*([^\n,;]{2,40})",
                    desc_text,
                    re.IGNORECASE,
                )
                rec["ingredients"] = ing_match.group(1).strip()[:300] if ing_match else "Unavailable"
                rec["instructions"] = inst_match.group(1).strip()[:300] if inst_match else "Unavailable"
                rec["cooking_time"] = time_match.group(1).strip() if time_match else "Unavailable"
                if "recipe" in low and rec.get("title"):
                    rec["recipe_name"] = rec["title"]
                else:
                    rec.setdefault("recipe_name", "Unavailable")
            break

    @staticmethod
    def _finalize_requested_metadata_fields(
        prompt: str, records: List[Dict[str, Any]]
    ) -> None:
        """Ensure requested channel/recipe fields are explicitly populated or marked 'Unavailable'."""
        low = prompt.lower()
        wants_channel = "channel" in low
        wants_recipe = any(
            kw in low for kw in ("recipe", "ingredient", "instruction", "cooking time")
        )
        for rec in records:
            rec.pop("_desc_attached", None)
            if wants_channel and not str(rec.get("channel_name") or "").strip():
                rec["channel_name"] = "Unavailable"
            if wants_recipe:
                for field in ("recipe_name", "ingredients", "instructions", "cooking_time"):
                    if not str(rec.get(field) or "").strip():
                        rec[field] = "Unavailable"

    @staticmethod
    def _is_extracted_data_verification(
        step: PlannedStep,
        merged_structured: Optional[StructuredExtractionResult],
    ) -> bool:
        """
        Distinguish extracted-data assertions (e.g. `extracted_titles`, `extracted_urls`,
        `video_titles`, or dummy `body` steps whose criteria verify compiled records)
        from live DOM selector assertions (e.g. `#price`, `.results`, `h1`).
        """
        if merged_structured is None:
            return False
        target = step.target_description.strip()
        low = target.lower()
        if low in ("body", "html", "document"):
            criteria_text = f"{step.expected_outcome} {step.verification_criteria}".lower()
            if any(
                kw in criteria_text
                for kw in ("record", "extracted", "compiled", "unique", "urls", "recipe", "titles", "collection", "data")
            ):
                return True
        if any(ch in target for ch in ("#", ".", "[", "]", ">", "/", ":", "(", ")")):
            return False
        if "extracted" in low:
            return True
        if "_" in low and re.fullmatch(r"[a-z][a-z0-9_]+", low):
            return any(
                kw in low for kw in ("title", "url", "record", "result", "data", "item", "video", "story", "product")
            )
        return False

    @classmethod
    def _verify_structured_step(
        cls,
        step: PlannedStep,
        prompt: str,
        merged_structured: Optional[Any],
    ) -> tuple[bool, str]:
        """Verify persisted/merged structured records directly without querying the DOM."""
        records = _get_structured_records(merged_structured)
        if not records:
            return False, f"Verification '{step.target_description}' failed: no extracted records."

        cls._finalize_requested_metadata_fields(prompt, records)
        unique_records = deduplicate_records(records)
        req_count = _get_structured_requested_count(merged_structured)
        if req_count is None:
            req_count = parse_requested_count(prompt)
        actual_count = len(unique_records)
        if req_count is not None and actual_count < req_count:
            return (
                False,
                f"Verification '{step.target_description}' failed: requested {req_count} unique records, got {actual_count}.",
            )

        missing_titles = sum(
            1
            for r in unique_records
            if not str(
                r.get("title") or r.get("headline") or r.get("article_title") or ""
            ).strip()
        )
        if missing_titles > 0:
            return (
                False,
                f"Verification '{step.target_description}' failed: {missing_titles} record(s) missing title.",
            )

        low_prompt = prompt.lower()
        step_criteria_low = (
            f"{step.target_description} {step.expected_outcome} {step.verification_criteria}"
        ).lower()
        explicit_url_extraction = bool(
            re.search(
                r"\b(?:extract|get|find|list|capture|return|save|collect|include|with)\b[^.\n]{0,50}\b(?:urls?|links?|websites?)\b",
                low_prompt,
            )
        )
        wants_youtube_urls = "youtube" in low_prompt and explicit_url_extraction
        wants_urls = (
            wants_youtube_urls
            or "url" in step_criteria_low
            or "link" in step_criteria_low
            or explicit_url_extraction
        )
        if wants_urls:
            for r in unique_records:
                url_val = str(r.get("url") or "").strip()
                if not re.match(r"^https?://", url_val, re.IGNORECASE):
                    return (
                        False,
                        f"Verification '{step.target_description}' failed: record missing valid URL.",
                    )
                if wants_youtube_urls and not re.search(
                    r"(?:youtube\.com/watch\?(?:[^#]*&)?v=|youtu\.be/|youtube\.com/shorts/)",
                    url_val,
                    re.IGNORECASE,
                ):
                    return (
                        False,
                        f"Verification '{step.target_description}' failed: invalid YouTube video URL '{url_val}'.",
                    )

        if "channel" in low_prompt:
            missing_ch = sum(
                1 for r in unique_records if not str(r.get("channel_name") or "").strip()
            )
            if missing_ch > 0:
                return (
                    False,
                    f"Verification '{step.target_description}' failed: {missing_ch} record(s) missing channel_name or 'Unavailable'.",
                )

        if any(kw in low_prompt for kw in ("recipe", "ingredient", "instruction", "cooking time")):
            for field in ("recipe_name", "ingredients", "instructions", "cooking_time"):
                missing_f = sum(1 for r in unique_records if not str(r.get(field) or "").strip())
                if missing_f > 0:
                    return (
                        False,
                        f"Verification '{step.target_description}' failed: {missing_f} record(s) missing '{field}' or 'Unavailable'.",
                    )

        return (
            True,
            f"Verified {actual_count} unique extracted record(s) for '{step.target_description}'.",
        )

    def _verify_execution_and_extraction(
        self,
        prompt: str,
        plan: TaskExecutionPlan,
        structured: Optional[Any],
        has_extract_step: bool,
    ) -> tuple[bool, List[Dict[str, Any]], Optional[str]]:
        """
        Verify actual extracted record count, required fields, and DOM-derived integrity.
        Never marks extraction verification passed when requested records are missing.
        """
        now = datetime.now(timezone.utc).isoformat()
        checks: List[Dict[str, Any]] = []
        overall_ok = True
        failure_reasons: List[str] = []

        structured_records = _get_structured_records(structured)
        structured_type = _get_structured_type(structured)

        if has_extract_step:
            req_count = _get_structured_requested_count(structured)
            if req_count is None:
                req_count = parse_requested_count(prompt)
            actual_count = len(structured_records)

            # 1. Record count assertion
            if actual_count == 0:
                overall_ok = False
                msg = "Extraction returned 0 records."
                failure_reasons.append(msg)
                checks.append(
                    {
                        "id": f"ver-{uuid.uuid4().hex[:8]}",
                        "label": "Extracted Record Count",
                        "type": "assertion",
                        "status": "failed",
                        "detail": msg,
                        "confidence": 0.0,
                        "timestamp": now,
                    }
                )
            elif req_count is not None and actual_count < req_count:
                overall_ok = False
                msg = f"Requested {req_count} records, but extracted only {actual_count}."
                failure_reasons.append(msg)
                checks.append(
                    {
                        "id": f"ver-{uuid.uuid4().hex[:8]}",
                        "label": f"Extracted Record Count ({actual_count}/{req_count})",
                        "type": "assertion",
                        "status": "failed",
                        "detail": msg,
                        "confidence": 0.0,
                        "timestamp": now,
                    }
                )
            else:
                detail = (
                    f"Extracted {actual_count} of {req_count} requested records."
                    if req_count is not None
                    else f"Extracted {actual_count} real DOM record(s)."
                )
                checks.append(
                    {
                        "id": f"ver-{uuid.uuid4().hex[:8]}",
                        "label": "Extracted Record Count",
                        "type": "assertion",
                        "status": "passed",
                        "detail": detail,
                        "confidence": 1.0,
                        "timestamp": now,
                    }
                )

            # 2. Required field & pairing assertion
            if structured_records:
                if structured_type == "product":
                    missing_titles = sum(1 for r in structured_records if not r.get("title"))
                    bad_banner_titles = sum(
                        1
                        for r in structured_records
                        if is_promotional_or_banner_record(r.get("title"), r.get("url"), r.get("description"))
                    )
                    url_in_rating_or_price = sum(
                        1
                        for r in structured_records
                        if any(
                            isinstance(r.get(f), str)
                            and ("http://" in str(r.get(f)).lower() or "https://" in str(r.get(f)).lower())
                            for f in ("price", "rating", "review_count")
                        )
                    )
                    mismatched_models = sum(
                        1
                        for r in structured_records
                        if r.get("title")
                        and not record_matches_search_query(str(r.get("title")), prompt, str(r.get("url") or ""))
                    )
                    with_prices = sum(1 for r in structured_records if r.get("price") is not None)
                    with_ratings = sum(
                        1
                        for r in structured_records
                        if normalize_rating_value(r.get("rating")) is not None
                    )
                    wants_price = "price" in prompt.lower()
                    wants_rating = "rating" in prompt.lower()
                    if missing_titles > 0:
                        overall_ok = False
                        msg = f"{missing_titles} product record(s) missing title."
                        failure_reasons.append(msg)
                        field_ok = False
                    elif bad_banner_titles > 0:
                        overall_ok = False
                        msg = f"{bad_banner_titles} record(s) contain promotional/badge titles instead of real products."
                        failure_reasons.append(msg)
                        field_ok = False
                    elif url_in_rating_or_price > 0:
                        overall_ok = False
                        msg = f"{url_in_rating_or_price} product record(s) contain a URL in price/rating/review field."
                        failure_reasons.append(msg)
                        field_ok = False
                    elif mismatched_models > 0:
                        overall_ok = False
                        msg = f"{mismatched_models} product record(s) do not match the requested model/query."
                        failure_reasons.append(msg)
                        field_ok = False
                    elif wants_price and with_prices == 0:
                        overall_ok = False
                        msg = "Prices were requested, but 0 product records contained a valid price."
                        failure_reasons.append(msg)
                        field_ok = False
                    elif wants_rating and with_ratings == 0:
                        overall_ok = False
                        msg = "Ratings were requested, but 0 product records contained a valid rating."
                        failure_reasons.append(msg)
                        field_ok = False
                    else:
                        msg = (
                            f"All {actual_count} product records verified: valid titles, "
                            f"{with_prices}/{actual_count} prices, {with_ratings}/{actual_count} ratings."
                        )
                        field_ok = True
                elif structured_type == "article":
                    is_single_page_paragraphs = any(
                        r.get("article_title") and r.get("summary") for r in structured_records
                    )
                    missing_titles = sum(
                        1 for r in structured_records if not (r.get("headline") or r.get("article_title") or r.get("title"))
                    )
                    wants_url = any(kw in prompt.lower() for kw in ("url", "link", "href"))
                    wants_points = "point" in prompt.lower() or "score" in prompt.lower()
                    wants_author = "author" in prompt.lower() or "by " in prompt.lower()
                    missing_urls = sum(1 for r in structured_records if not r.get("url"))
                    listing_echo_urls = sum(
                        1
                        for r in structured_records
                        if r.get("url") and r.get("listing_url") and str(r.get("url")).rstrip("/") == str(r.get("listing_url")).rstrip("/")
                    )
                    with_points = sum(1 for r in structured_records if r.get("points") is not None)
                    with_author = sum(1 for r in structured_records if r.get("author"))

                    if missing_titles > 0:
                        overall_ok = False
                        msg = f"{missing_titles} article record(s) missing title/headline."
                        failure_reasons.append(msg)
                        field_ok = False
                    elif not is_single_page_paragraphs and wants_url and missing_urls > 0:
                        overall_ok = False
                        msg = f"Article URLs were requested, but {missing_urls} record(s) are missing URL."
                        failure_reasons.append(msg)
                        field_ok = False
                    elif not is_single_page_paragraphs and wants_url and listing_echo_urls == actual_count:
                        overall_ok = False
                        msg = "Extracted article URLs match the listing homepage URL instead of destination articles."
                        failure_reasons.append(msg)
                        field_ok = False
                    elif not is_single_page_paragraphs and wants_points and with_points == 0:
                        overall_ok = False
                        msg = "Points were requested, but 0 article records contained points."
                        failure_reasons.append(msg)
                        field_ok = False
                    elif not is_single_page_paragraphs and wants_author and with_author == 0:
                        overall_ok = False
                        msg = "Authors were requested, but 0 article records contained author."
                        failure_reasons.append(msg)
                        field_ok = False
                    else:
                        msg = f"All {actual_count} extracted article records verified with real DOM fields."
                        field_ok = True
                else:
                    wants_product_price = (
                        "price" in prompt.lower()
                        and any(kw in prompt.lower() for kw in ("product", "laptop", "shop", "ecommerce"))
                        and not any("workbook_path" in r for r in structured_records)
                    )
                    empty_rows = sum(
                        1 for r in structured_records if not any(v is not None and str(v).strip() for v in r.values())
                    )
                    if wants_product_price:
                        overall_ok = False
                        msg = "Product prices were requested, but structured product extraction did not capture prices."
                        failure_reasons.append(msg)
                        field_ok = False
                    elif empty_rows > 0:
                        overall_ok = False
                        msg = f"{empty_rows} extracted record(s) contain no valid DOM values."
                        failure_reasons.append(msg)
                        field_ok = False
                    else:
                        msg = f"All {actual_count} extracted {structured_type} records contain non-empty DOM values."
                        field_ok = True

                checks.append(
                    {
                        "id": f"ver-{uuid.uuid4().hex[:8]}",
                        "label": "Required Fields & Record Pairing",
                        "type": "dom",
                        "status": "passed" if field_ok else "failed",
                        "detail": msg,
                        "confidence": 1.0 if field_ok else 0.0,
                        "timestamp": now,
                    }
                )

        # 3. Plan-level criteria
        failure_summary = "; ".join(failure_reasons) if failure_reasons else None
        for criterion in plan.verification_criteria:
            checks.append(
                {
                    "id": f"ver-{uuid.uuid4().hex[:8]}",
                    "label": criterion,
                    "type": "assertion",
                    "status": "passed" if overall_ok else "failed",
                    "detail": (
                        "Verified by Playwright execution & structured data checks"
                        if overall_ok
                        else (failure_summary or "Verification failed")
                    ),
                    "confidence": 1.0 if overall_ok else 0.0,
                    "timestamp": now,
                }
            )

        return overall_ok, checks, failure_summary

    def _build_verifications(
        self,
        plan: TaskExecutionPlan,
        steps: List[TaskExecutionStep],
        passed: bool,
        failure_reason: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        now = datetime.now(timezone.utc).isoformat()
        excel_saved = any(
            (s.action or "").startswith("excel_save") and s.status == "completed"
            for s in steps
        )
        extract_done = any(
            (s.action or "") == "extract" and s.status == "completed"
            for s in steps
        )
        results: List[Dict[str, Any]] = []
        for criterion in plan.verification_criteria:
            low = criterion.lower()
            if passed:
                detail = "Verified by Playwright execution"
            elif any(k in low for k in ("excel", "workbook", "sheet", "header", "saved", "file")):
                detail = (
                    "Excel workbook saved."
                    if excel_saved
                    else "Not executed: upstream step failed before Excel workbook creation/saving."
                )
            elif any(k in low for k in ("extract", "identif", "compan", "record", "search", "website")):
                detail = (
                    "Extraction completed."
                    if extract_done
                    else f"Blocked before extraction: {failure_reason or 'search step failed'}"
                )
            else:
                detail = f"Not verified due to earlier failure: {failure_reason or 'execution did not complete'}"
            results.append(
                {
                    "id": f"ver-{uuid.uuid4().hex[:8]}",
                    "label": criterion,
                    "type": "assertion",
                    "status": "passed" if passed else "failed",
                    "detail": detail,
                    "confidence": 1.0 if passed else 0.0,
                    "timestamp": now,
                }
            )
        return results

    async def run_cross_website_task(
        self,
        db: Session,
        task: Task,
        *,
        objective: str,
        urls: List[str],
        requested_fields: Optional[List[str]] = None,
        preplanned_plan: Optional[TaskExecutionPlan] = None,
    ) -> CrossWebsiteComparisonReport:
        """
        Execute a Cross-Website Intelligence task:
        1. Generate an extraction plan via the existing AI Planner.
        2. Visit each website independently in an isolated Playwright session.
        3. Normalize fields, detect duplicates/missing/conflicting values, and verify.
        """
        from app.services.cross_website import (
            build_comparison_report,
            build_cross_website_search_query,
            extract_product_keywords,
            filter_relevant_cross_website_records,
            normalize_record_fields,
            site_label_from_url,
        )

        started_perf = time.perf_counter()
        task.status = "planning"
        task.started_at = datetime.now(timezone.utc)
        self._add_log(
            db,
            task.id,
            "INFO",
            "cross_website",
            f"Starting Cross-Website Intelligence across {len(urls)} websites.",
            {"urls": urls, "objective": objective},
        )
        db.commit()

        # 1. Generate plan (reuse preplanned_plan on replay, or deterministic plan for dedicated engine)
        if preplanned_plan is not None:
            plan = preplanned_plan
        elif hasattr(self.browser_engine, "cross_website_search_and_extract"):
            plan = TaskExecutionPlan(
                task_objective=objective,
                ordered_steps=[
                    PlannedStep(
                        step_number=idx,
                        action_type="navigate" if idx == 1 else "extract",
                        target_description=u if idx == 1 else "product_page",
                        expected_outcome=f"Search and extract {objective} on {site_label_from_url(u)}",
                        verification_criteria=f"Extracted or reported status for {site_label_from_url(u)}",
                    )
                    for idx, u in enumerate(urls, 1)
                ],
                verification_criteria=[
                    f"Independently process all {len(urls)} websites without Bing/Google"
                ],
                provider="deterministic",
            )
        else:
            try:
                plan = await self.ai_router.generate_plan(
                    f"{objective} (Compare across websites: {', '.join(urls)})"
                )
            except AIProviderError as exc:
                msg = f"AI planning failed: {exc}"
                task.status = "failed"
                task.completed_at = datetime.now(timezone.utc)
                task.duration_ms = int((time.perf_counter() - started_perf) * 1000)
                task.error_message = msg
                self._add_log(db, task.id, "ERROR", "ai_planner", msg)
                db.commit()
                db.refresh(task)
                return build_comparison_report(
                    task_id=task.id,
                    objective=objective,
                    urls=urls,
                    site_results=[],
                    requested_fields=requested_fields,
                )

        # Reject/filter unrelated Excel, Gmail, or form-fill actions from Cross-Website plans
        plan, disallowed_names = sanitize_cross_website_plan(plan, objective)
        if disallowed_names:
            self._add_log(
                db,
                task.id,
                "WARNING",
                "cross_website",
                f"Rejected unrelated non-comparison actions from AI plan: {', '.join(disallowed_names)}",
                {"rejected_actions": disallowed_names},
            )

        task.plan_json = plan.model_dump(mode="json")
        task.status = "running"
        db.commit()

        # Determine safe extraction target from allowed extract steps only
        extract_target = "body"
        extract_instruction = objective
        for p_step in plan.ordered_steps:
            if p_step.action_type == "extract" and p_step.target_description.strip():
                extract_target = p_step.target_description.strip()
                extract_instruction = p_step.expected_outcome or objective
                break

        site_results: List[CrossWebsiteSiteResult] = []
        verifications: List[Dict[str, Any]] = []
        all_normalized_records = []
        now_iso = datetime.now(timezone.utc).isoformat()

        search_query = build_cross_website_search_query(objective, urls=urls)
        product_keywords = extract_product_keywords(objective, urls=urls)

        # 2. Visit each website independently with failure isolation
        _CROSS_SITE_TIMEOUT_SECONDS = 55.0
        for idx, site_url in enumerate(urls, 1):
            db.refresh(task)
            if task.status == "cancelled":
                self._add_log(
                    db,
                    task.id,
                    "INFO",
                    "cross_website",
                    "Cross-Website execution stopped because task was cancelled.",
                )
                db.commit()
                break

            label = site_label_from_url(site_url)
            step_row = TaskExecutionStep(
                task_id=task.id,
                step_index=idx,
                action="cross_website_extract",
                target=site_url,
                status="running",
            )
            db.add(step_row)
            self._add_log(
                db,
                task.id,
                "INFO",
                "cross_website",
                f"[{idx}/{len(urls)}] Opening browser session for {label}.",
                {"url": site_url, "stage": "session_start"},
            )
            db.commit()

            site_perf = time.perf_counter()
            site_session_id: Optional[str] = None

            async def _execute_site_pipeline() -> StepExecutionResult:
                nonlocal site_session_id
                handle = await self.browser_engine.create_session(
                    headless=task.headless,
                    label=f"Cross-Web {label}",
                    block_heavy_resources=True,
                )
                site_session_id = handle.id

                from urllib.parse import quote_plus, urlparse, urlparse as _urlparse

                parsed_site = _urlparse(site_url)
                initial_nav_url = site_url
                if search_query and (parsed_site.path or "") in ("", "/"):
                    if "amazon." in label:
                        initial_nav_url = f"https://www.amazon.in/s?k={quote_plus(search_query)}"
                    elif "flipkart." in label:
                        initial_nav_url = f"https://www.flipkart.com/search?q={quote_plus(search_query)}"

                self._add_log(
                    db,
                    task.id,
                    "INFO",
                    "cross_website",
                    f"[{idx}/{len(urls)}] Navigating to {initial_nav_url}.",
                    {"url": initial_nav_url, "stage": "navigate"},
                )
                db.commit()

                nav_step = PlannedStep(
                    step_number=1,
                    action_type="navigate",
                    target_description=initial_nav_url,
                    expected_outcome=f"Load {initial_nav_url}",
                    verification_criteria=f"{label} loaded",
                )
                t_nav_site = time.perf_counter()
                nav_res = await self.browser_engine.execute_step(
                    session_id=site_session_id,
                    step=nav_step,
                    approved=True,
                    instruction=objective,
                    wait_until="commit",
                    timeout_ms=20000,
                    max_5xx_retries=1,
                )
                self._add_log(
                    db,
                    task.id,
                    "INFO",
                    "cross_website",
                    f"[{idx}/{len(urls)}] Search navigation on {label} completed ({int((time.perf_counter() - t_nav_site) * 1000)}ms).",
                    {"url": initial_nav_url, "stage": "navigate_done"},
                )
                db.commit()
                if getattr(nav_res, "status", "completed") != "completed":
                    raise BrowserActionError(
                        getattr(nav_res, "error_message", None)
                        or f"Navigation to {initial_nav_url} did not complete (status={getattr(nav_res, 'status', 'unknown')})."
                    )

                self._add_log(
                    db,
                    task.id,
                    "INFO",
                    "cross_website",
                    f"[{idx}/{len(urls)}] Searching {label} and extracting product data.",
                    {"url": site_url, "stage": "extract"},
                )
                db.commit()

                if hasattr(self.browser_engine, "cross_website_search_and_extract"):
                    cw_stage_logs: List[str] = []
                    try:
                        structured_ext = await self.browser_engine.cross_website_search_and_extract(
                            session_id=site_session_id,
                            site_url=site_url,
                            search_query=search_query,
                            keywords=product_keywords,
                            stage_logs=cw_stage_logs,
                        )
                    except TypeError:
                        structured_ext = await self.browser_engine.cross_website_search_and_extract(
                            session_id=site_session_id,
                            site_url=site_url,
                            search_query=search_query,
                            keywords=product_keywords,
                        )
                    finally:
                        for s_msg in cw_stage_logs:
                            self._add_log(
                                db,
                                task.id,
                                "INFO",
                                "cross_website",
                                f"[{idx}/{len(urls)}] {s_msg}",
                                {"url": site_url, "stage": "sub_stage"},
                            )
                        if cw_stage_logs:
                            db.commit()
                    return StepExecutionResult(
                        step_number=2,
                        action_type="extract",
                        target_description=extract_target,
                        status="completed",
                        duration_ms=0,
                        current_url=site_url,
                        extracted_data=structured_ext.records,
                        structured_extraction=structured_ext,
                    )

                ext_step = PlannedStep(
                    step_number=2,
                    action_type="extract",
                    target_description=extract_target,
                    expected_outcome=extract_instruction,
                    verification_criteria=f"Extracted records from {label}",
                )
                if ext_step.action_type not in ALLOWED_CROSS_WEBSITE_ACTIONS or _is_excel_step(ext_step):
                    raise BrowserActionError(
                        f"Disallowed action '{ext_step.action_type}' blocked before execution."
                    )
                return await self.browser_engine.execute_step(
                    session_id=site_session_id,
                    step=ext_step,
                    approved=False,
                    instruction=objective,
                )

            release_db_session(db)
            try:
                site_task = asyncio.create_task(_execute_site_pipeline())
                done, _ = await asyncio.wait(
                    {site_task},
                    timeout=_CROSS_SITE_TIMEOUT_SECONDS,
                )
                task = self._reattach_task(db, task)
                if step_row not in db:
                    try:
                        db.add(step_row)
                    except Exception:
                        step_row = db.merge(step_row)
                if site_task not in done:
                    site_task.cancel()
                    try:
                        await asyncio.wait({site_task}, timeout=2.0)
                    except Exception:
                        pass
                    raise BrowserTimeoutError(
                        f"Timed out after {int(_CROSS_SITE_TIMEOUT_SECONDS)}s while processing {label}."
                    )
                ext_res = await site_task

                if ext_res.status == "pending":
                    raise BrowserActionError(
                        f"Extraction step remained pending on {label}; no data extracted."
                    )

                if ext_res.status == "awaiting_approval":
                    dur = int((time.perf_counter() - site_perf) * 1000)
                    reason = ext_res.approval_reason or f"Human approval required on {label}."
                    step_row.status = "awaiting_approval"
                    step_row.duration_ms = dur
                    step_row.note = reason
                    site_results.append(
                        CrossWebsiteSiteResult(
                            website_url=site_url,
                            website_label=label,
                            status="awaiting_approval",
                            duration_ms=dur,
                            error_message=reason,
                            verification_passed=False,
                            verification_detail=reason,
                        )
                    )
                    verifications.append(
                        {
                            "id": f"ver-{uuid.uuid4().hex[:8]}",
                            "label": f"{label} Extraction",
                            "type": "assertion",
                            "status": "pending",
                            "detail": reason,
                            "confidence": 0.0,
                            "timestamp": now_iso,
                        }
                    )
                    self._add_log(db, task.id, "INFO", "cross_website", reason, {"url": site_url})
                    continue

                if ext_res.status != "completed":
                    raise BrowserActionError(
                        getattr(ext_res, "error_message", None)
                        or f"Extraction did not complete on {label} (status={ext_res.status})."
                    )

                raw_records: List[Dict[str, Any]] = []
                if ext_res.structured_extraction and ext_res.structured_extraction.records:
                    raw_records = list(ext_res.structured_extraction.records)
                elif ext_res.extracted_data:
                    for item in ext_res.extracted_data:
                        if isinstance(item, dict):
                            raw_records.append(item)
                        elif str(item).strip():
                            raw_records.append({"title": str(item).strip()})

                if not raw_records:
                    raise BrowserActionError(f"No structured records extracted from {label}.")

                filtered_records = filter_relevant_cross_website_records(
                    raw_records,
                    objective=objective,
                    website_url=site_url,
                    urls=urls,
                )
                if not filtered_records:
                    raise BrowserActionError(
                        f"Extracted records from {label} did not match requested product '{objective}' with complete title and product URL."
                    )
                if len(filtered_records) < len(raw_records):
                    self._add_log(
                        db,
                        task.id,
                        "INFO",
                        "cross_website",
                        f"Filtered {len(raw_records) - len(filtered_records)} irrelevant or incomplete record(s) from {label}.",
                        {"url": site_url, "kept": len(filtered_records), "raw": len(raw_records)},
                    )

                norm_recs = [
                    normalize_record_fields(r, site_url, requested_fields=requested_fields)
                    for r in filtered_records
                ]
                all_normalized_records.extend(norm_recs)
                dur = int((time.perf_counter() - site_perf) * 1000)
                ver_msg = f"Extracted and verified {len(norm_recs)} record(s) from {label}."
                step_row.status = "completed"
                step_row.duration_ms = dur
                step_row.note = ver_msg
                site_results.append(
                    CrossWebsiteSiteResult(
                        website_url=site_url,
                        website_label=label,
                        status="completed",
                        duration_ms=dur,
                        verification_passed=True,
                        verification_detail=ver_msg,
                        records=norm_recs,
                    )
                )
                verifications.append(
                    {
                        "id": f"ver-{uuid.uuid4().hex[:8]}",
                        "label": f"{label} ({site_url})",
                        "type": "dom",
                        "status": "passed",
                        "detail": ver_msg,
                        "confidence": 1.0,
                        "timestamp": now_iso,
                    }
                )
                self._add_log(
                    db,
                    task.id,
                    "INFO",
                    "cross_website",
                    ver_msg,
                    {"url": site_url, "record_count": len(norm_recs)},
                )
            except BrowserEngineError as exc:
                dur = int((time.perf_counter() - site_perf) * 1000)
                err_msg = exc.message
                err_low = err_msg.lower()
                is_blocked = any(
                    kw in err_low
                    for kw in (
                        "captcha",
                        "anti-bot",
                        "access denied",
                        "access restricted",
                        "http 403",
                        "http 429",
                        "rate-limited",
                        "rate limited",
                    )
                )
                is_not_found = any(
                    kw in err_low
                    for kw in (
                        "no matching individual product page",
                        "did not match requested product",
                    )
                )
                if is_blocked:
                    site_status = "blocked"
                elif is_not_found:
                    site_status = "not_found"
                else:
                    site_status = "failed"
                step_row.status = "failed"
                step_row.duration_ms = dur
                step_row.note = err_msg
                site_results.append(
                    CrossWebsiteSiteResult(
                        website_url=site_url,
                        website_label=label,
                        status=site_status,
                        duration_ms=dur,
                        error_message=err_msg,
                        verification_passed=False,
                        verification_detail=err_msg,
                    )
                )
                verifications.append(
                    {
                        "id": f"ver-{uuid.uuid4().hex[:8]}",
                        "label": f"{label} ({site_url})",
                        "type": "dom",
                        "status": "failed",
                        "detail": err_msg,
                        "confidence": 0.0,
                        "timestamp": now_iso,
                    }
                )
                self._add_log(
                    db,
                    task.id,
                    "ERROR",
                    "cross_website",
                    f"{label} failed: {err_msg}",
                    {"url": site_url, "status": site_status},
                )
            except Exception as exc:
                dur = int((time.perf_counter() - site_perf) * 1000)
                err_msg = f"Unexpected error on {label}: {exc}"
                step_row.status = "failed"
                step_row.duration_ms = dur
                step_row.note = err_msg
                site_results.append(
                    CrossWebsiteSiteResult(
                        website_url=site_url,
                        website_label=label,
                        status="failed",
                        duration_ms=dur,
                        error_message=err_msg,
                        verification_passed=False,
                        verification_detail=err_msg,
                    )
                )
                verifications.append(
                    {
                        "id": f"ver-{uuid.uuid4().hex[:8]}",
                        "label": f"{label} ({site_url})",
                        "type": "dom",
                        "status": "failed",
                        "detail": err_msg,
                        "confidence": 0.0,
                        "timestamp": now_iso,
                    }
                )
                self._add_log(db, task.id, "ERROR", "cross_website", err_msg, {"url": site_url})
            finally:
                if site_session_id:
                    close_task = asyncio.create_task(
                        self.browser_engine.close_session(site_session_id)
                    )
                    try:
                        done_close, _ = await asyncio.wait({close_task}, timeout=2.0)
                        if close_task not in done_close:
                            close_task.cancel()
                    except Exception:
                        pass

        # 3. Build normalized comparison report
        report = build_comparison_report(
            task_id=task.id,
            objective=objective,
            urls=urls,
            site_results=site_results,
            requested_fields=requested_fields,
        )

        overall_ok = report.outcome in ("success", "partial_success")
        warnings: List[str] = []
        if report.outcome == "partial_success":
            failed_sites = [s.website_label for s in site_results if s.status != "completed"]
            warnings.append(f"Partial success: failed on {', '.join(failed_sites)}.")

        verifications.append(
            {
                "id": f"ver-{uuid.uuid4().hex[:8]}",
                "label": f"Cross-Website Comparison ({report.outcome.replace('_', ' ').title()})",
                "type": "assertion",
                "status": "passed" if overall_ok else "failed",
                "detail": (
                    f"Compared {len(urls)} websites; {len(report.conflicting_values)} conflict(s), "
                    f"{len(report.missing_values)} missing value(s), {len(report.duplicates)} duplicate(s)."
                ),
                "confidence": 1.0 if report.outcome == "success" else (0.5 if overall_ok else 0.0),
                "timestamp": now_iso,
            }
        )

        task.completed_at = datetime.now(timezone.utc)
        task.duration_ms = int((time.perf_counter() - started_perf) * 1000)
        task.status = (
            "completed"
            if report.outcome == "success"
            else ("partial_success" if report.outcome == "partial_success" else "failed")
        )
        task.error_message = (
            None
            if report.outcome == "success"
            else (
                "; ".join(
                    f"{s.website_label}: {s.error_message}"
                    for s in site_results
                    if s.error_message
                )
                or "All target websites failed."
            )
        )
        task.extracted_data_json = [r.model_dump(mode="json") for r in all_normalized_records]
        task.structured_results_json = {
            "type": "generic",
            "records": [r.model_dump(mode="json") for r in all_normalized_records],
            "total_extracted": len(all_normalized_records),
            "warnings": warnings,
            "cross_website_report": report.model_dump(mode="json"),
        }
        task.verifications_json = verifications

        self._add_log(
            db,
            task.id,
            "INFO" if overall_ok else "ERROR",
            "cross_website",
            f"Cross-Website comparison finished with outcome '{report.outcome}'.",
            {
                "outcome": report.outcome,
                "conflicts": len(report.conflicting_values),
                "missing": len(report.missing_values),
                "duplicates": len(report.duplicates),
            },
        )
        db.commit()
        db.refresh(task)
        return report
