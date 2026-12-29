import copy
from datetime import datetime, timezone
import logging
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.auth import get_optional_current_user
from app.core.exceptions import NotFoundError
from app.db.session import get_db
from app.models.browser_session import BrowserSession
from app.models.execution_log import ExecutionLog
from app.models.task import Task, TaskExecutionStep
from app.models.user import User
from app.models.workflow import Workflow
from app.schemas.plan import TaskExecutionPlan
from app.schemas.task import (
    ExecutionLogItem,
    TaskAnswersRequest,
    TaskApprovalRequest,
    TaskAuthResumeResponse,
    TaskContinueRequest,
    TaskContinueResponse,
    TaskCreate,
    TaskExecuteRequest,
    TaskLogsResponse,
    TaskReplayRequest,
    TaskReplayResponse,
    TaskResponse,
    TaskStepReplayRequest,
)
from app.schemas.workflow import SaveTaskAsWorkflowRequest, WorkflowResponse
from app.services.ai_router import build_default_ai_router
from app.services.browser_engine import (
    PlaywrightBrowserEngine,
    get_browser_engine,
)
from app.services.cross_website import (
    detect_cross_website_intent,
    validate_cross_website_urls,
)
from app.services.excel_engine import get_excel_engine
from app.services.task_continuation import (
    build_parent_task_context,
    classify_continuation_command,
    detect_normal_task_continuation_intent,
    execute_task_continuation,
    find_candidate_parent_tasks,
)
from app.services.task_orchestrator import (
    TaskOrchestrator,
    _is_excel_step,
    _is_form_task,
    _is_gmail_task,
    sanitize_cross_website_plan,
)

logger = logging.getLogger("zoperator.api.tasks")
router = APIRouter(prefix="/tasks", tags=["tasks"])


def get_task_orchestrator() -> TaskOrchestrator:
    """FastAPI dependency returning the TaskOrchestrator wired to Gemini -> Groq, Playwright & Excel."""
    return TaskOrchestrator(
        ai_router=build_default_ai_router(),
        browser_engine=get_browser_engine(),
        excel_engine=get_excel_engine(),
    )


@router.get("", response_model=List[TaskResponse])
def list_tasks(db: Session = Depends(get_db)) -> List[Task]:
    """List persisted automation tasks ordered from newest to oldest."""
    stmt = (
        select(Task)
        .options(selectinload(Task.steps))
        .order_by(Task.created_at.desc())
    )
    return list(db.scalars(stmt).all())


@router.post("", response_model=TaskResponse, status_code=status.HTTP_201_CREATED)
async def create_task(
    payload: TaskCreate,
    db: Session = Depends(get_db),
    orchestrator: TaskOrchestrator = Depends(get_task_orchestrator),
    current_user: Optional[User] = Depends(get_optional_current_user),
) -> Task:
    """Persist a newly submitted task; optionally run end-to-end if auto_run=True."""
    cleaned_prompt = payload.prompt.strip()
    is_continuation = detect_normal_task_continuation_intent(cleaned_prompt)
    selected_parent: Optional[Task] = None
    continuation_candidates: List[Task] = []
    initial_status = "queued"
    initial_error: Optional[str] = None
    initial_structured: Optional[Dict[str, Any]] = None

    if is_continuation:
        resolved_mode = "autonomous"
        resolved_target_url = payload.target_url
        selected_parent, continuation_candidates = find_candidate_parent_tasks(
            db, cleaned_prompt
        )
        if selected_parent is None:
            initial_status = "paused"
            if len(continuation_candidates) > 1:
                initial_error = (
                    f"Multiple matching previous tasks found ({len(continuation_candidates)}). "
                    "Please select a specific task and click Continue Task."
                )
                initial_structured = {
                    "type": "generic",
                    "records": [
                        {
                            "candidate_task_id": c.id,
                            "prompt": c.prompt,
                            "status": c.status,
                        }
                        for c in continuation_candidates[:5]
                    ],
                    "total_extracted": len(continuation_candidates[:5]),
                    "warnings": [initial_error],
                }
            else:
                initial_error = (
                    "No previous completed or partially completed task with reusable results was found. "
                    "Run an extraction task first or use Continue Task on a specific task."
                )
    else:
        cw_detected = detect_cross_website_intent(cleaned_prompt, mode=payload.mode)
        resolved_mode = "cross_website" if cw_detected is not None else payload.mode
        resolved_target_url = (
            payload.target_url or (cw_detected[1][0] if cw_detected and cw_detected[1] else None)
        )

    task = Task(
        prompt=cleaned_prompt,
        mode=resolved_mode,
        status=initial_status,
        headless=payload.headless,
        max_steps=payload.max_steps,
        strict_verification=payload.strict_verification,
        target_url=resolved_target_url,
        browser_engine=payload.browser_engine,
        parent_task_id=selected_parent.id if selected_parent is not None else None,
        workflow_id=selected_parent.workflow_id if selected_parent is not None else None,
        user_id=current_user.id if current_user is not None else None,
        error_message=initial_error,
        structured_results_json=initial_structured,
    )
    db.add(task)
    db.flush()

    log_msg = (
        f"Continuation intent detected; linked to parent task '{selected_parent.id}'."
        if selected_parent is not None
        else (initial_error or "Task accepted and persisted in queued state.")
    )
    log_entry = ExecutionLog(
        task_id=task.id,
        level="WARNING" if initial_status == "paused" else "INFO",
        source="continuation" if is_continuation else "api",
        message=log_msg,
        metadata_json={
            "mode": task.mode,
            "browser_engine": task.browser_engine,
            "headless": task.headless,
            "parent_task_id": task.parent_task_id,
        },
    )
    db.add(log_entry)
    db.commit()
    db.refresh(task)
    logger.info("Created task %s in %s state", task.id, task.status)

    if payload.auto_run:
        if task.status == "paused":
            return task
        if task.parent_task_id:
            parent = db.scalar(
                select(Task).options(selectinload(Task.steps)).where(Task.id == task.parent_task_id)
            )
            if parent is not None:
                ctx = build_parent_task_context(db, parent)
                routing = classify_continuation_command(task.prompt, ctx)
                return await execute_task_continuation(
                    db=db,
                    orchestrator=orchestrator,
                    source_task=parent,
                    new_task=task,
                    context=ctx,
                    routing_mode=routing,
                )
        return await orchestrator.run_task(db, task)
    return task


@router.get("/{task_id}", response_model=TaskResponse)
def get_task(task_id: str, db: Session = Depends(get_db)) -> Task:
    """Retrieve a single task by ID."""
    stmt = select(Task).options(selectinload(Task.steps)).where(Task.id == task_id)
    task = db.scalar(stmt)
    if task is None:
        raise NotFoundError("Task", task_id)
    return task


@router.get("/{task_id}/logs", response_model=TaskLogsResponse)
def get_task_logs(
    task_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> TaskLogsResponse:
    """Return paginated chronological execution logs for a task."""
    task = db.get(Task, task_id)
    if task is None:
        raise NotFoundError("Task", task_id)

    total = int(
        db.scalar(
            select(func.count(ExecutionLog.id)).where(ExecutionLog.task_id == task_id)
        )
        or 0
    )

    rows = list(
        db.scalars(
            select(ExecutionLog)
            .where(ExecutionLog.task_id == task_id)
            .order_by(ExecutionLog.created_at.asc(), ExecutionLog.id.asc())
            .offset(offset)
            .limit(limit)
        ).all()
    )

    step_index_by_id: dict[str, int] = {}
    step_ids = [r.step_id for r in rows if r.step_id]
    if step_ids:
        step_rows = db.execute(
            select(TaskExecutionStep.id, TaskExecutionStep.step_index).where(
                TaskExecutionStep.id.in_(step_ids)
            )
        ).all()
        step_index_by_id = {sid: idx for sid, idx in step_rows}

    items: List[ExecutionLogItem] = []
    for row in rows:
        meta = row.metadata_json if isinstance(row.metadata_json, dict) else None
        step_num: Optional[int] = None
        if row.step_id and row.step_id in step_index_by_id:
            step_num = step_index_by_id[row.step_id]
        elif meta and isinstance(meta.get("step_number"), int):
            step_num = int(meta["step_number"])

        items.append(
            ExecutionLogItem(
                id=row.id,
                level=row.level,
                source=row.source,
                message=row.message,
                step_number=step_num,
                metadata=meta,
                created_at=row.created_at,
            )
        )

    return TaskLogsResponse(
        task_id=task_id,
        limit=limit,
        offset=offset,
        total=total,
        has_more=(offset + len(items)) < total,
        logs=items,
    )


@router.post("/{task_id}/plan", response_model=TaskResponse)
async def plan_task(
    task_id: str,
    db: Session = Depends(get_db),
    orchestrator: TaskOrchestrator = Depends(get_task_orchestrator),
) -> Task:
    """Generate and persist a validated execution plan for the task."""
    stmt = select(Task).options(selectinload(Task.steps)).where(Task.id == task_id)
    task = db.scalar(stmt)
    if task is None:
        raise NotFoundError("Task", task_id)
    return await orchestrator.plan_task(db, task)


@router.post("/{task_id}/run", response_model=TaskResponse)
async def run_task(
    task_id: str,
    db: Session = Depends(get_db),
    orchestrator: TaskOrchestrator = Depends(get_task_orchestrator),
    current_user: Optional[User] = Depends(get_optional_current_user),
) -> Task:
    """Run the full autonomous pipeline: plan (if needed) -> execute -> verify."""
    stmt = select(Task).options(selectinload(Task.steps)).where(Task.id == task_id)
    task = db.scalar(stmt)
    if task is None:
        raise NotFoundError("Task", task_id)
    if current_user is not None and not task.user_id:
        task.user_id = current_user.id
        db.commit()
        db.refresh(task)
    if task.status == "paused":
        return task
    if task.parent_task_id and task.status == "queued" and task.plan_json is None:
        parent = db.scalar(
            select(Task).options(selectinload(Task.steps)).where(Task.id == task.parent_task_id)
        )
        if parent is not None:
            ctx = build_parent_task_context(db, parent)
            routing = classify_continuation_command(task.prompt, ctx)
            return await execute_task_continuation(
                db=db,
                orchestrator=orchestrator,
                source_task=parent,
                new_task=task,
                context=ctx,
                routing_mode=routing,
            )
    return await orchestrator.run_task(db, task)


@router.post("/{task_id}/auth-status", response_model=TaskAuthResumeResponse)
async def check_task_auth_status(
    task_id: str,
    db: Session = Depends(get_db),
    orchestrator: TaskOrchestrator = Depends(get_task_orchestrator),
    current_user: Optional[User] = Depends(get_optional_current_user),
) -> TaskAuthResumeResponse:
    """Check login completion on a paused session and resume automatically when authenticated."""
    stmt = select(Task).options(selectinload(Task.steps)).where(Task.id == task_id)
    task = db.scalar(stmt)
    if task is None:
        raise NotFoundError("Task", task_id)
    if task.user_id and (current_user is None or current_user.id != task.user_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to access this task session.",
        )
    res = await orchestrator.check_and_resume_after_login(db, task)
    return TaskAuthResumeResponse(
        authenticated=res["authenticated"],
        resumed=res["resumed"],
        message=res["message"],
        current_url=res.get("current_url"),
        task=res["task"],
    )


def _is_cross_website_task(task: Task) -> bool:
    """Return True if the task is a Cross-Website comparison task."""
    if (task.mode or "").strip().lower() == "cross_website":
        return True
    if (task.prompt or "").lstrip().startswith("[Cross-Website]"):
        return True
    structured = task.structured_results_json
    if isinstance(structured, dict) and "cross_website_report" in structured:
        return True
    return (
        detect_cross_website_intent(
            task.prompt or "",
            mode=task.mode,
            structured_results=structured,
        )
        is not None
    )


def _extract_cross_website_replay_inputs(
    source_task: Task,
    plan: TaskExecutionPlan,
) -> tuple[str, List[str], Optional[List[str]]]:
    """Extract objective, validated URLs, and optional requested fields for Cross-Website replay."""
    objective = ""
    raw_urls: List[str] = []
    fields: Optional[List[str]] = None

    structured = source_task.structured_results_json
    if isinstance(structured, dict) and isinstance(structured.get("cross_website_report"), dict):
        report = structured["cross_website_report"]
        objective = str(report.get("objective") or "").strip()
        if isinstance(report.get("urls"), list):
            raw_urls = [str(u).strip() for u in report["urls"] if str(u).strip()]
        elif isinstance(report.get("sites"), list):
            raw_urls = [
                str(site.get("url") or "").strip()
                for site in report["sites"]
                if isinstance(site, dict) and str(site.get("url") or "").strip()
            ]
        if isinstance(report.get("requested_fields"), list):
            fields = [str(f).strip() for f in report["requested_fields"] if str(f).strip()] or None

    prompt_text = (source_task.prompt or "").strip()
    if not objective:
        cleaned = prompt_text
        if cleaned.startswith("[Cross-Website]"):
            cleaned = cleaned[len("[Cross-Website]") :].strip()
        if "| URLs:" in cleaned:
            obj_part, urls_part = cleaned.split("| URLs:", 1)
            objective = obj_part.strip()
            if not raw_urls:
                raw_urls = [u.strip() for u in urls_part.split(",") if u.strip()]
        else:
            objective = cleaned or "Cross-website comparison"

    if not raw_urls:
        from app.services.cross_website import KNOWN_WEBSITE_URLS

        prompt_low = prompt_text.lower()
        for name, resolved_url in KNOWN_WEBSITE_URLS.items():
            if "." not in name and name in prompt_low and resolved_url not in raw_urls:
                raw_urls.append(resolved_url)

    if not raw_urls:
        seen_urls: set[str] = set()
        for step in plan.ordered_steps:
            if step.action_type == "navigate":
                candidate = (step.target_description or "").strip()
                if candidate and candidate not in seen_urls:
                    seen_urls.add(candidate)
                    raw_urls.append(candidate)

    validated_urls = validate_cross_website_urls(raw_urls) if raw_urls else []
    return objective, validated_urls, fields


@router.post("/{task_id}/continue", response_model=TaskContinueResponse)
async def continue_task(
    task_id: str,
    payload: TaskContinueRequest,
    db: Session = Depends(get_db),
    orchestrator: TaskOrchestrator = Depends(get_task_orchestrator),
    current_user: Optional[User] = Depends(get_optional_current_user),
) -> TaskContinueResponse:
    """Continue a previous task with a new natural-language command, reusing persisted context."""
    stmt = select(Task).options(selectinload(Task.steps)).where(Task.id == task_id)
    source_task = db.scalar(stmt)
    if source_task is None:
        raise NotFoundError("Task", task_id)

    command = payload.command.strip()
    if not command:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Continuation command must not be empty.",
        )

    context = build_parent_task_context(db, source_task)
    routing_mode = classify_continuation_command(command, context)

    new_task = Task(
        prompt=command,
        mode=source_task.mode,
        status="queued",
        headless=source_task.headless if payload.headless is None else payload.headless,
        max_steps=source_task.max_steps,
        strict_verification=(
            source_task.strict_verification
            if payload.strict_verification is None
            else payload.strict_verification
        ),
        target_url=source_task.target_url,
        browser_engine=source_task.browser_engine,
        workflow_id=source_task.workflow_id,
        parent_task_id=source_task.id,
        user_id=current_user.id if current_user is not None else source_task.user_id,
    )
    db.add(new_task)
    db.flush()

    db.add(
        ExecutionLog(
            task_id=new_task.id,
            level="INFO",
            source="continuation",
            message=f"Task continuation created from '{source_task.id}' (routing={routing_mode}).",
            metadata_json={
                "parent_task_id": source_task.id,
                "routing_mode": routing_mode,
                "inherited_record_count": len(context.get("records") or []),
                "lineage_ids": context.get("lineage_ids") or [],
            },
        )
    )
    db.commit()
    db.refresh(new_task)

    if payload.auto_run:
        new_task = await execute_task_continuation(
            db=db,
            orchestrator=orchestrator,
            source_task=source_task,
            new_task=new_task,
            context=context,
            routing_mode=routing_mode,
        )

    return TaskContinueResponse(
        continuation_task_id=new_task.id,
        parent_task_id=source_task.id,
        routing_mode=routing_mode,
        status=new_task.status,
        task=new_task,
    )


@router.post("/{task_id}/replay", response_model=TaskReplayResponse)
async def replay_task(
    task_id: str,
    payload: Optional[TaskReplayRequest] = None,
    db: Session = Depends(get_db),
    orchestrator: TaskOrchestrator = Depends(get_task_orchestrator),
    current_user: Optional[User] = Depends(get_optional_current_user),
) -> TaskReplayResponse:
    """Replay a task deterministically using its stored validated plan without re-planning."""
    source_task = db.get(Task, task_id)
    if source_task is None:
        raise NotFoundError("Task", task_id)

    if not source_task.plan_json:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Task '{task_id}' has no stored execution plan to replay.",
        )

    try:
        validated_plan = TaskExecutionPlan.model_validate(source_task.plan_json)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Task '{task_id}' has an invalid stored execution plan: {exc}",
        ) from exc

    is_cross_website = _is_cross_website_task(source_task)
    cw_objective = ""
    cw_urls: List[str] = []
    cw_fields: Optional[List[str]] = None
    rejected_actions: List[str] = []

    if is_cross_website:
        cw_objective, cw_urls, cw_fields = _extract_cross_website_replay_inputs(
            source_task, validated_plan
        )
        validated_plan, rejected_actions = sanitize_cross_website_plan(
            validated_plan, cw_objective
        )
        if not validated_plan.ordered_steps:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Cross-Website task '{task_id}' has no permitted browser steps remaining "
                    "after stripping disallowed actions."
                ),
            )

    req = payload or TaskReplayRequest()
    replay_task_row = Task(
        prompt=source_task.prompt,
        mode="cross_website" if is_cross_website else source_task.mode,
        status="queued",
        headless=source_task.headless if req.headless is None else req.headless,
        max_steps=source_task.max_steps,
        strict_verification=(
            source_task.strict_verification
            if req.strict_verification is None
            else req.strict_verification
        ),
        target_url=source_task.target_url,
        browser_engine=source_task.browser_engine,
        workflow_id=source_task.workflow_id,
        parent_task_id=source_task.id,
        user_id=current_user.id if current_user is not None else source_task.user_id,
        plan_json=copy.deepcopy(validated_plan.model_dump(mode="json")),
    )
    db.add(replay_task_row)
    db.flush()

    db.add(
        ExecutionLog(
            task_id=replay_task_row.id,
            level="INFO",
            source="replay",
            message=f"Deterministic replay created from task '{source_task.id}' using stored plan.",
            metadata_json={
                "parent_task_id": source_task.id,
                "reused_stored_plan": True,
                "step_count": len(validated_plan.ordered_steps),
                "plan_provider": validated_plan.provider,
                "cross_website": is_cross_website,
            },
        )
    )
    if rejected_actions:
        db.add(
            ExecutionLog(
                task_id=replay_task_row.id,
                level="WARNING",
                source="replay",
                message=(
                    "Cross-Website replay stripped disallowed actions before persistence: "
                    + ", ".join(rejected_actions)
                ),
                metadata_json={
                    "parent_task_id": source_task.id,
                    "rejected_actions": rejected_actions,
                },
            )
        )
    db.commit()
    db.refresh(replay_task_row)

    if req.auto_run:
        if is_cross_website:
            await orchestrator.run_cross_website_task(
                db=db,
                task=replay_task_row,
                objective=cw_objective,
                urls=cw_urls,
                requested_fields=cw_fields,
                preplanned_plan=validated_plan,
            )
            db.refresh(replay_task_row)
        else:
            replay_task_row = await orchestrator.run_task(db, replay_task_row)

    return TaskReplayResponse(
        replay_task_id=replay_task_row.id,
        parent_task_id=source_task.id,
        status=replay_task_row.status,
        task=replay_task_row,
    )


@router.post("/{task_id}/steps/{step_number}/replay", response_model=TaskReplayResponse)
async def replay_task_from_step(
    task_id: str,
    step_number: int,
    payload: Optional[TaskStepReplayRequest] = None,
    db: Session = Depends(get_db),
    orchestrator: TaskOrchestrator = Depends(get_task_orchestrator),
    current_user: Optional[User] = Depends(get_optional_current_user),
) -> TaskReplayResponse:
    """Replay a task deterministically starting from a selected step without re-planning."""
    stmt = select(Task).options(selectinload(Task.steps)).where(Task.id == task_id)
    source_task = db.scalar(stmt)
    if source_task is None:
        raise NotFoundError("Task", task_id)

    if not source_task.plan_json:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Task '{task_id}' has no stored execution plan to replay.",
        )

    try:
        validated_plan = TaskExecutionPlan.model_validate(source_task.plan_json)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Task '{task_id}' has an invalid stored execution plan: {exc}",
        ) from exc

    total_steps = len(validated_plan.ordered_steps)
    if step_number < 1 or step_number > total_steps:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid step_number {step_number}. Expected between 1 and {total_steps}.",
        )

    if step_number > 1:
        if _is_gmail_task(source_task.prompt):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Mid-plan step replay is not supported for stateful Gmail tasks.",
            )
        if _is_form_task(source_task.prompt, source_task.target_url):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Mid-plan step replay is not supported for stateful Form tasks.",
            )
        if any(_is_excel_step(s) for s in validated_plan.ordered_steps):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Mid-plan step replay is not supported for stateful Excel tasks.",
            )

    has_future_extract = any(
        s.action_type == "extract"
        for s in validated_plan.ordered_steps
        if s.step_number >= step_number
    )
    inherit_extracted = step_number > 1 and not has_future_extract

    req = payload or TaskStepReplayRequest()
    replay_task_row = Task(
        prompt=source_task.prompt,
        mode=source_task.mode,
        status="queued",
        headless=source_task.headless if req.headless is None else req.headless,
        max_steps=source_task.max_steps,
        strict_verification=(
            source_task.strict_verification
            if req.strict_verification is None
            else req.strict_verification
        ),
        target_url=source_task.target_url,
        browser_engine=source_task.browser_engine,
        workflow_id=source_task.workflow_id,
        parent_task_id=source_task.id,
        user_id=current_user.id if current_user is not None else source_task.user_id,
        plan_json=copy.deepcopy(validated_plan.model_dump(mode="json")),
        approved_steps_json=None,
        extracted_data_json=(
            copy.deepcopy(source_task.extracted_data_json)
            if inherit_extracted and source_task.extracted_data_json is not None
            else None
        ),
        structured_results_json=(
            copy.deepcopy(source_task.structured_results_json)
            if inherit_extracted and source_task.structured_results_json is not None
            else None
        ),
    )
    db.add(replay_task_row)
    db.flush()

    source_steps_by_idx = {s.step_index: s for s in source_task.steps}
    for p_step in validated_plan.ordered_steps:
        src_step = source_steps_by_idx.get(p_step.step_number)
        if p_step.step_number < step_number:
            base_note = (
                src_step.note if src_step and src_step.note else p_step.expected_outcome
            )
            db.add(
                TaskExecutionStep(
                    task_id=replay_task_row.id,
                    step_index=p_step.step_number,
                    action=p_step.action_type,
                    target=p_step.target_description,
                    selector=src_step.selector if src_step else None,
                    status="completed",
                    duration_ms=src_step.duration_ms if src_step else None,
                    note=f"{base_note} [Inherited from parent task]",
                )
            )
        else:
            db.add(
                TaskExecutionStep(
                    task_id=replay_task_row.id,
                    step_index=p_step.step_number,
                    action=p_step.action_type,
                    target=p_step.target_description,
                    status="pending",
                )
            )

    db.add(
        ExecutionLog(
            task_id=replay_task_row.id,
            level="INFO",
            source="step_replay",
            message=(
                f"Step-level replay created from task '{source_task.id}' "
                f"starting at step {step_number}."
            ),
            metadata_json={
                "parent_task_id": source_task.id,
                "start_from_step": step_number,
                "reused_stored_plan": True,
                "inherited_extracted_data": inherit_extracted,
            },
        )
    )
    db.commit()
    db.refresh(replay_task_row)

    if req.auto_run:
        replay_task_row = await orchestrator.run_task(
            db,
            replay_task_row,
            start_from_step=step_number,
        )

    return TaskReplayResponse(
        replay_task_id=replay_task_row.id,
        parent_task_id=source_task.id,
        status=replay_task_row.status,
        task=replay_task_row,
    )


@router.post("/{task_id}/approve", response_model=TaskResponse)
async def approve_task(
    task_id: str,
    payload: TaskApprovalRequest | None = None,
    db: Session = Depends(get_db),
    orchestrator: TaskOrchestrator = Depends(get_task_orchestrator),
) -> Task:
    """Approve or reject a sensitive step paused at a human approval gate."""
    stmt = select(Task).options(selectinload(Task.steps)).where(Task.id == task_id)
    task = db.scalar(stmt)
    if task is None:
        raise NotFoundError("Task", task_id)
    req = payload or TaskApprovalRequest()
    return await orchestrator.approve_and_resume(
        db=db,
        task=task,
        approve=req.approve,
        step_number=req.step_number,
    )


@router.post("/{task_id}/answers", response_model=TaskResponse)
async def submit_task_answers(
    task_id: str,
    payload: TaskAnswersRequest,
    db: Session = Depends(get_db),
    orchestrator: TaskOrchestrator = Depends(get_task_orchestrator),
) -> Task:
    """Save user-provided answers for a paused form task and resume filling/verification."""
    stmt = select(Task).options(selectinload(Task.steps)).where(Task.id == task_id)
    task = db.scalar(stmt)
    if task is None:
        raise NotFoundError("Task", task_id)
    return await orchestrator.submit_answers_and_resume(
        db=db,
        task=task,
        answers=payload.answers,
    )


@router.post("/{task_id}/cancel", response_model=TaskResponse)
async def cancel_task(
    task_id: str,
    db: Session = Depends(get_db),
    orchestrator: TaskOrchestrator = Depends(get_task_orchestrator),
) -> Task:
    """Safely cancel a task and clean up any active browser session."""
    stmt = select(Task).options(selectinload(Task.steps)).where(Task.id == task_id)
    task = db.scalar(stmt)
    if task is None:
        raise NotFoundError("Task", task_id)
    return await orchestrator.cancel_task(db, task)


@router.post("/{task_id}/execute", response_model=TaskResponse)
async def execute_task(
    task_id: str,
    payload: TaskExecuteRequest,
    db: Session = Depends(get_db),
    engine: PlaywrightBrowserEngine = Depends(get_browser_engine),
) -> Task:
    """Execute a provided TaskExecutionPlan in a real Playwright browser session."""
    stmt = select(Task).options(selectinload(Task.steps)).where(Task.id == task_id)
    task = db.scalar(stmt)
    if task is None:
        raise NotFoundError("Task", task_id)

    created_temp_session = False
    session_id = payload.session_id
    if not session_id:
        handle = await engine.create_session(
            headless=task.headless if payload.headless is None else payload.headless,
            label=f"Task {task.id}",
        )
        session_id = handle.id
        created_temp_session = True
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
        db.flush()

    task.status = "running"
    task.started_at = task.started_at or datetime.now(timezone.utc)
    task.session_id = session_id
    task.steps.clear()
    db.flush()

    result = await engine.execute_plan(
        session_id=session_id,
        plan=payload.plan,
        approved_steps=payload.approved_steps,
    )

    for step_res in result.step_results:
        note = step_res.error_message or step_res.approval_reason
        if step_res.extracted_data:
            note = f"Extracted {len(step_res.extracted_data)} item(s): {step_res.extracted_data}"
        db.add(
            TaskExecutionStep(
                task_id=task.id,
                step_index=step_res.step_number,
                action=step_res.action_type,
                target=step_res.target_description,
                status=step_res.status,
                duration_ms=step_res.duration_ms,
                note=note,
            )
        )

    if result.awaiting_approval:
        task.status = "awaiting_approval"
        task.pending_approval_step = result.pending_approval_step
        task.error_message = result.approval_reason
    elif result.status == "failed":
        task.status = "failed"
        task.completed_at = datetime.now(timezone.utc)
        task.duration_ms = result.duration_ms
        task.error_message = result.error_message
    else:
        task.status = "completed"
        task.completed_at = datetime.now(timezone.utc)
        task.duration_ms = result.duration_ms
        task.error_message = None

    db.add(
        ExecutionLog(
            task_id=task.id,
            level="ERROR" if result.status == "failed" else "INFO",
            source="browser_engine",
            message=f"Execution finished with status '{task.status}'.",
            metadata_json={"session_id": session_id, "duration_ms": result.duration_ms},
        )
    )

    if created_temp_session and not result.awaiting_approval:
        try:
            await engine.close_session(session_id)
        except Exception:
            pass
        sess_row = db.get(BrowserSession, session_id)
        if sess_row is not None:
            sess_row.status = "terminated"

    db.commit()
    db.refresh(task)
    return task


@router.post("/{task_id}/save-workflow", response_model=WorkflowResponse, status_code=status.HTTP_201_CREATED)
def save_task_as_workflow(
    task_id: str,
    payload: SaveTaskAsWorkflowRequest,
    db: Session = Depends(get_db),
) -> Workflow:
    """Convert a completed task and its validated plan into a reusable workflow."""
    task = db.get(Task, task_id)
    if task is None:
        raise NotFoundError("Task", task_id)

    if task.status != "completed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Only completed tasks can be saved as workflows (current status: '{task.status}').",
        )

    existing = db.scalar(select(Workflow).where(Workflow.source_task_id == task.id))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A workflow ('{existing.name}') has already been saved from task '{task.id}'.",
        )

    steps_json: List[dict] = []
    raw_steps = None
    if isinstance(task.plan_json, dict):
        if isinstance(task.plan_json.get("ordered_steps"), list):
            raw_steps = task.plan_json["ordered_steps"]
        elif isinstance(task.plan_json.get("steps"), list):
            raw_steps = task.plan_json["steps"]

    if raw_steps:
        for idx, raw_step in enumerate(raw_steps, 1):
            if not isinstance(raw_step, dict):
                continue
            step_num = raw_step.get("step_number") or idx
            action = (
                str(raw_step.get("action_type") or raw_step.get("action") or "interact").strip()[:64]
                or "interact"
            )
            target_desc = str(raw_step.get("target_description") or "").strip()
            expected = str(raw_step.get("expected_outcome") or "").strip()
            title = (target_desc or action or f"Step {step_num}")[:255]
            instruction = (expected or target_desc or action)[:2000]
            steps_json.append(
                {
                    "id": f"s{step_num}",
                    "title": title,
                    "actionType": action,
                    "instruction": instruction,
                    "target": target_desc[:1024] if target_desc else None,
                    "value": (
                        str(raw_step["input_value"])[:2000]
                        if raw_step.get("input_value") is not None
                        else None
                    ),
                    "requiresApproval": bool(raw_step.get("requires_approval", False)),
                }
            )

    est_duration = (payload.estimated_duration or "").strip()
    if not est_duration:
        est_duration = (
            f"~{max(1, round(task.duration_ms / 1000))}s"
            if task.duration_ms is not None
            else "~45s"
        )

    if payload.execution_mode == "replay_steps" and not steps_json:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot save workflow in 'replay_steps' mode because the task has no valid executable plan steps.",
        )

    wf = Workflow(
        name=payload.name,
        description=payload.description.strip(),
        category=payload.category,
        schedule=payload.schedule.strip() if payload.schedule is not None else None,
        estimated_duration=est_duration,
        prompt_template=task.prompt,
        steps_json=steps_json,
        execution_mode=payload.execution_mode,
        parameters_json=[],
        source_task_id=task.id,
    )
    db.add(wf)
    db.commit()
    db.refresh(wf)
    return wf


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_task(
    task_id: str,
    db: Session = Depends(get_db),
    orchestrator: TaskOrchestrator = Depends(get_task_orchestrator),
) -> None:
    """Delete a task and its cascaded execution steps and logs."""
    task = db.get(Task, task_id)
    if task is None:
        raise NotFoundError("Task", task_id)

    if task.session_id:
        await orchestrator._cleanup_session(db, task.session_id)
    orchestrator._cleanup_excel_session(task.id)

    db.delete(task)
    db.commit()
