from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.models.task import Task, TaskExecutionStep
from app.schemas.extraction import StructuredExtractionResult
from app.schemas.plan import PlannedStep, TaskExecutionPlan
from app.services.dom_intelligence import (
    _normalize_records,
    is_promotional_or_banner_record,
    normalize_rating_value,
    normalize_review_count_value,
    normalize_url_value,
    sanitize_missing_value,
)
from app.services.excel_engine import ExcelAutomationEngine
from app.services.task_orchestrator import (
    TaskOrchestrator,
    _map_record_value_for_header,
)


def test_field_validators_reject_urls_in_rating_and_review_fields() -> None:
    assert normalize_rating_value("4.4 out of 5 stars") == "4.4"
    assert normalize_rating_value("4.6") == "4.6"
    assert normalize_rating_value("https://www.amazon.in/dp/B0CS5Z1234") is None
    assert normalize_rating_value("http://flipkart.com/p/itm123") is None

    assert normalize_review_count_value("1,245 ratings") == "1,245"
    assert normalize_review_count_value("https://www.amazon.in/dp/B0CS5Z1234") is None

    assert normalize_url_value("https://www.flipkart.com/samsung-s24/p/itm123") == (
        "https://www.flipkart.com/samsung-s24/p/itm123"
    )
    assert normalize_url_value("javascript:void(0)") is None
    assert sanitize_missing_value("#N/A") == "N/A"
    assert sanitize_missing_value("NOT FOUND") == "N/A"


def test_promotional_banners_and_duplicates_are_filtered_across_websites() -> None:
    assert is_promotional_or_banner_record("Sponsored") is True
    assert is_promotional_or_banner_record("Deals of the day") is True
    assert is_promotional_or_banner_record("Up to 70% off") is True
    assert is_promotional_or_banner_record(
        "Samsung S24", "https://www.amazon.in/sspa/click?id=123"
    ) is True
    assert is_promotional_or_banner_record(
        "Nike Revolution 7", "https://www.flipkart.com/nike-revolution-7/p/itm999"
    ) is False

    raw_items = [
        {"title": "Sponsored", "price": "₹999", "url": "https://www.amazon.in/sspa/click?x=1"},
        {"title": "Shop now", "price": None, "url": "https://www.flipkart.com/deals"},
        {
            "title": "Samsung Galaxy S24 5G",
            "price": "₹55,999",
            "rating": "https://www.amazon.in/dp/B0CS5Z1234",  # mistakenly mapped URL
            "review_count": "1,200 ratings",
            "url": "https://www.amazon.in/dp/B0CS5Z1234",
        },
        {
            "title": "Samsung Galaxy S24 5G",  # duplicate
            "price": "₹55,999",
            "rating": "4.5 out of 5 stars",
            "url": "https://www.amazon.in/dp/B0CS5Z1234",
        },
        {
            "title": "Apple iPhone 15",
            "price": "₹64,999",
            "rating": "4.6 out of 5 stars",
            "review_count": "8,432",
            "url": "https://www.flipkart.com/apple-iphone-15/p/itm123",
        },
    ]

    records, _warnings = _normalize_records(
        raw_items, "product", page_url="https://www.amazon.in/s?k=phone"
    )
    assert len(records) == 2
    assert records[0]["title"] == "Samsung Galaxy S24 5G"
    assert records[0]["rating"] == "N/A"  # URL rejected, never stored as rating
    assert records[0]["review_count"] == "1,200"
    assert records[0]["url"] == "https://www.amazon.in/dp/B0CS5Z1234"
    assert records[1]["rating"] == "4.6"


def test_normalize_records_supports_article_and_table_structures() -> None:
    articles, _ = _normalize_records(
        [
            {"title": "Playwright Release Notes", "url": "https://playwright.dev/docs", "description": "Latest updates"}
        ],
        "article",
        page_url="https://playwright.dev",
    )
    assert len(articles) == 1
    assert articles[0]["headline"] == "Playwright Release Notes"

    tables, _ = _normalize_records(
        [{"Plan": "Pro", "Price": "$20"}],
        "table",
        page_url="https://example.com/pricing",
    )
    assert tables == [{"Plan": "Pro", "Price": "$20"}]


def test_excel_header_aligned_mapping_and_na_sanitization(tmp_path: Path) -> None:
    rec = {
        "title": "Nike Revolution 7",
        "price": 3695.0,
        "currency": "₹",
        "rating": "4.3",
        "review_count": None,
        "url": "https://www.flipkart.com/nike-rev-7/p/itm1",
    }
    headers = ["Product Name", "Price", "Rating", "Reviews", "Product URL"]
    row = [_map_record_value_for_header(rec, h) for h in headers]
    assert row == [
        "Nike Revolution 7",
        "₹3695",
        "4.3",
        "N/A",
        "https://www.flipkart.com/nike-rev-7/p/itm1",
    ]

    engine = ExcelAutomationEngine(use_com=False, allowed_roots=[str(tmp_path)])
    sid = engine.create_workbook("Products")
    engine.write_cells(sid, "Products!A1:E1", [headers])
    engine.write_cells(sid, "Products!A2:E2", [[row[0], row[1], row[2], "#N/A", row[4]]])
    out_file = tmp_path / "products.xlsx"
    engine.save_workbook(sid, out_file)
    engine.close_session(sid)

    wb = openpyxl.load_workbook(out_file)
    ws = wb["Products"]
    assert [ws.cell(1, c).value for c in range(1, 6)] == headers
    assert ws.cell(2, 3).value == "4.3"
    assert ws.cell(2, 4).value == "N/A"
    assert ws.cell(2, 5).value == "https://www.flipkart.com/nike-rev-7/p/itm1"


def test_task_lifecycle_finalizes_running_task_and_pending_verifications_on_exception() -> None:
    db_engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=db_engine)
    SessionLocal = sessionmaker(bind=db_engine, autocommit=False, autoflush=False)
    db = SessionLocal()

    plan = TaskExecutionPlan(
        task_objective="Extract products and verify",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="navigate",
                target_description="https://example.com",
                expected_outcome="Page loads",
                verification_criteria="URL loaded",
            )
        ],
        verification_criteria=["All assertions executed"],
    )
    task = Task(
        id="task-life-1",
        prompt="Extract 5 products from example.com",
        mode="autonomous",
        status="queued",
        plan_json=plan.model_dump(mode="json"),
        verifications_json=[
            {
                "id": "ver-1",
                "label": "All assertions executed",
                "type": "assertion",
                "status": "pending",
                "detail": "Awaiting execution",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ],
    )
    db.add(task)
    db.add(
        TaskExecutionStep(
            task_id="task-life-1",
            step_index=1,
            action="navigate",
            target="https://example.com",
            status="pending",
        )
    )
    db.commit()

    orchestrator = TaskOrchestrator(
        ai_router=SimpleNamespace(),  # type: ignore[arg-type]
        browser_engine=SimpleNamespace(),  # type: ignore[arg-type]
    )

    async def _boom(*_args, **_kwargs):
        task.status = "running"
        db.commit()
        raise RuntimeError("Simulated mid-flight crash")

    orchestrator._run_task_core = _boom  # type: ignore[method-assign]

    res = asyncio.run(orchestrator.run_task(db, task))
    assert res.status == "failed"

    db.refresh(task)
    assert task.status == "failed"
    assert task.completed_at is not None
    assert "Simulated mid-flight crash" in (task.error_message or "")
    assert all(v["status"] == "failed" for v in (task.verifications_json or []))
    assert all(s.status == "failed" for s in task.steps)


def test_verify_execution_and_extraction_executes_assertions_with_evidence() -> None:
    orchestrator = TaskOrchestrator(
        ai_router=SimpleNamespace(),  # type: ignore[arg-type]
        browser_engine=SimpleNamespace(),  # type: ignore[arg-type]
    )
    plan = TaskExecutionPlan(
        task_objective="Extract 2 products",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="extract",
                target_description=".product-card",
                expected_outcome="2 products",
                verification_criteria="2 products extracted",
            )
        ],
        verification_criteria=["2 products extracted with prices"],
    )
    structured = StructuredExtractionResult(
        type="product",
        records=[
            {"title": "Item A", "price": 100.0, "url": "https://example.com/a"},
            {"title": "Item B", "price": 200.0, "url": "https://example.com/b"},
        ],
        total_extracted=2,
        requested_count=2,
        warnings=[],
    )
    ok, checks, reason = orchestrator._verify_execution_and_extraction(
        prompt="Extract 2 products with prices",
        plan=plan,
        structured=structured,
        has_extract_step=True,
    )
    assert ok is True
    assert reason is None
    assert len(checks) >= 3
    assert all(c["status"] == "passed" for c in checks)
