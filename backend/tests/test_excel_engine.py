from pathlib import Path
import sys
import types
from unittest.mock import MagicMock

import openpyxl
import pytest

from app.services.excel_engine import (
    ExcelAutomationEngine,
    ExcelEngineError,
    ExcelSecurityError,
)


def test_allowed_directory_and_extension_validation(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    engine = ExcelAutomationEngine(allowed_roots=[allowed])

    assert engine.validate_path(allowed / "book.xlsx") == (allowed / "book.xlsx").resolve()

    with pytest.raises(ExcelSecurityError):
        engine.validate_path(outside / "secret.xlsx")

    with pytest.raises(ExcelSecurityError):
        engine.validate_path(str(allowed) + "\\..\\outside\\secret.xlsx")

    with pytest.raises(ExcelSecurityError):
        engine.validate_path(r"\\fileserver\share\book.xlsx")

    with pytest.raises(ExcelSecurityError):
        engine.validate_path("")

    with pytest.raises(ExcelSecurityError):
        engine.validate_path(allowed / "payload.exe")

    with pytest.raises(ExcelEngineError):
        engine.open_workbook(allowed / "missing.xlsx")


def test_excel_com_isolation_and_macro_security_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed = tmp_path / "workbooks"
    allowed.mkdir()

    fake_sheet = MagicMock()
    fake_sheet.Name = "Sheet1"
    fake_range = MagicMock()
    fake_range.Value = "Hello"
    fake_sheet.Range.return_value = fake_range

    fake_wb = MagicMock()
    fake_wb.ActiveSheet = fake_sheet
    fake_wb.Saved = True

    fake_app = MagicMock()
    fake_app.Workbooks.Add.return_value = fake_wb

    dispatch_ex_calls = []

    def _fake_dispatch_ex(prog_id: str):
        dispatch_ex_calls.append(prog_id)
        return fake_app

    fake_win32com = types.ModuleType("win32com")
    fake_win32com_client = types.ModuleType("win32com.client")
    fake_win32com_client.DispatchEx = _fake_dispatch_ex  # type: ignore[attr-defined]
    fake_win32com_client.Dispatch = MagicMock(side_effect=AssertionError("Must not call Dispatch"))  # type: ignore[attr-defined]
    fake_win32com_client.GetActiveObject = MagicMock(side_effect=AssertionError("Must not attach to existing Excel"))  # type: ignore[attr-defined]
    fake_win32com.client = fake_win32com_client  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "win32com", fake_win32com)
    monkeypatch.setitem(sys.modules, "win32com.client", fake_win32com_client)

    engine = ExcelAutomationEngine(allowed_roots=[allowed], visible=False)
    try:
        sid = engine.create_workbook(sheet_name="Summary")
        assert dispatch_ex_calls == ["Excel.Application"]
        assert fake_app.Visible is False
        assert fake_app.DisplayAlerts is False
        assert fake_app.AskToUpdateLinks is False
        assert fake_app.AutomationSecurity == 3

        engine.write_cells(sid, "A1", "Hello")
        assert engine.read_cells(sid, "A1") == "Hello"

        engine.close_session(sid)
        fake_wb.Close.assert_called_once_with(SaveChanges=False)
        fake_app.Quit.assert_called_once()
    finally:
        engine.shutdown()


def test_excel_com_create_write_read_save_and_openpyxl_verify_integration(
    tmp_path: Path,
) -> None:
    allowed = tmp_path / "excel_workspace"
    allowed.mkdir()
    workbook_path = allowed / "sales_report.xlsx"

    engine = ExcelAutomationEngine(allowed_roots=[allowed], visible=False)
    sid: str | None = None
    try:
        sid = engine.create_workbook(sheet_name="Sales")
        engine.write_cells(sid, "A1", "Product", sheet_name="Sales")
        engine.write_cells(sid, "B1", "Price", sheet_name="Sales")
        engine.write_cells(
            sid,
            "A2:B3",
            [["Laptop", 49990], ["Mouse", 999]],
            sheet_name="Sales",
        )
        engine.write_cells(sid, "B4", "=SUM(B2:B3)", sheet_name="Sales")

        assert engine.read_cells(sid, "A1", sheet_name="Sales") == "Product"
        assert engine.read_cells(sid, "A2:B3", sheet_name="Sales") == [
            ["Laptop", 49990.0],
            ["Mouse", 999.0],
        ]
        assert engine.read_cells(sid, "B4", sheet_name="Sales") == 50989.0

        saved_path = engine.save_workbook(sid, workbook_path)
        assert saved_path == workbook_path.resolve()
        assert saved_path.is_file()

        engine.close_session(sid)
        sid = None

        # Independent verification via openpyxl
        ok_res = engine.verify_saved_values(
            saved_path,
            expected_cells={
                "A1": "Product",
                "B1": "Price",
                "A2": "Laptop",
                "B2": 49990,
                "A3": "Mouse",
                "B3": 999,
                "B4": "=SUM(B2:B3)",
            },
            sheet_name="Sales",
        )
        assert ok_res.verified is True
        assert ok_res.checked_cells == 7
        assert ok_res.mismatches == []

        # Mismatch detection
        bad_res = engine.verify_saved_values(
            saved_path,
            expected_cells={"A2": "WrongItem"},
            sheet_name="Sales",
        )
        assert bad_res.verified is False
        assert len(bad_res.mismatches) == 1
        assert bad_res.mismatches[0]["cell"] == "A2"
    finally:
        if sid is not None:
            engine.close_session(sid)
        engine.shutdown()


def test_excel_com_open_existing_modify_and_save_integration(tmp_path: Path) -> None:
    allowed = tmp_path / "existing"
    allowed.mkdir()
    workbook_path = allowed / "inventory.xlsx"

    # Seed an existing workbook with openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Inventory"
    ws["A1"] = "Item"
    ws["B1"] = "Qty"
    ws["A2"] = "Router"
    ws["B2"] = 12
    wb.save(str(workbook_path))
    wb.close()

    engine = ExcelAutomationEngine(allowed_roots=[allowed], visible=False)
    sid: str | None = None
    try:
        sid = engine.open_workbook(workbook_path)
        assert engine.read_cells(sid, "A2", sheet_name="Inventory") == "Router"
        assert engine.read_cells(sid, "B2", sheet_name="Inventory") == 12.0

        engine.write_cells(sid, "B2", 25, sheet_name="Inventory")
        engine.save_workbook(sid)
        engine.close_session(sid)
        sid = None

        verify_res = engine.verify_saved_values(
            workbook_path,
            expected_cells={"A2": "Router", "B2": 25},
            sheet_name="Inventory",
        )
        assert verify_res.verified is True
    finally:
        if sid is not None:
            engine.close_session(sid)
        engine.shutdown()


def test_sheet_qualified_and_unqualified_range_parsing_and_missing_sheet(
    tmp_path: Path,
) -> None:
    assert ExcelAutomationEngine._parse_sheet_and_range("A1:D4") == (None, "A1:D4")
    assert ExcelAutomationEngine._parse_sheet_and_range("Internship Tracker!A1:D1") == (
        "Internship Tracker",
        "A1:D1",
    )
    assert ExcelAutomationEngine._parse_sheet_and_range("'Internship Tracker'!A2:D4") == (
        "Internship Tracker",
        "A2:D4",
    )
    for bad in ("!A1", "Internship Tracker!Bad", ""):
        with pytest.raises(ExcelEngineError):
            ExcelAutomationEngine._parse_sheet_and_range(bad)

    allowed = tmp_path / "qualified_ws"
    allowed.mkdir()
    workbook_path = allowed / "qualified.xlsx"
    engine = ExcelAutomationEngine(allowed_roots=[allowed], visible=False)
    sid: str | None = None
    try:
        sid = engine.create_workbook(sheet_name="Internship Tracker")
        engine.write_cells(sid, "Internship Tracker!A1:B2", [["Name", "Role"], ["Aarav", "SWE"]])
        assert engine.read_cells(sid, "'Internship Tracker'!A1:B2") == [
            ["Name", "Role"],
            ["Aarav", "SWE"],
        ]

        # Missing worksheet must fail explicitly, never silently ignored
        with pytest.raises(ExcelEngineError, match="not found"):
            engine.write_cells(sid, "Missing Sheet!A1", "Nope")

        engine.save_workbook(sid, workbook_path)
        engine.close_session(sid)
        sid = None

        ok = engine.verify_saved_values(
            workbook_path,
            expected_cells={
                "Internship Tracker!A1": "Name",
                "'Internship Tracker'!B2": "SWE",
            },
        )
        assert ok.verified is True

        with pytest.raises(ExcelEngineError, match="not found"):
            engine.verify_saved_values(
                workbook_path,
                expected_cells={"Missing Sheet!A1": "Nope"},
            )
    finally:
        if sid is not None:
            engine.close_session(sid)
        engine.shutdown()


def test_live_windows_com_create_name_write_format_save_verify_and_cleanup(
    tmp_path: Path,
) -> None:
    """
    Live Windows COM lifecycle test:
    create workbook -> name worksheet -> write cells -> format -> save ->
    verify file exists -> verify contents & sheet name with openpyxl -> clean up Excel process.
    """
    import subprocess
    import time

    def _excel_proc_count() -> int:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq EXCEL.EXE"],
            text=True,
        )
        return sum(1 for line in out.splitlines() if "EXCEL.EXE" in line)

    before_procs = _excel_proc_count()
    allowed = tmp_path / "live_com_ws"
    allowed.mkdir()
    workbook_path = allowed / "Internship_Tracker.xlsx"

    engine = ExcelAutomationEngine(allowed_roots=[allowed], visible=False)
    sid: str | None = None
    try:
        sid = engine.create_workbook(sheet_name="Internship Tracker")
        engine.write_cells(
            sid,
            "Internship Tracker!A1:D1",
            [["Name", "Company", "Role", "Status"]],
        )
        engine.write_cells(
            sid,
            "Internship Tracker!A2:D4",
            [
                ["Alice Smith", "Google", "SWE Intern", "Applied"],
                ["Bob Jones", "Microsoft", "PM Intern", "Interviewing"],
                ["Charlie Brown", "Amazon", "Data Intern", "Offer"],
            ],
        )
        fmt_res = engine.format_cells(sid, "Internship Tracker!A1:D1", format_spec="bold=true")
        assert "bold" in fmt_res["applied"]

        saved_path = engine.save_workbook(sid, workbook_path)
        assert saved_path.is_file()
        assert saved_path.stat().st_size > 0

        engine.close_session(sid)
        sid = None
        engine.shutdown()

        # Verify independently with openpyxl (exact sheet name, not Sheet1, + values + bold)
        wb = openpyxl.load_workbook(str(saved_path))
        try:
            assert "Internship Tracker" in wb.sheetnames
            assert "Sheet1" not in wb.sheetnames
            ws = wb["Internship Tracker"]
            assert ws["A1"].font.bold is True
            assert [ws.cell(1, c).value for c in range(1, 5)] == [
                "Name",
                "Company",
                "Role",
                "Status",
            ]
            assert [ws.cell(4, c).value for c in range(1, 5)] == [
                "Charlie Brown",
                "Amazon",
                "Data Intern",
                "Offer",
            ]
        finally:
            wb.close()

        ver = engine.verify_saved_values(
            saved_path,
            expected_cells={
                "Internship Tracker!A1": "Name",
                "Internship Tracker!D4": "Offer",
            },
        )
        assert ver.verified is True
    finally:
        if sid is not None:
            engine.close_session(sid)
        engine.shutdown()

    deadline = time.monotonic() + 3.0
    after_procs = _excel_proc_count()
    while after_procs > before_procs and time.monotonic() < deadline:
        time.sleep(0.25)
        after_procs = _excel_proc_count()
    assert after_procs <= before_procs


def test_type_aware_excel_verification_handles_numbers_decimals_dates_blanks_and_mismatches(
    tmp_path: Path,
) -> None:
    import datetime

    allowed = tmp_path / "type_aware_ws"
    allowed.mkdir()
    wb_path = allowed / "typed.xlsx"

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws["A1"] = 55000
    ws["B1"] = 12.5
    ws["C1"] = "Hello"
    ws["D1"] = datetime.date(2026, 12, 24)
    ws["E1"] = None
    ws["F1"] = True
    wb.save(str(wb_path))
    wb.close()

    engine = ExcelAutomationEngine(allowed_roots=[allowed], visible=False)
    try:
        ok = engine.verify_saved_values(
            wb_path,
            expected_cells={
                "A1": "55000",
                "B1": "12.50",
                "C1": "Hello",
                "D1": "2026-12-24",
                "E1": "",
                "F1": True,
            },
        )
        assert ok.verified is True, ok.mismatches

        bad = engine.verify_saved_values(
            wb_path,
            expected_cells={
                "A1": "55001",
                "B1": "12.51",
                "C1": "hello",
                "E1": "NonBlank",
                "F1": 1,
            },
        )
        assert bad.verified is False
        assert len(bad.mismatches) == 5
    finally:
        engine.shutdown()


def test_linux_openpyxl_backend_create_write_formula_format_save_reopen_verify(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.services.excel_engine as ee_mod

    allowed = tmp_path / "linux_excel"
    allowed.mkdir()
    wb_path = allowed / "budget.xlsx"

    # Auto-selects openpyxl backend when sys.platform == 'linux'
    monkeypatch.setattr(ee_mod.sys, "platform", "linux")
    engine = ExcelAutomationEngine(allowed_roots=[allowed], visible=False)
    assert engine._use_com is False

    sid = engine.create_workbook(sheet_name="Budget")
    try:
        engine.write_cells(
            sid,
            "Budget!A1:B4",
            [
                ["Item", "Amount"],
                ["Cloud", 100],
                ["Storage", 200],
                ["Total", "=SUM(B2:B3)"],
            ],
        )
        fmt = engine.format_cells(sid, "Budget!A1:B1", "bold=true,size=12")
        assert "bold" in fmt["applied"]
        assert "autofit" in fmt["applied"]

        saved = engine.save_workbook(sid, wb_path)
        assert saved == wb_path.resolve()
        assert saved.is_file() and saved.stat().st_size > 0
    finally:
        engine.close_session(sid)

    # Reopen and read back
    sid2 = engine.open_workbook(wb_path)
    try:
        read_back = engine.read_cells(sid2, "Budget!A1:B4")
        assert read_back[0] == ["Item", "Amount"]
        assert read_back[3] == ["Total", "=SUM(B2:B3)"]
    finally:
        engine.close_session(sid2)

    # Independent verification checks stored formula AND computed value
    ver = engine.verify_saved_values(
        wb_path,
        expected_cells={"B4": 300, "A1": "Item"},
        sheet_name="Budget",
    )
    assert ver.verified is True, ver.mismatches

    ver_formula = engine.verify_saved_values(
        wb_path,
        expected_cells={"B4": "=SUM(B2:B3)"},
        sheet_name="Budget",
    )
    assert ver_formula.verified is True, ver_formula.mismatches

    # Check bold font persisted
    wb_check = openpyxl.load_workbook(str(wb_path), read_only=True)
    try:
        assert wb_check["Budget"]["A1"].font.bold is True
        assert wb_check["Budget"]["A1"].font.size == 12
    finally:
        wb_check.close()
