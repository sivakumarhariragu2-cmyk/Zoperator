from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes.tasks import get_task_orchestrator
from app.core.exceptions import NotFoundError
from app.db.session import get_db
from app.models.task import Task
from app.schemas.cross_website import (
    CrossWebsiteCompareRequest,
    CrossWebsiteCompareResponse,
    CrossWebsiteComparisonReport,
)
from app.services.cross_website import validate_cross_website_urls
from app.services.task_orchestrator import TaskOrchestrator

router = APIRouter(prefix="/cross-website", tags=["cross-website"])


@router.post("/compare", response_model=CrossWebsiteCompareResponse)
async def compare_cross_website(
    payload: CrossWebsiteCompareRequest,
    db: Session = Depends(get_db),
    orchestrator: TaskOrchestrator = Depends(get_task_orchestrator),
) -> CrossWebsiteCompareResponse:
    """Create a Cross-Website Intelligence task, execute across URLs, and return comparison report."""
    try:
        validated_urls = validate_cross_website_urls(payload.urls)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    task = Task(
        prompt=f"[Cross-Website] {payload.objective} | URLs: {', '.join(validated_urls)}",
        mode=payload.mode,
        status="queued",
        headless=payload.headless,
        strict_verification=payload.strict_verification,
        target_url=validated_urls[0],
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    report = await orchestrator.run_cross_website_task(
        db=db,
        task=task,
        objective=payload.objective,
        urls=validated_urls,
        requested_fields=payload.fields,
    )

    return CrossWebsiteCompareResponse(
        task_id=task.id,
        status=task.status,
        report=report,
        verifications=task.verifications_json or [],
    )


@router.get("/tasks", response_model=List[CrossWebsiteCompareResponse])
def list_cross_website_tasks(
    db: Session = Depends(get_db),
) -> List[CrossWebsiteCompareResponse]:
    """List persisted Cross-Website Intelligence comparison reports newest-first."""
    stmt = (
        select(Task)
        .where(Task.prompt.like("[Cross-Website]%"))
        .order_by(Task.created_at.desc())
        .limit(50)
    )
    rows = list(db.scalars(stmt).all())
    results: List[CrossWebsiteCompareResponse] = []
    for row in rows:
        sr = row.structured_results_json or {}
        raw_rep = sr.get("cross_website_report") if isinstance(sr, dict) else None
        if isinstance(raw_rep, dict):
            results.append(
                CrossWebsiteCompareResponse(
                    task_id=row.id,
                    status=row.status,
                    report=CrossWebsiteComparisonReport.model_validate(raw_rep),
                    verifications=row.verifications_json or [],
                )
            )
    return results


@router.get("/tasks/{task_id}", response_model=CrossWebsiteCompareResponse)
def get_cross_website_task(
    task_id: str,
    db: Session = Depends(get_db),
) -> CrossWebsiteCompareResponse:
    """Retrieve a single Cross-Website Intelligence comparison report."""
    row = db.get(Task, task_id)
    if row is None:
        raise NotFoundError("Task", task_id)
    sr = row.structured_results_json or {}
    raw_rep = sr.get("cross_website_report") if isinstance(sr, dict) else None
    if not isinstance(raw_rep, dict):
        raise NotFoundError("CrossWebsiteReport", task_id)
    return CrossWebsiteCompareResponse(
        task_id=row.id,
        status=row.status,
        report=CrossWebsiteComparisonReport.model_validate(raw_rep),
        verifications=row.verifications_json or [],
    )
