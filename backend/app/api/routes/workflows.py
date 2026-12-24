from typing import List

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models.workflow import Workflow
from app.schemas.workflow import WorkflowResponse

router = APIRouter(prefix="/workflows", tags=["workflows"])


@router.get("", response_model=List[WorkflowResponse])
def list_workflows(db: Session = Depends(get_db)) -> List[Workflow]:
    """List persisted automation workflow templates."""
    stmt = select(Workflow).order_by(Workflow.created_at.desc())
    return list(db.scalars(stmt).all())
