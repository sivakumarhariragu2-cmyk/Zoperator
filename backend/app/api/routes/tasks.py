from datetime import datetime, timezone
import logging
from typing import List

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import NotFoundError
from app.db.session import get_db
from app.models.browser_session import BrowserSession
from app.models.execution_log import ExecutionLog
from app.models.task import Task, TaskExecutionStep
from app.schemas.task import (
    TaskAnswersRequest,
    TaskApprovalRequest,
    TaskCreate,
    TaskExecuteRequest,
    TaskResponse,
)
from app.services.ai_router import build_default_ai_router
from app.services.browser_engine import (
    PlaywrightBrowserEngine,
    get_browser_engine,
)
from app.services.excel_engine import get_excel_engine
from app.services.task_orchestrator import TaskOrchestrator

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
) -> Task:
    """Persist a newly submitted task; optionally run end-to-end if auto_run=True."""
    task = Task(
        prompt=payload.prompt.strip(),
        mode=payload.mode,
        status="queued",
        headless=payload.headless,
        max_steps=payload.max_steps,
        strict_verification=payload.strict_verification,
        target_url=payload.target_url,
    )
    db.add(task)
    db.flush()

    log_entry = ExecutionLog(
        task_id=task.id,
        level="INFO",
        source="api",
        message="Task accepted and persisted in queued state.",
        metadata_json={"mode": task.mode, "headless": task.headless},
    )
    db.add(log_entry)
    db.commit()
    db.refresh(task)
    logger.info("Created task %s in queued state", task.id)

    if payload.auto_run:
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
) -> Task:
    """Run the full autonomous pipeline: plan (if needed) -> execute -> verify."""
    stmt = select(Task).options(selectinload(Task.steps)).where(Task.id == task_id)
    task = db.scalar(stmt)
    if task is None:
        raise NotFoundError("Task", task_id)
    return await orchestrator.run_task(db, task)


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
