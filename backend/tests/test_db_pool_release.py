from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

from app.db.base import Base
from app.db.session import release_db_session
from app.models.task import Task
from app.schemas.plan import PlannedStep, TaskExecutionPlan
from app.services.browser_engine import StepExecutionResult
from app.services.browser_use_engine import BrowserUseExecutionResult
from app.services.task_orchestrator import TaskOrchestrator


def _make_single_conn_pool(tmp_path) -> tuple[Any, sessionmaker]:
    db_path = tmp_path / "pool_test.db"
    eng = create_engine(
        f"sqlite:///{db_path}",
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=0,
        pool_timeout=0.5,
    )
    Base.metadata.create_all(bind=eng)
    return eng, sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)


def test_release_db_session_returns_connection_immediately(tmp_path) -> None:
    eng, LocalSession = _make_single_conn_pool(tmp_path)
    try:
        db1: Session = LocalSession()
        # Trigger a read transaction (checks out the only connection in pool_size=1)
        assert db1.scalars(select(Task)).all() == []
        assert eng.pool.checkedout() == 1

        # Releasing immediately returns the connection to QueuePool
        release_db_session(db1)
        assert eng.pool.checkedout() == 0

        # A second session can now acquire the single connection without QueuePool timeout
        db2: Session = LocalSession()
        assert db2.scalars(select(Task)).all() == []
        assert eng.pool.checkedout() == 1
        release_db_session(db2)
        assert eng.pool.checkedout() == 0
    finally:
        eng.dispose()


@pytest.mark.anyio
async def test_orchestrator_releases_pool_connection_during_browser_use_and_playwright(tmp_path) -> None:
    eng, LocalSession = _make_single_conn_pool(tmp_path)
    try:
        db: Session = LocalSession()
        task_bu = Task(
            prompt="Open amazon.in and extract shoes",
            mode="autonomous",
            browser_engine="browser_use",
            status="queued",
        )
        db.add(task_bu)
        db.commit()
        db.refresh(task_bu)

        observed_checkedout_during_bu: list[int] = []

        async def _fake_bu_run(**_kwargs: Any) -> BrowserUseExecutionResult:
            # Connection must NOT be held while Browser Use runs
            observed_checkedout_during_bu.append(eng.pool.checkedout())
            # Concurrent request (e.g. frontend polling) can use the single-connection pool!
            poll_db = LocalSession()
            try:
                assert poll_db.get(Task, task_bu.id) is not None
            finally:
                poll_db.close()
            return BrowserUseExecutionResult(
                status="completed",
                duration_ms=50,
                steps_taken=2,
                llm_calls=2,
                provider="gemini",
                model="gemini-3.5-flash-lite",
                current_url="https://www.amazon.in/s?k=shoes",
                extracted_data=[{"title": "Shoe", "url": "https://www.amazon.in/dp/B0B7JPSBVB"}],
                url_verification={"all_urls_verified": True, "total_dom_hrefs_checked": 10},
            )

        fake_bu = MagicMock()
        fake_bu.run_task = AsyncMock(side_effect=_fake_bu_run)
        orch = TaskOrchestrator(
            ai_router=MagicMock(),
            browser_engine=MagicMock(),
            browser_use_engine=fake_bu,
        )
        res_task = await orch.run_task(db, task_bu)
        assert res_task.status == "completed"
        assert observed_checkedout_during_bu == [0]
        release_db_session(db)
        assert eng.pool.checkedout() == 0

        # Also verify Playwright + AI planning release the pool connection during await
        db_pw: Session = LocalSession()
        task_pw = Task(
            prompt="Open example.com",
            mode="autonomous",
            browser_engine="playwright",
            status="queued",
        )
        db_pw.add(task_pw)
        db_pw.commit()
        db_pw.refresh(task_pw)

        observed_checkedout_during_plan: list[int] = []
        observed_checkedout_during_step: list[int] = []

        async def _fake_plan(*_args: Any, **_kwargs: Any) -> TaskExecutionPlan:
            observed_checkedout_during_plan.append(eng.pool.checkedout())
            return TaskExecutionPlan(
                task_objective="Open example.com",
                ordered_steps=[
                    PlannedStep(
                        step_number=1,
                        action_type="navigate",
                        target_description="https://example.com",
                        expected_outcome="Loaded",
                        verification_criteria="Title visible",
                    )
                ],
                verification_criteria=["Loaded"],
                provider="gemini",
            )

        fake_ai = MagicMock()
        fake_ai.plan_task = AsyncMock(side_effect=_fake_plan)

        fake_sess = MagicMock(
            id="sess-pool-1",
            label="Pool Test",
            engine="chromium",
            status="running",
            current_url="https://example.com",
            page_title="Example",
            viewport="1366x768",
            last_heartbeat=datetime.now(timezone.utc),
        )
        fake_pw = MagicMock()
        fake_pw.create_session = AsyncMock(return_value=fake_sess)
        fake_pw.close_session = AsyncMock(return_value=None)

        async def _fake_exec_step(**_kwargs: Any) -> StepExecutionResult:
            observed_checkedout_during_step.append(eng.pool.checkedout())
            return StepExecutionResult(
                step_number=1,
                action_type="navigate",
                target_description="https://example.com",
                status="completed",
                duration_ms=15,
                current_url="https://example.com",
            )

        fake_pw.execute_step = AsyncMock(side_effect=_fake_exec_step)

        orch_pw = TaskOrchestrator(ai_router=fake_ai, browser_engine=fake_pw)
        res_pw = await orch_pw.run_task(db_pw, task_pw)
        assert res_pw.status == "completed"
        assert observed_checkedout_during_plan == [0]
        assert observed_checkedout_during_step == [0]
        release_db_session(db_pw)
        assert eng.pool.checkedout() == 0
    finally:
        eng.dispose()
