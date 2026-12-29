from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
import openpyxl
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.generated_file import GeneratedFile
from app.models.task import Task
from app.schemas.extraction import StructuredExtractionResult
from app.schemas.plan import PlannedStep, TaskExecutionPlan
from app.services.dom_intelligence import _normalize_records, record_matches_search_query
from app.services.generated_files import persist_generated_excel, persist_generated_file
from app.services.task_orchestrator import TaskOrchestrator


def test_amazon_model_identity_rejects_iphone_14_15_and_amazon_renewed() -> None:
    instruction = "Open amazon.in and extract 5 iPhone 16 Pro Max products with price, rating, and URL"

    assert record_matches_search_query(
        "Apple iPhone 16 Pro Max (256 GB) - Desert Titanium",
        instruction,
    ) is True
    assert record_matches_search_query("Apple iPhone 15 (128 GB) - Black", instruction) is False
    assert record_matches_search_query("Apple iPhone 14 (128 GB) - Blue", instruction) is False

    raw = [
        {"title": "Amazon Renewed", "price": "₹79,999", "rating": "4.2 out of 5 stars", "url": "https://www.amazon.in/dp/B0001"},
        {"title": "Apple iPhone 14 (128 GB)", "price": "₹54,999", "rating": "4.5 out of 5 stars", "url": "https://www.amazon.in/dp/B0002"},
        {"title": "Apple iPhone 15 (128 GB)", "price": "₹64,999", "rating": "4.5 out of 5 stars", "url": "https://www.amazon.in/dp/B0003"},
        {"title": "Apple iPhone 16 Pro Max (256 GB) - Desert Titanium", "price": "₹1,44,900", "rating": "4.6 out of 5 stars", "url": "https://www.amazon.in/dp/B0DGJ1"},
        {"title": "Apple iPhone 16 Pro Max (512 GB) - Black Titanium", "price": "₹1,64,900", "rating": "4.7 out of 5 stars", "url": "https://www.amazon.in/dp/B0DGJ2"},
    ]
    records, _ = _normalize_records(
        raw,
        "product",
        page_url="https://www.amazon.in/s?k=iPhone+16+Pro+Max",
        instruction=instruction,
    )
    assert len(records) == 2
    assert all("16" in r["title"] and "Pro Max" in r["title"] for r in records)
    assert records[0]["rating"] == "4.6"
    assert records[0]["price"] == "144900"


def test_verification_fails_on_url_in_rating_or_mismatched_models_and_passes_on_5_valid() -> None:
    orchestrator = TaskOrchestrator(
        ai_router=SimpleNamespace(),  # type: ignore[arg-type]
        browser_engine=SimpleNamespace(),  # type: ignore[arg-type]
    )
    prompt = "Extract 5 iPhone 16 Pro Max products with price, rating, and URL"
    plan = TaskExecutionPlan(
        task_objective=prompt,
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="extract",
                target_description="div[data-component-type='s-search-result']",
                expected_outcome="5 iPhone 16 Pro Max products",
                verification_criteria="5 matching products extracted",
            )
        ],
        verification_criteria=["5 matching iPhone 16 Pro Max products verified"],
    )

    bad_structured = StructuredExtractionResult(
        type="product",
        records=[
            {"title": "Apple iPhone 16 Pro Max (256 GB)", "price": 144900.0, "rating": "https://www.amazon.in/dp/B0DGJ1", "url": "https://www.amazon.in/dp/B0DGJ1"},
            {"title": "Apple iPhone 16 Pro Max (512 GB)", "price": 164900.0, "rating": "4.6", "url": "https://www.amazon.in/dp/B0DGJ2"},
            {"title": "Apple iPhone 16 Pro Max (1 TB)", "price": 184900.0, "rating": "4.7", "url": "https://www.amazon.in/dp/B0DGJ3"},
            {"title": "Apple iPhone 16 Pro Max (256 GB) Natural", "price": 144900.0, "rating": "4.5", "url": "https://www.amazon.in/dp/B0DGJ4"},
            {"title": "Apple iPhone 16 Pro Max (256 GB) White", "price": 144900.0, "rating": "4.6", "url": "https://www.amazon.in/dp/B0DGJ5"},
        ],
        total_extracted=5,
        requested_count=5,
        warnings=[],
    )
    ok_bad, _checks_bad, reason_bad = orchestrator._verify_execution_and_extraction(
        prompt=prompt, plan=plan, structured=bad_structured, has_extract_step=True
    )
    assert ok_bad is False
    assert "URL in price/rating/review" in (reason_bad or "")

    good_structured = StructuredExtractionResult(
        type="product",
        records=[
            {"title": f"Apple iPhone 16 Pro Max ({256 if i < 3 else 512} GB) Variant {i}", "price": 144900.0 + i, "rating": "4.6", "url": f"https://www.amazon.in/dp/B0DGJ{i}"}
            for i in range(1, 6)
        ],
        total_extracted=5,
        requested_count=5,
        warnings=[],
    )
    ok_good, checks_good, reason_good = orchestrator._verify_execution_and_extraction(
        prompt=prompt, plan=plan, structured=good_structured, has_extract_step=True
    )
    assert ok_good is True
    assert reason_good is None
    assert all(c["status"] == "passed" for c in checks_good)


def test_generated_files_persist_deduplicate_list_and_download_in_local_mode(
    tmp_path: Path,
) -> None:
    db_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=db_engine)
    SessionLocal = sessionmaker(bind=db_engine, autocommit=False, autoflush=False)
    db = SessionLocal()

    task = Task(
        id="task-gf-local-1",
        prompt="Save iPhone 16 Pro Max results to Excel",
        mode="autonomous",
        status="completed",
        user_id=None,
    )
    db.add(task)
    db.commit()

    xlsx_path = tmp_path / "iphone_16_pro_max.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Products"
    ws.append(["Product Name", "Price", "Rating", "Product URL"])
    ws.append(["Apple iPhone 16 Pro Max (256 GB)", "₹144900", "4.6", "https://www.amazon.in/dp/B0DGJ1"])
    wb.save(xlsx_path)

    pdf_path = tmp_path / "summary.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%test\n")

    local_settings = Settings(supabase_url="", supabase_service_role_key="")

    rec1 = persist_generated_excel(db, task, xlsx_path, settings=local_settings)
    rec2 = persist_generated_excel(db, task, xlsx_path, settings=local_settings)
    rec_pdf = persist_generated_file(db, task, pdf_path, settings=local_settings)

    assert rec1 is not None
    assert rec2 is not None
    assert rec1.id == rec2.id  # duplicate prevented
    assert rec1.storage_status == "stored_local"
    assert rec_pdf is not None
    assert rec_pdf.file_type == "pdf"
    assert db.query(GeneratedFile).count() == 2

    def _override_db():
        try:
            yield db
        finally:
            pass

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: local_settings
    try:
        client = TestClient(app)
        list_resp = client.get("/api/generated-files")
        assert list_resp.status_code == 200
        items = list_resp.json()
        assert len(items) == 2
        assert {i["originalFilename"] for i in items} == {"iphone_16_pro_max.xlsx", "summary.pdf"}

        dl_resp = client.get(f"/api/generated-files/{rec1.id}/download")
        assert dl_resp.status_code == 200
        assert dl_resp.content == xlsx_path.read_bytes()
        assert "iphone_16_pro_max.xlsx" in dl_resp.headers.get("content-disposition", "")
    finally:
        app.dependency_overrides.clear()
        db.close()


def test_dict_and_model_extraction_results_handled_consistently() -> None:
    from app.services.task_orchestrator import (
        _dump_structured,
        _get_structured_records,
        _get_structured_requested_count,
        _get_structured_type,
    )

    dict_res = {
        "type": "product",
        "records": [
            {"title": "Item 1", "price": 100.0, "rating": "4.5", "url": "https://example.com/1"},
            {"title": "Item 2", "price": 200.0, "rating": "4.6", "url": "https://example.com/2"},
        ],
        "requested_count": 2,
    }
    assert len(_get_structured_records(dict_res)) == 2
    assert _get_structured_requested_count(dict_res) == 2
    assert _get_structured_type(dict_res) == "product"

    model_res = StructuredExtractionResult(
        type="product",
        records=dict_res["records"],
        total_extracted=2,
        requested_count=2,
        warnings=[],
    )
    assert len(_get_structured_records(model_res)) == 2
    dumped = _dump_structured(model_res, {"id": "file-abc", "originalFilename": "out.xlsx"})
    assert dumped is not None
    assert len(dumped["records"]) == 2
    assert dumped["generated_file"]["id"] == "file-abc"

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
                target_description=".card",
                expected_outcome="2 products",
                verification_criteria="2 products extracted",
            )
        ],
        verification_criteria=["2 products verified"],
    )
    ok, checks, reason = orchestrator._verify_execution_and_extraction(
        prompt="Extract 2 products with price and rating",
        plan=plan,
        structured=dict_res,
        has_extract_step=True,
    )
    assert ok is True
    assert reason is None
    assert all(c["status"] == "passed" for c in checks)


def test_saved_excel_remains_registered_even_when_verification_fails(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import asyncio
    from app.services.excel_engine import ExcelAutomationEngine

    db_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=db_engine)
    SessionLocal = sessionmaker(bind=db_engine, autocommit=False, autoflush=False)
    db = SessionLocal()

    local_settings = Settings(supabase_url="", supabase_service_role_key="")
    monkeypatch.setattr("app.services.generated_files.get_settings", lambda: local_settings)

    excel_engine = ExcelAutomationEngine(use_com=False, allowed_roots=[str(tmp_path)])
    orchestrator = TaskOrchestrator(
        ai_router=SimpleNamespace(),  # type: ignore[arg-type]
        browser_engine=SimpleNamespace(),  # type: ignore[arg-type]
        excel_engine=excel_engine,
    )

    plan = TaskExecutionPlan(
        task_objective="Extract 5 iPhone 16 Pro Max products and save to Excel",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="excel_create",
                target_description=str(tmp_path / "iphone_report.xlsx"),
                input_value="Products",
                expected_outcome="Workbook created",
                verification_criteria="Workbook created",
            ),
            PlannedStep(
                step_number=2,
                action_type="excel_write",
                target_description="Products!A1:D1",
                input_value='[["Product Name", "Price", "Rating", "Product URL"]]',
                expected_outcome="Headers written",
                verification_criteria="Headers written",
            ),
            PlannedStep(
                step_number=3,
                action_type="excel_save",
                target_description=str(tmp_path / "iphone_report.xlsx"),
                expected_outcome="Workbook saved",
                verification_criteria="Workbook saved",
            ),
            PlannedStep(
                step_number=4,
                action_type="extract",
                target_description=".missing-selector",
                expected_outcome="5 products extracted",
                verification_criteria="5 products extracted",
            ),
        ],
        verification_criteria=["5 products extracted and saved"],
    )

    task = Task(
        id="task-excel-reg-fail-ver",
        prompt="Extract 5 iPhone 16 Pro Max products and save to Excel",
        mode="autonomous",
        status="queued",
        plan_json=plan.model_dump(mode="json"),
        user_id=None,
    )
    db.add(task)
    db.commit()

    # Step 4 uses browser_engine; make it return 0 records so verification fails AFTER excel_save
    async def _fake_create_session(*_args, **_kwargs):
        return SimpleNamespace(
            id="sess-1",
            label="Test",
            engine="chromium",
            status="active",
            headless=True,
            viewport="1440x900",
            current_url="",
            page_title="",
            last_heartbeat=datetime.now(timezone.utc),
        )

    async def _fake_execute_step(*_args, **_kwargs):
        return SimpleNamespace(
            status="completed",
            duration_ms=10,
            current_url="https://www.amazon.in/",
            page_title="Amazon.in",
            extracted_data=[],
            structured_extraction=StructuredExtractionResult(
                type="product", records=[], total_extracted=0, requested_count=5, warnings=[]
            ),
            recovery_notes=[],
            approval_reason=None,
        )

    async def _fake_close_session(*_args, **_kwargs):
        return None

    orchestrator.browser_engine.create_session = _fake_create_session
    orchestrator.browser_engine.execute_step = _fake_execute_step
    orchestrator.browser_engine.close_session = _fake_close_session

    final_task = asyncio.run(orchestrator.run_task(db, task))
    assert final_task.status == "failed"  # Verification failed because 0/5 extracted
    assert final_task.structured_results_json is not None
    assert final_task.structured_results_json["generated_file"]["originalFilename"] == "iphone_report.xlsx"

    # Saved workbook is STILL registered in Generated Files and accessible via API
    files = db.query(GeneratedFile).filter(GeneratedFile.task_id == task.id).all()
    assert len(files) == 1
    assert files[0].original_filename == "iphone_report.xlsx"
    assert Path(files[0].storage_path).is_file()
    db.close()


def test_samsung_generic_query_accepts_galaxy_phones_and_rejects_accessories_and_other_brands() -> None:
    generic_prompt = (
        "Navigate directly to:\n"
        "https://www.amazon.in/s?k=Samsung+phone\n\n"
        "Do not open amazon.com.\n"
        "Wait for the search results to load.\n"
        "Extract the first 5 valid Samsung smartphone listings:\n"
        "- Product Name\n- Price\n- Customer Rating\n- Product URL\n\n"
        "Exclude sponsored listings and accessories.\n"
        "Create Samsung.xlsx with these four columns."
    )

    galaxy_titles = [
        ("Galaxy F07 (Green, 64 GB) (4 GB RAM)", "https://www.amazon.in/SAMSUNG-Galaxy-F07-Green-RAM/dp/B0FT7T3GZF"),
        ("Galaxy F70e 5G (Limelight Green, 128 GB)", "https://www.amazon.in/Samsung-Limelight-Battery/dp/B0GNYYVQGT"),
        ("Galaxy M17 5G Mobile (Sapphire Black, 6GB RAM)", "https://www.amazon.in/Samsung-Storage-Smoothest/dp/B0GN1P5CSY"),
        ("Galaxy F70e 5G (Spotlight Blue, 128 GB)", "https://www.amazon.in/Samsung-Spotlight-Battery/dp/B0GNZPHXGN"),
        ("Galaxy A07 LTE (Green, 4GB RAM, 64GB Storage)", "https://www.amazon.in/Samsung-Storage-Display/dp/B0GRBPCPK8"),
    ]
    for title, url in galaxy_titles:
        assert record_matches_search_query(title, generic_prompt, url) is True

    # Accessories and unrelated brands must still be rejected
    assert record_matches_search_query(
        "Spigen Back Cover for Samsung Galaxy F07",
        generic_prompt,
        "https://www.amazon.in/dp/B0COVER1",
    ) is False
    assert record_matches_search_query(
        "Apple iPhone 15 (128 GB) - Black",
        generic_prompt,
        "https://www.amazon.in/dp/B0IPHONE15",
    ) is False

    # Specific model queries must still enforce model identity
    specific_prompt = "Search Amazon.in for Samsung S25 Ultra and extract 5 products"
    assert record_matches_search_query("Samsung Galaxy S25 Ultra 5G (256 GB)", specific_prompt) is True
    assert record_matches_search_query("Samsung Galaxy S24 5G (256 GB)", specific_prompt) is False
    assert record_matches_search_query("Galaxy F07 (Green, 64 GB)", specific_prompt) is False


def test_rating_normalization_rejects_review_counts_and_urls() -> None:
    from app.services.dom_intelligence import normalize_rating_value

    assert normalize_rating_value("4.3 out of 5 stars") == "4.3"
    assert normalize_rating_value("4.1") == "4.1"
    assert normalize_rating_value("1,245 ratings") is None
    assert normalize_rating_value("3 reviews") is None
    assert normalize_rating_value("https://www.amazon.in/dp/B0FT7T3GZF") is None


def test_authenticated_task_ownership_and_generated_files_isolation(tmp_path: Path, monkeypatch) -> None:
    from app.core.auth import create_access_token, hash_password
    from app.models.user import User
    from app.services.excel_engine import ExcelAutomationEngine

    db_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=db_engine)
    SessionLocal = sessionmaker(bind=db_engine, autocommit=False, autoflush=False)
    db = SessionLocal()

    user_a = User(
        id="usr-auth-a",
        email="usera@example.com",
        password_hash=hash_password("secret123"),
        display_name="User A",
    )
    user_b = User(
        id="usr-auth-b",
        email="userb@example.com",
        password_hash=hash_password("secret123"),
        display_name="User B",
    )
    db.add_all([user_a, user_b])
    db.commit()

    local_settings = Settings(supabase_url="", supabase_service_role_key="", auth_secret_key="test-auth-secret")
    monkeypatch.setattr("app.core.auth.get_settings", lambda: local_settings)
    monkeypatch.setattr("app.services.generated_files.get_settings", lambda: local_settings)

    def _override_db():
        try:
            yield db
        finally:
            pass

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: local_settings
    try:
        token_a = create_access_token(user_a, settings=local_settings)
        token_b = create_access_token(user_b, settings=local_settings)
        client = TestClient(app)

        # 1. User A creates a task -> task.user_id must be usr-auth-a (never None or local-operator)
        create_resp = client.post(
            "/api/tasks",
            json={"prompt": "Create Excel report", "mode": "autonomous", "auto_run": False},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert create_resp.status_code == 201
        task_id = create_resp.json()["id"]
        db_task = db.get(Task, task_id)
        assert db_task is not None
        assert db_task.user_id == user_a.id

        # 2. Register an Excel workbook for User A's task -> GeneratedFile inherits usr-auth-a
        excel_engine = ExcelAutomationEngine(use_com=False, allowed_roots=[str(tmp_path)])
        sid = excel_engine.create_workbook("Report")
        excel_engine.write_cells(sid, "Report!A1:B2", [["Item", "Value"], ["Test", "100"]])
        out_path = tmp_path / "user_a_report.xlsx"
        excel_engine.save_workbook(sid, out_path)
        excel_engine.close_session(sid)

        gf = persist_generated_excel(db, db_task, out_path, settings=local_settings)
        assert gf is not None
        assert gf.user_id == user_a.id
        assert gf.task_id == task_id

        # 3. User A sees and can download their file; User B cannot see or download it
        list_a = client.get("/api/generated-files", headers={"Authorization": f"Bearer {token_a}"})
        assert list_a.status_code == 200
        assert [f["id"] for f in list_a.json()] == [gf.id]

        dl_a = client.get(f"/api/generated-files/{gf.id}/download", headers={"Authorization": f"Bearer {token_a}"})
        assert dl_a.status_code == 200
        assert dl_a.content == out_path.read_bytes()

        list_b = client.get("/api/generated-files", headers={"Authorization": f"Bearer {token_b}"})
        assert list_b.status_code == 200
        assert list_b.json() == []

        dl_b = client.get(f"/api/generated-files/{gf.id}/download", headers={"Authorization": f"Bearer {token_b}"})
        assert dl_b.status_code == 403
    finally:
        app.dependency_overrides.clear()
        db.close()
