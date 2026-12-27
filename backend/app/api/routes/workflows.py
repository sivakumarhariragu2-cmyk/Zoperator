from datetime import datetime, timezone
import re
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.api.routes.tasks import get_task_orchestrator
from app.db.session import get_db
from app.models.execution_log import ExecutionLog
from app.models.task import Task, TaskExecutionStep
from app.models.workflow import Workflow
from app.schemas.plan import PlannedStep, TaskExecutionPlan
from app.schemas.workflow import (
    WorkflowCreate,
    WorkflowResponse,
    WorkflowRunHistoryItem,
    WorkflowRunHistoryResponse,
    WorkflowRunRequest,
    WorkflowRunResponse,
    WorkflowRunStats,
    WorkflowUpdate,
)
from app.services.task_orchestrator import TaskOrchestrator

router = APIRouter(prefix="/workflows", tags=["workflows"])
_PLACEHOLDER_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}")
_MARKDOWN_LINK_PATTERN = re.compile(
    r"""^\[[^\]]*\]\(\s*((?:https?|file)://[^)\s]+)(?:\s+["'][^"']*["'])?\s*\)$""",
    re.IGNORECASE,
)
_ANGLE_URL_PATTERN = re.compile(r"^<\s*((?:https?|file)://[^>\s]+)\s*>$", re.IGNORECASE)


def _normalize_param_value(raw_val: Any) -> str:
    """Safely unwrap Markdown-formatted URLs ([text](https://...) or <https://...>)."""
    text = str(raw_val).strip()
    md_match = _MARKDOWN_LINK_PATTERN.match(text)
    if md_match:
        return md_match.group(1).strip()
    angle_match = _ANGLE_URL_PATTERN.match(text)
    if angle_match:
        return angle_match.group(1).strip()
    return text


def _render_workflow_prompt(
    workflow: Workflow, overrides: Dict[str, Any]
) -> Tuple[str, Dict[str, str]]:
    """Safely render {{param}} placeholders into workflow.prompt_template."""
    resolved: Dict[str, str] = {}

    for param in workflow.parameters_json or []:
        if not isinstance(param, dict):
            continue
        name = str(param.get("name") or "").strip()
        if not name:
            continue
        label = str(param.get("label") or name).strip()
        required = bool(param.get("required", False))
        default_val = param.get("defaultValue")
        if default_val is None:
            default_val = param.get("default_value")

        raw_override = overrides.get(name) if name in overrides else None
        candidate = raw_override if raw_override is not None else default_val
        text_val = _normalize_param_value(candidate) if candidate is not None else ""

        if not text_val:
            if required:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Missing required workflow parameter: '{name}' ({label}).",
                )
        else:
            resolved[name] = text_val

    for key, val in overrides.items():
        clean_key = str(key).strip()
        if clean_key and val is not None:
            normalized_val = _normalize_param_value(val)
            if normalized_val:
                resolved[clean_key] = normalized_val

    placeholders = _PLACEHOLDER_PATTERN.findall(workflow.prompt_template or "")
    for placeholder in placeholders:
        if placeholder not in resolved or not resolved[placeholder]:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Missing required workflow parameter: '{placeholder}'.",
            )

    rendered = _PLACEHOLDER_PATTERN.sub(
        lambda match: resolved[match.group(1)],
        workflow.prompt_template,
    ).strip()
    if not rendered:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Rendered workflow prompt must not be empty.",
        )
    return rendered, resolved


def _substitute_params(text: str, resolved: Dict[str, str]) -> str:
    if not text or not resolved:
        return text
    return _PLACEHOLDER_PATTERN.sub(
        lambda match: resolved.get(match.group(1), match.group(0)),
        text,
    )


def _compile_workflow_replay_plan(
    workflow: Workflow,
    resolved_params: Dict[str, str],
    explicit_overrides: Optional[Dict[str, Any]] = None,
) -> TaskExecutionPlan:
    """Compile persisted Workflow.steps_json into a validated TaskExecutionPlan."""
    raw_steps = workflow.steps_json or []
    if not isinstance(raw_steps, list) or len(raw_steps) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Workflow '{workflow.id}' uses 'replay_steps' mode but has no saved steps."
            ),
        )

    planned_steps: List[PlannedStep] = []
    criteria: List[str] = []
    url_overrides: List[Tuple[str, str]] = []

    for item in raw_steps:
        if not isinstance(item, dict):
            continue
        act = str(item.get("actionType") or item.get("action_type") or "").strip()
        tgt = str(
            item.get("target")
            or item.get("selector")
            or item.get("title")
            or item.get("instruction")
            or ""
        ).strip()
        if (
            act == "navigate"
            and "{{" not in tgt
            and tgt.lower().startswith(("http://", "https://"))
            and "url" in resolved_params
            and (
                (explicit_overrides and "url" in explicit_overrides)
                or "url" in _PLACEHOLDER_PATTERN.findall(workflow.prompt_template or "")
            )
            and resolved_params["url"] != tgt
        ):
            url_overrides.append((tgt, resolved_params["url"]))

    def _apply_url_overrides(text: str) -> str:
        out = text
        for old_url, new_url in url_overrides:
            old_stripped = old_url.rstrip("/")
            out = out.replace(old_url, new_url)
            if old_stripped and old_stripped != old_url:
                out = out.replace(old_stripped, new_url.rstrip("/"))
        return out

    for idx, item in enumerate(raw_steps, 1):
        if not isinstance(item, dict):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Workflow step {idx} is malformed.",
            )
        action_raw = str(item.get("actionType") or item.get("action_type") or "").strip()
        target_raw = str(
            item.get("target")
            or item.get("selector")
            or item.get("title")
            or item.get("instruction")
            or ""
        ).strip()
        instruction_raw = str(
            item.get("instruction") or item.get("title") or f"Execute {action_raw}"
        ).strip()
        value_raw = item.get("value")

        target_rendered = _substitute_params(target_raw, resolved_params).strip()
        if (
            action_raw == "navigate"
            and "{{" not in target_raw
            and "url" in resolved_params
            and (
                (explicit_overrides and "url" in explicit_overrides)
                or "url" in _PLACEHOLDER_PATTERN.findall(workflow.prompt_template or "")
            )
        ):
            target_rendered = resolved_params["url"]
        instruction_rendered = _apply_url_overrides(
            _substitute_params(instruction_raw, resolved_params).strip()
        )
        value_rendered = (
            _apply_url_overrides(_substitute_params(str(value_raw), resolved_params))
            if value_raw is not None
            else None
        )

        try:
            planned_steps.append(
                PlannedStep(
                    step_number=idx,
                    action_type=action_raw,  # validated against PlannedActionType
                    target_description=target_rendered,
                    expected_outcome=instruction_rendered,
                    verification_criteria=instruction_rendered,
                    input_value=value_rendered,
                )
            )
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid workflow step {idx} for replay_steps: {exc}",
            ) from exc
        criteria.append(instruction_rendered)

    objective = (workflow.description or workflow.name or "Workflow step replay").strip()
    try:
        return TaskExecutionPlan(
            task_objective=objective,
            ordered_steps=planned_steps,
            verification_criteria=criteria,
            provider="workflow_replay",
            model=None,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid workflow execution plan for replay_steps: {exc}",
        ) from exc


def _get_workflow_or_404(db: Session, workflow_id: str) -> Workflow:
    wf = db.get(Workflow, workflow_id)
    if wf is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow '{workflow_id}' not found.",
        )
    return wf


@router.get("", response_model=List[WorkflowResponse])
def list_workflows(
    category: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
) -> List[Workflow]:
    """List persisted automation workflow templates."""
    stmt = select(Workflow)
    if category and category.strip() and category.strip().lower() != "all":
        stmt = stmt.where(Workflow.category == category.strip())
    stmt = stmt.order_by(Workflow.created_at.desc())
    return list(db.scalars(stmt).all())


@router.post("", response_model=WorkflowResponse, status_code=status.HTTP_201_CREATED)
def create_workflow(
    payload: WorkflowCreate,
    db: Session = Depends(get_db),
) -> Workflow:
    """Create and persist a reusable automation workflow."""
    wf = Workflow(
        name=payload.name,
        description=payload.description.strip(),
        category=payload.category,
        schedule=payload.schedule.strip() if payload.schedule is not None else None,
        estimated_duration=payload.estimated_duration,
        prompt_template=payload.prompt_template,
        steps_json=[step.model_dump(by_alias=True) for step in payload.steps],
        execution_mode=payload.execution_mode,
        parameters_json=[param.model_dump(by_alias=True) for param in payload.parameters],
        source_task_id=payload.source_task_id,
    )
    if wf.execution_mode == "replay_steps":
        _compile_workflow_replay_plan(wf, {})
    db.add(wf)
    db.commit()
    db.refresh(wf)
    return wf


@router.get("/{workflow_id}", response_model=WorkflowResponse)
def get_workflow(
    workflow_id: str,
    db: Session = Depends(get_db),
) -> Workflow:
    """Retrieve a single workflow by ID."""
    return _get_workflow_or_404(db, workflow_id)


@router.put("/{workflow_id}", response_model=WorkflowResponse)
def update_workflow(
    workflow_id: str,
    payload: WorkflowUpdate,
    db: Session = Depends(get_db),
) -> Workflow:
    """Update an existing workflow's metadata, prompt template, or steps."""
    wf = _get_workflow_or_404(db, workflow_id)

    if payload.name is not None:
        wf.name = payload.name
    if payload.description is not None:
        wf.description = payload.description.strip()
    if payload.category is not None:
        wf.category = payload.category
    if "schedule" in payload.model_fields_set:
        wf.schedule = payload.schedule.strip() if payload.schedule is not None else None
    if payload.estimated_duration is not None:
        wf.estimated_duration = payload.estimated_duration
    if payload.prompt_template is not None:
        wf.prompt_template = payload.prompt_template
    if payload.steps is not None:
        wf.steps_json = [step.model_dump(by_alias=True) for step in payload.steps]
    if payload.execution_mode is not None:
        wf.execution_mode = payload.execution_mode
    if payload.parameters is not None:
        wf.parameters_json = [param.model_dump(by_alias=True) for param in payload.parameters]
    if "source_task_id" in payload.model_fields_set:
        wf.source_task_id = payload.source_task_id

    if wf.execution_mode == "replay_steps":
        _compile_workflow_replay_plan(wf, {})

    db.commit()
    db.refresh(wf)
    return wf


@router.delete("/{workflow_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_workflow(
    workflow_id: str,
    db: Session = Depends(get_db),
) -> Response:
    """Delete a persisted workflow by ID."""
    wf = _get_workflow_or_404(db, workflow_id)
    db.delete(wf)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{workflow_id}/run", response_model=WorkflowRunResponse)
async def run_workflow(
    workflow_id: str,
    payload: Optional[WorkflowRunRequest] = None,
    db: Session = Depends(get_db),
    orchestrator: TaskOrchestrator = Depends(get_task_orchestrator),
) -> WorkflowRunResponse:
    """Render workflow parameters, create a linked Task, and run it via TaskOrchestrator."""
    wf = _get_workflow_or_404(db, workflow_id)
    req = payload or WorkflowRunRequest()
    normalized_overrides: Dict[str, Any] = {
        str(k).strip(): (_normalize_param_value(v) if v is not None else v)
        for k, v in req.parameters.items()
        if str(k).strip()
    }
    normalized_target_url = (
        _normalize_param_value(req.target_url) if req.target_url is not None else None
    )
    rendered_prompt, resolved_params = _render_workflow_prompt(wf, normalized_overrides)

    execution_mode = wf.execution_mode or "ai_plan"
    if execution_mode not in ("ai_plan", "replay_steps"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported workflow execution_mode: '{execution_mode}'.",
        )

    compiled_plan: Optional[TaskExecutionPlan] = None
    if execution_mode == "replay_steps":
        compiled_plan = _compile_workflow_replay_plan(
            wf, resolved_params, explicit_overrides=normalized_overrides
        )

    task = Task(
        prompt=rendered_prompt,
        mode=req.mode,
        status="queued",
        headless=req.headless,
        max_steps=req.max_steps,
        strict_verification=req.strict_verification,
        target_url=normalized_target_url,
        workflow_id=wf.id,
        plan_json=compiled_plan.model_dump(mode="json") if compiled_plan is not None else None,
        approved_steps_json=None,
    )
    db.add(task)
    db.flush()

    if compiled_plan is not None:
        for p_step in compiled_plan.ordered_steps:
            db.add(
                TaskExecutionStep(
                    task_id=task.id,
                    step_index=p_step.step_number,
                    action=p_step.action_type,
                    target=p_step.target_description,
                    status="pending",
                )
            )

    db.add(
        ExecutionLog(
            task_id=task.id,
            level="INFO",
            source="workflow",
            message=(
                f"Task created from workflow '{wf.name}' ({wf.id}) using '{execution_mode}' mode."
            ),
            metadata_json={
                "workflow_id": wf.id,
                "execution_mode": execution_mode,
                "reused_saved_steps": execution_mode == "replay_steps",
                "parameters": resolved_params,
            },
        )
    )

    wf.run_count = (wf.run_count or 0) + 1
    wf.last_run_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(task)
    db.refresh(wf)

    if req.auto_run:
        task = await orchestrator.run_task(db, task)

    return WorkflowRunResponse(
        workflow_id=wf.id,
        task_id=task.id,
        status=task.status,
        rendered_prompt=rendered_prompt,
        run_count=wf.run_count,
        last_run_at=wf.last_run_at,
        task=task,
    )


@router.get("/{workflow_id}/runs", response_model=WorkflowRunHistoryResponse)
def list_workflow_runs(
    workflow_id: str,
    limit: int = Query(default=10, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> WorkflowRunHistoryResponse:
    """Return paginated execution history and real statistics for a workflow."""
    wf = _get_workflow_or_404(db, workflow_id)

    agg_row = db.execute(
        select(
            func.count(Task.id),
            func.coalesce(func.sum(case((Task.status == "completed", 1), else_=0)), 0),
            func.coalesce(func.sum(case((Task.status == "failed", 1), else_=0)), 0),
            func.max(func.coalesce(Task.completed_at, Task.started_at, Task.created_at)),
        ).where(Task.workflow_id == wf.id)
    ).one()

    total_runs = int(agg_row[0] or 0)
    successful_runs = int(agg_row[1] or 0)
    failed_runs = int(agg_row[2] or 0)
    latest_task_time = agg_row[3]
    success_rate = (
        round((successful_runs / total_runs) * 100.0, 1) if total_runs > 0 else None
    )
    last_run_at = latest_task_time or wf.last_run_at

    run_rows = list(
        db.scalars(
            select(Task)
            .where(Task.workflow_id == wf.id)
            .order_by(Task.created_at.desc())
            .offset(offset)
            .limit(limit)
        ).all()
    )

    return WorkflowRunHistoryResponse(
        workflow_id=wf.id,
        workflow_name=wf.name,
        limit=limit,
        offset=offset,
        total=total_runs,
        has_more=(offset + len(run_rows)) < total_runs,
        stats=WorkflowRunStats(
            total_runs=total_runs,
            successful_runs=successful_runs,
            failed_runs=failed_runs,
            success_rate=success_rate,
            last_run_at=last_run_at,
        ),
        runs=[WorkflowRunHistoryItem.model_validate(row) for row in run_rows],
    )
