from __future__ import annotations

import concurrent.futures
from dataclasses import dataclass, field
import datetime
from decimal import Decimal, InvalidOperation
import gc
import logging
import os
from pathlib import Path
import queue
import re
import sys
import threading
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, TypeVar
import uuid

from fastapi import status
import openpyxl

from app.core.config import get_user_documents_dir
from app.core.exceptions import AppError

logger = logging.getLogger("zoperator.excel")
_T = TypeVar("_T")

# Excel COM constants
_MSO_AUTOMATION_SECURITY_FORCE_DISABLE = 3
_XL_OPEN_XML_WORKBOOK = 51  # .xlsx

ALLOWED_EXCEL_EXTENSIONS = frozenset({".xlsx", ".xlsm", ".xls", ".csv"})
_A1_RANGE_RE = re.compile(
    r"^[A-Za-z]{1,3}[1-9][0-9]*(?::[A-Za-z]{1,3}[1-9][0-9]*)?$"
)


class ExcelEngineError(AppError):
    """Base error for Windows Excel COM / workbook automation failures."""

    def __init__(
        self,
        message: str,
        status_code: int = status.HTTP_502_BAD_GATEWAY,
    ) -> None:
        super().__init__(message=message, status_code=status_code)


class ExcelSecurityError(ExcelEngineError):
    """Raised when a workbook path violates allowed-directory or extension rules."""

    def __init__(self, message: str) -> None:
        super().__init__(message=message, status_code=status.HTTP_403_FORBIDDEN)


@dataclass
class ExcelVerificationResult:
    """Result of independent openpyxl verification against a saved workbook."""

    verified: bool
    file_path: str
    sheet_name: str
    checked_cells: int
    mismatches: List[Dict[str, Any]] = field(default_factory=list)
    actual_values: Dict[str, Any] = field(default_factory=dict)


class _STAWorker:
    """
    Dedicated Single-Threaded Apartment (STA) worker thread for Windows COM.
    Initializes COM on entry (`CoInitialize`) and uninitializes on exit (`CoUninitialize`).
    """

    def __init__(self, name: str = "zoperator-excel-sta") -> None:
        self._queue: queue.Queue[
            Optional[Tuple[Callable[[], Any], concurrent.futures.Future[Any]]]
        ] = queue.Queue()
        self._started = threading.Event()
        self._init_error: Optional[BaseException] = None
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self._thread.start()
        self._started.wait(timeout=10.0)
        if self._init_error is not None:
            raise ExcelEngineError(
                f"Failed to initialize Excel STA COM thread: {self._init_error}"
            )

    @staticmethod
    def _ensure_pywin32_paths() -> None:
        """
        Ensure pywin32 DLL and extension paths (pywin32_system32, win32, win32/lib,
        pythonwin) are registered even under uvicorn --reload / multiprocessing spawn.
        """
        candidate_site_packages = [
            Path(sys.prefix) / "Lib" / "site-packages",
            Path(__file__).resolve().parents[2] / ".venv" / "Lib" / "site-packages",
        ]
        for sp in candidate_site_packages:
            if not sp.is_dir():
                continue
            for sub in ("", "win32", r"win32\lib", "pythonwin"):
                p = str(sp / sub) if sub else str(sp)
                if os.path.isdir(p) and p not in sys.path:
                    sys.path.append(p)
            dll_dir = sp / "pywin32_system32"
            if dll_dir.is_dir():
                dll_str = str(dll_dir)
                if hasattr(os, "add_dll_directory"):
                    try:
                        os.add_dll_directory(dll_str)
                    except OSError:
                        pass
                if dll_str not in os.environ.get("PATH", ""):
                    os.environ["PATH"] = f"{dll_str};{os.environ.get('PATH', '')}"
            try:
                import pywin32_bootstrap  # type: ignore[import-untyped]  # noqa: F401
            except ImportError:
                pass
            break

    def _run(self) -> None:
        try:
            self._ensure_pywin32_paths()
            import pywintypes  # type: ignore[import-untyped]
            import pythoncom  # type: ignore[import-untyped]

            logger.info(
                "Excel STA COM initialized (executable=%s, pywintypes=%s)",
                sys.executable,
                getattr(pywintypes, "__file__", "unknown"),
            )
            pythoncom.CoInitialize()
        except BaseException as exc:  # pragma: no cover - platform dependent
            self._init_error = exc
            self._started.set()
            return

        self._started.set()
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                fn, fut = item
                if fut.set_running_or_notify_cancel():
                    try:
                        res = fn()
                        fut.set_result(res)
                    except BaseException as exc:
                        fut.set_exception(exc)
        finally:
            try:
                pythoncom.CoUninitialize()
            except BaseException:
                pass

    def submit(self, fn: Callable[[], _T], timeout_seconds: float = 20.0) -> _T:
        if not self._thread.is_alive():
            raise ExcelEngineError("Excel STA worker thread is not running.")
        fut: concurrent.futures.Future[_T] = concurrent.futures.Future()
        self._queue.put((fn, fut))
        try:
            return fut.result(timeout=timeout_seconds)
        except concurrent.futures.TimeoutError as exc:
            raise ExcelEngineError(
                f"Excel operation timed out after {timeout_seconds:.1f}s.",
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            ) from exc

    def shutdown(self) -> None:
        if self._thread.is_alive():
            self._queue.put(None)
            self._thread.join(timeout=5.0)


def _get_hwnd_pid(hwnd: Any) -> Optional[int]:
    """Return the Windows PID owning the given HWND, or None."""
    try:
        import ctypes
        from ctypes import wintypes

        pid = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
        return int(pid.value) if pid.value else None
    except Exception:
        return None


def _is_pid_running(pid: int) -> bool:
    try:
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return False
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:
        return False


def _terminate_isolated_pid(pid: int) -> None:
    try:
        import ctypes

        PROCESS_TERMINATE = 0x0001
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
        if handle:
            try:
                ctypes.windll.kernel32.TerminateProcess(handle, 1)
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:
        pass


@dataclass
class _ExcelSession:
    session_id: str
    app: Any
    workbook: Any
    file_path: Optional[Path] = None
    pid: Optional[int] = None
    is_com: bool = True


class ExcelAutomationEngine:
    """
    Isolated Windows Desktop Microsoft Excel automation engine via pywin32 COM
    (`DispatchEx`) + independent `openpyxl` verification.

    - Uses a dedicated STA worker thread for COM thread-safety.
    - Uses `DispatchEx("Excel.Application")` to never attach to or close user Excel windows.
    - Disables macros (`AutomationSecurity = 3`) and suppresses modal alerts.
    - Enforces strict allowed-directory validation for all file operations.
    """

    def __init__(
        self,
        allowed_roots: Sequence[Path | str],
        visible: bool = False,
        step_timeout_seconds: float = 20.0,
        use_com: Optional[bool] = None,
    ) -> None:
        if not allowed_roots:
            raise ValueError("allowed_roots must contain at least one directory.")
        self._allowed_roots: List[Path] = [Path(p).resolve() for p in allowed_roots]
        self._visible = visible
        self._timeout = step_timeout_seconds
        self._use_com = (sys.platform == "win32") if use_com is None else use_com
        self._worker: Optional[_STAWorker] = None
        self._sessions: Dict[str, _ExcelSession] = {}
        self._task_sessions: Dict[str, str] = {}
        self._task_written: Dict[str, Dict[str, Any]] = {}
        self._task_paths: Dict[str, Path] = {}
        self._task_sheets: Dict[str, Optional[str]] = {}
        self._lock = threading.Lock()

    def _get_worker(self) -> _STAWorker:
        if sys.platform != "win32":
            raise ExcelEngineError(
                "Windows Desktop Excel COM automation is only supported on Windows (pywin32 is unavailable on this platform).",
                status_code=status.HTTP_501_NOT_IMPLEMENTED,
            )
        with self._lock:
            if self._worker is None:
                self._worker = _STAWorker()
            return self._worker

    def validate_path(self, raw_path: str | Path, *, must_exist: bool = False) -> Path:
        """
        Validate that `raw_path` is a safe local path inside `allowed_roots`
        with an allowed spreadsheet extension.
        """
        if raw_path is None or not str(raw_path).strip():
            raise ExcelSecurityError("Workbook path must not be empty.")

        raw_str = str(raw_path).strip()
        if raw_str.startswith("\\\\") or raw_str.startswith("//"):
            raise ExcelSecurityError("UNC network paths are not permitted.")

        candidate = Path(raw_str)
        if ".." in candidate.parts:
            raise ExcelSecurityError("Parent directory traversal ('..') is not permitted.")

        if candidate.is_symlink():
            raise ExcelSecurityError("Symlink workbook targets are not permitted.")

        resolved = candidate.resolve()
        if not any(resolved.is_relative_to(root) for root in self._allowed_roots):
            raise ExcelSecurityError(
                f"Access denied: '{resolved}' is outside allowed Excel directories."
            )

        if resolved.suffix.lower() not in ALLOWED_EXCEL_EXTENSIONS:
            raise ExcelSecurityError(
                f"Unsupported file extension '{resolved.suffix}'. "
                f"Allowed: {sorted(ALLOWED_EXCEL_EXTENSIONS)}"
            )

        if must_exist and not resolved.is_file():
            raise ExcelEngineError(
                f"Workbook file not found: '{resolved}'",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        return resolved

    @staticmethod
    def _parse_sheet_and_range(
        cell_or_range: str,
        sheet_name: Optional[str] = None,
    ) -> Tuple[Optional[str], str]:
        """
        Parse either an unqualified range (`A1:D4`) or a sheet-qualified range
        (`Internship Tracker!A1:D4` or `'Internship Tracker'!A1:D4`).
        """
        cleaned = (cell_or_range or "").strip()
        if not cleaned:
            raise ExcelEngineError(
                f"Invalid Excel cell/range notation: '{cell_or_range}'. Expected A1, A1:B5, or Sheet!A1:B5.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )

        resolved_sheet = sheet_name
        range_part = cleaned
        if "!" in cleaned:
            raw_sheet, raw_range = cleaned.rsplit("!", 1)
            raw_sheet = raw_sheet.strip()
            if raw_sheet.startswith("'") and raw_sheet.endswith("'") and len(raw_sheet) >= 2:
                raw_sheet = raw_sheet[1:-1].replace("''", "'").strip()
            if not raw_sheet:
                raise ExcelEngineError(
                    f"Invalid sheet name in range notation: '{cell_or_range}'.",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            resolved_sheet = raw_sheet
            range_part = raw_range.strip()

        if not _A1_RANGE_RE.match(range_part):
            raise ExcelEngineError(
                f"Invalid Excel cell/range notation: '{cell_or_range}'. Expected A1, A1:B5, or Sheet!A1:B5.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        return resolved_sheet, range_part

    @classmethod
    def _validate_range(cls, cell_or_range: str) -> str:
        _, range_part = cls._parse_sheet_and_range(cell_or_range)
        return range_part

    def _launch_isolated_excel(self) -> Any:
        import win32com.client  # type: ignore[import-untyped]

        app = win32com.client.DispatchEx("Excel.Application")
        app.Visible = self._visible
        app.DisplayAlerts = False
        app.AskToUpdateLinks = False
        app.AutomationSecurity = _MSO_AUTOMATION_SECURITY_FORCE_DISABLE
        return app

    @staticmethod
    def _select_sheet(workbook: Any, sheet_name: Optional[str]) -> Any:
        if sheet_name:
            try:
                return workbook.Worksheets(sheet_name)
            except Exception as exc:
                raise ExcelEngineError(
                    f"Worksheet '{sheet_name}' not found: {exc}",
                    status_code=status.HTTP_404_NOT_FOUND,
                ) from exc
        return workbook.ActiveSheet

    @staticmethod
    def _sanitize_sheet_name(sheet_name: str) -> str:
        cleaned = re.sub(r"[:\\/?*\[\]]", "_", sheet_name).strip()
        if not cleaned:
            raise ExcelEngineError(
                f"Invalid Excel worksheet name: '{sheet_name}'.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        return cleaned[:31]

    @staticmethod
    def _openpyxl_select_sheet(workbook: Any, sheet_name: Optional[str]) -> Any:
        if sheet_name:
            if sheet_name not in workbook.sheetnames:
                raise ExcelEngineError(
                    f"Worksheet '{sheet_name}' not found.",
                    status_code=status.HTTP_404_NOT_FOUND,
                )
            return workbook[sheet_name]
        return workbook.active

    @staticmethod
    def _evaluate_openpyxl_formula(ws: Any, formula: str) -> Any:
        """
        Safely evaluate common Excel formulas (SUM, AVERAGE, MIN, MAX, COUNT, and basic
        cell arithmetic) from worksheet cell values when saved via openpyxl on Linux.
        """
        expr = (formula or "").strip()
        if not expr.startswith("="):
            return formula
        body = expr[1:].strip()

        def _cell_num(coord: str) -> Optional[float]:
            val = ws[coord.strip()].value
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return float(val)
            if isinstance(val, str):
                try:
                    return float(val.strip())
                except ValueError:
                    return None
            return None

        def _range_nums(rng_str: str) -> List[float]:
            from openpyxl.utils.cell import range_boundaries

            min_col, min_row, max_col, max_row = range_boundaries(rng_str.strip())
            nums: List[float] = []
            for r in range(min_row, max_row + 1):
                for c in range(min_col, max_col + 1):
                    v = ws.cell(row=r, column=c).value
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        nums.append(float(v))
            return nums

        fn_m = re.fullmatch(
            r"(SUM|AVERAGE|MIN|MAX|COUNT)\(\s*([A-Za-z]{1,3}[1-9][0-9]*(?::[A-Za-z]{1,3}[1-9][0-9]*)?)\s*\)",
            body,
            re.IGNORECASE,
        )
        if fn_m:
            fn_name = fn_m.group(1).upper()
            arg = fn_m.group(2)
            vals = _range_nums(arg) if ":" in arg else ([v] if (v := _cell_num(arg)) is not None else [])
            if fn_name == "COUNT":
                return len(vals)
            if not vals:
                return 0
            if fn_name == "SUM":
                res = sum(vals)
            elif fn_name == "AVERAGE":
                res = sum(vals) / len(vals)
            elif fn_name == "MIN":
                res = min(vals)
            else:
                res = max(vals)
            return int(res) if res == int(res) else res

        arith_m = re.fullmatch(
            r"([A-Za-z]{1,3}[1-9][0-9]*)\s*([+\-*])\s*([A-Za-z]{1,3}[1-9][0-9]*)",
            body,
        )
        if arith_m:
            a = _cell_num(arith_m.group(1))
            b = _cell_num(arith_m.group(3))
            op = arith_m.group(2)
            if a is not None and b is not None:
                res = a + b if op == "+" else (a - b if op == "-" else a * b)
                return int(res) if res == int(res) else res

        return formula

    def create_workbook(self, sheet_name: Optional[str] = None) -> str:
        """Create a new isolated workbook session and return its session_id."""
        session_id = f"excel-{uuid.uuid4().hex[:12]}"
        target_sheet = self._sanitize_sheet_name(sheet_name) if sheet_name else None

        if not self._use_com:
            wb = openpyxl.Workbook()
            if target_sheet:
                wb.active.title = target_sheet
            session = _ExcelSession(
                session_id=session_id,
                app=None,
                workbook=wb,
                is_com=False,
            )
            with self._lock:
                self._sessions[session_id] = session
            logger.info("Created openpyxl Excel workbook session %s (sheet=%s)", session_id, target_sheet or "default")
            return session_id

        def _op() -> _ExcelSession:
            app = self._launch_isolated_excel()
            try:
                wb = app.Workbooks.Add()
                if target_sheet:
                    wb.ActiveSheet.Name = target_sheet
                    if wb.ActiveSheet.Name != target_sheet:
                        raise ExcelEngineError(
                            f"Failed to name worksheet '{target_sheet}' (got '{wb.ActiveSheet.Name}')."
                        )
                return _ExcelSession(
                    session_id=session_id,
                    app=app,
                    workbook=wb,
                    pid=_get_hwnd_pid(getattr(app, "Hwnd", None)),
                )
            except Exception as exc:
                logger.error("Failed to create Excel workbook (sheet=%s): %s", target_sheet, exc)
                try:
                    app.Quit()
                except Exception:
                    pass
                if isinstance(exc, ExcelEngineError):
                    raise
                raise ExcelEngineError(f"Failed to create Excel workbook: {exc}") from exc

        session = self._get_worker().submit(_op, timeout_seconds=self._timeout)
        with self._lock:
            self._sessions[session_id] = session
        logger.info("Created isolated Excel workbook session %s (sheet=%s)", session_id, target_sheet or "default")
        return session_id

    def open_workbook(self, file_path: str | Path) -> str:
        """Open an existing allowed workbook in an isolated Excel instance (or openpyxl on Linux)."""
        resolved = self.validate_path(file_path, must_exist=True)
        session_id = f"excel-{uuid.uuid4().hex[:12]}"

        if not self._use_com:
            try:
                wb = openpyxl.load_workbook(filename=str(resolved), data_only=False)
            except Exception as exc:
                raise ExcelEngineError(f"Failed to open workbook '{resolved}': {exc}") from exc
            session = _ExcelSession(
                session_id=session_id,
                app=None,
                workbook=wb,
                file_path=resolved,
                is_com=False,
            )
            with self._lock:
                self._sessions[session_id] = session
            logger.info("Opened openpyxl workbook '%s' in session %s", resolved, session_id)
            return session_id

        def _op() -> _ExcelSession:
            app = self._launch_isolated_excel()
            try:
                wb = app.Workbooks.Open(
                    str(resolved),
                    UpdateLinks=0,
                    ReadOnly=False,
                    IgnoreReadOnlyRecommended=True,
                )
                return _ExcelSession(
                    session_id=session_id,
                    app=app,
                    workbook=wb,
                    file_path=resolved,
                    pid=_get_hwnd_pid(getattr(app, "Hwnd", None)),
                )
            except Exception as exc:
                try:
                    app.Quit()
                except Exception:
                    pass
                raise ExcelEngineError(f"Failed to open workbook '{resolved}': {exc}") from exc

        session = self._get_worker().submit(_op, timeout_seconds=self._timeout)
        with self._lock:
            self._sessions[session_id] = session
        logger.info("Opened workbook '%s' in session %s", resolved, session_id)
        return session_id

    def _get_session(self, session_id: str) -> _ExcelSession:
        with self._lock:
            session = self._sessions.get(session_id)
        if session is None:
            raise ExcelEngineError(
                f"Excel session '{session_id}' not found or already closed.",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        return session

    @staticmethod
    def _sanitize_excel_cell_value(val: Any) -> Any:
        """Prevent literal '#N/A' strings from producing Excel error cells."""
        if isinstance(val, str) and val.strip().upper() == "#N/A":
            return "N/A"
        return val

    def write_cells(
        self,
        session_id: str,
        cell_or_range: str,
        values: Any,
        sheet_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Write a scalar value to a cell or a 2D list/tuple to a range."""
        session = self._get_session(session_id)
        target_sheet, target = self._parse_sheet_and_range(cell_or_range, sheet_name)

        if isinstance(values, list):
            sanitized_values: Any = [
                [self._sanitize_excel_cell_value(c) for c in (row if isinstance(row, (list, tuple)) else [row])]
                for row in values
            ]
        else:
            sanitized_values = self._sanitize_excel_cell_value(values)

        if not session.is_com:
            from openpyxl.utils.cell import range_boundaries

            ws = self._openpyxl_select_sheet(session.workbook, target_sheet)
            min_col, min_row, max_col, max_row = range_boundaries(target)
            if isinstance(sanitized_values, list):
                for r_offset, row in enumerate(sanitized_values):
                    row_vals = row if isinstance(row, (list, tuple)) else [row]
                    for c_offset, val in enumerate(row_vals):
                        r_idx = min_row + r_offset
                        c_idx = min_col + c_offset
                        if r_idx <= max_row and c_idx <= max_col:
                            ws.cell(row=r_idx, column=c_idx, value=val)
            else:
                ws.cell(row=min_row, column=min_col, value=sanitized_values)
            return {
                "session_id": session_id,
                "sheet": ws.title,
                "range": target,
                "written": sanitized_values,
            }

        def _op() -> Dict[str, Any]:
            ws = self._select_sheet(session.workbook, target_sheet)
            rng = ws.Range(target)
            if isinstance(sanitized_values, list):
                com_values = tuple(
                    tuple(row) if isinstance(row, (list, tuple)) else (row,)
                    for row in sanitized_values
                )
                rng.Value = com_values
                readback = rng.Value
                has_non_none = any(
                    cell is not None
                    for row in (sanitized_values if isinstance(sanitized_values, list) else [[sanitized_values]])
                    for cell in (row if isinstance(row, (list, tuple)) else [row])
                )
                if has_non_none:
                    if readback is None:
                        raise ExcelEngineError(
                            f"Excel COM write to '{ws.Name}!{target}' did not persist values."
                        )
                    if isinstance(readback, tuple):
                        flat_rb = [
                            c
                            for r in readback
                            for c in (r if isinstance(r, tuple) else (r,))
                        ]
                        if not any(c is not None for c in flat_rb):
                            raise ExcelEngineError(
                                f"Excel COM write to '{ws.Name}!{target}' left all cells empty."
                            )
            else:
                rng.Value = values
                readback = rng.Value
                if values is not None and readback is None:
                    raise ExcelEngineError(
                        f"Excel COM write to '{ws.Name}!{target}' did not persist value."
                    )
            return {
                "session_id": session_id,
                "sheet": ws.Name,
                "range": target,
                "written": values,
            }

        return self._get_worker().submit(_op, timeout_seconds=self._timeout)

    def read_cells(
        self,
        session_id: str,
        cell_or_range: str,
        sheet_name: Optional[str] = None,
    ) -> Any:
        """Read actual cell or range values from the live Excel workbook."""
        session = self._get_session(session_id)
        target_sheet, target = self._parse_sheet_and_range(cell_or_range, sheet_name)

        if not session.is_com:
            from openpyxl.utils.cell import range_boundaries

            ws = self._openpyxl_select_sheet(session.workbook, target_sheet)
            min_col, min_row, max_col, max_row = range_boundaries(target)
            if min_col == max_col and min_row == max_row:
                return ws.cell(row=min_row, column=min_col).value
            return [
                [ws.cell(row=r, column=c).value for c in range(min_col, max_col + 1)]
                for r in range(min_row, max_row + 1)
            ]

        def _op() -> Any:
            ws = self._select_sheet(session.workbook, target_sheet)
            raw = ws.Range(target).Value
            if isinstance(raw, tuple):
                return [list(row) if isinstance(row, tuple) else row for row in raw]
            return raw

        return self._get_worker().submit(_op, timeout_seconds=self._timeout)

    def save_workbook(
        self,
        session_id: str,
        file_path: Optional[str | Path] = None,
    ) -> Path:
        """Save the workbook to an allowed path (or in-place if already bound)."""
        session = self._get_session(session_id)
        if file_path is not None:
            raw_p = Path(str(file_path).strip())
            if not raw_p.is_absolute():
                target_path = self.resolve_export_path(file_path, must_exist=False)
            else:
                target_path = self.validate_path(file_path, must_exist=False)
        elif session.file_path is not None:
            target_path = self.validate_path(session.file_path, must_exist=False)
        else:
            raise ExcelEngineError(
                "file_path is required when saving a newly created workbook.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )

        target_path.parent.mkdir(parents=True, exist_ok=True)

        def _op() -> Path:
            try:
                if file_path is not None or session.file_path is None:
                    if target_path.suffix.lower() == ".xlsx":
                        session.workbook.SaveAs(
                            str(target_path), FileFormat=_XL_OPEN_XML_WORKBOOK
                        )
                    else:
                        session.workbook.SaveAs(str(target_path))
                    session.file_path = target_path
                else:
                    session.workbook.Save()

                if not session.workbook.Saved:
                    raise ExcelEngineError(f"Workbook '{target_path}' failed to mark Saved=True.")
                return target_path
            except Exception as exc:
                logger.error("Failed to save Excel workbook to '%s': %s", target_path, exc)
                if isinstance(exc, ExcelEngineError):
                    raise
                raise ExcelEngineError(f"Failed to save workbook '{target_path}': {exc}") from exc

        saved = (
            (lambda: (
                session.workbook.save(str(target_path)),
                setattr(session, "file_path", target_path),
                target_path,
            )[-1])()
            if not session.is_com
            else self._get_worker().submit(_op, timeout_seconds=self._timeout)
        )
        if not saved.is_file() or saved.stat().st_size == 0:
            logger.error("Saved workbook missing or empty on disk: '%s'", saved)
            raise ExcelEngineError(f"Saved workbook missing or empty on disk: '{saved}'")
        if saved.suffix.lower() in {".xlsx", ".xlsm"}:
            try:
                wb_check = openpyxl.load_workbook(filename=str(saved), read_only=True)
                try:
                    if not wb_check.sheetnames:
                        raise ExcelEngineError(f"Saved workbook '{saved}' contains no worksheets.")
                finally:
                    wb_check.close()
            except ExcelEngineError:
                raise
            except Exception as exc:
                raise ExcelEngineError(
                    f"Saved workbook '{saved}' failed readability check: {exc}"
                ) from exc
        logger.info("Saved Excel workbook session %s -> %s", session_id, saved)
        return saved

    def verify_saved_values(
        self,
        file_path: str | Path,
        expected_cells: Dict[str, Any],
        sheet_name: Optional[str] = None,
    ) -> ExcelVerificationResult:
        """
        Independently verify saved cell values on disk using openpyxl (outside Excel COM).
        """
        resolved = self.validate_path(file_path, must_exist=True)
        if not expected_cells:
            raise ExcelEngineError(
                "expected_cells must contain at least one cell coordinate to verify.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )

        wb = openpyxl.load_workbook(filename=str(resolved), read_only=True, data_only=False)
        try:
            if sheet_name:
                if sheet_name not in wb.sheetnames:
                    raise ExcelEngineError(
                        f"Worksheet '{sheet_name}' not found in saved workbook '{resolved}'.",
                        status_code=status.HTTP_404_NOT_FOUND,
                    )
                ws = wb[sheet_name]
            else:
                ws = wb.active

            mismatches: List[Dict[str, Any]] = []
            actual_values: Dict[str, Any] = {}
            for coord, expected in expected_cells.items():
                coord_sheet, valid_coord = self._parse_sheet_and_range(coord, sheet_name)
                if coord_sheet:
                    if coord_sheet not in wb.sheetnames:
                        raise ExcelEngineError(
                            f"Worksheet '{coord_sheet}' not found in saved workbook '{resolved}'.",
                            status_code=status.HTTP_404_NOT_FOUND,
                        )
                    target_ws = wb[coord_sheet]
                else:
                    target_ws = ws
                actual = target_ws[valid_coord].value
                if (
                    isinstance(actual, str)
                    and actual.startswith("=")
                    and not (isinstance(expected, str) and expected.strip().startswith("="))
                ):
                    actual = self._evaluate_openpyxl_formula(target_ws, actual)
                key = f"{coord_sheet}!{valid_coord}" if "!" in coord else valid_coord
                actual_values[key] = actual
                if not self._values_match(expected, actual):
                    mismatches.append(
                        {
                            "cell": key,
                            "expected": expected,
                            "actual": actual,
                        }
                    )

            return ExcelVerificationResult(
                verified=len(mismatches) == 0,
                file_path=str(resolved),
                sheet_name=ws.title,
                checked_cells=len(expected_cells),
                mismatches=mismatches,
                actual_values=actual_values,
            )
        finally:
            wb.close()

    @staticmethod
    def _to_decimal(value: Any) -> Optional[Decimal]:
        """Convert int/float/Decimal or plain numeric string to finite Decimal, else None."""
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, Decimal):
            return value if value.is_finite() else None
        if isinstance(value, int):
            return Decimal(value)
        if isinstance(value, float):
            try:
                d = Decimal(str(value))
                return d if d.is_finite() else None
            except InvalidOperation:
                return None
        if isinstance(value, str):
            s = value.strip()
            if not s:
                return None
            # Only treat plain numeric strings (optional +/-, digits, optional decimal) as numbers
            if not re.match(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$", s):
                return None
            try:
                d = Decimal(s)
                return d if d.is_finite() else None
            except InvalidOperation:
                return None
        return None

    @classmethod
    def _values_match(cls, expected: Any, actual: Any) -> bool:
        """
        Type-aware comparison between expected cell value and openpyxl readback:
        - Blank equivalence: None and whitespace-only/empty string match each other.
        - Booleans: compared strictly as booleans (not coerced to 0/1).
        - Numbers: equivalent numeric values (e.g. "55000" == 55000, "12.50" == 12.5) pass.
        - Dates/datetimes: compare date/ISO representation when Excel stores a date.
        - Text: exact string equality.
        """
        exp_blank = expected is None or (isinstance(expected, str) and expected.strip() == "")
        act_blank = actual is None or (isinstance(actual, str) and actual.strip() == "")
        if exp_blank and act_blank:
            return True
        if exp_blank != act_blank:
            return False

        if isinstance(expected, bool) or isinstance(actual, bool):
            return isinstance(expected, bool) and isinstance(actual, bool) and expected is actual

        exp_num = cls._to_decimal(expected)
        act_num = cls._to_decimal(actual)
        if exp_num is not None and act_num is not None:
            return exp_num == act_num

        if isinstance(actual, (datetime.datetime, datetime.date)):
            act_iso = actual.date().isoformat() if isinstance(actual, datetime.datetime) else actual.isoformat()
            if isinstance(expected, (datetime.datetime, datetime.date)):
                exp_iso = expected.date().isoformat() if isinstance(expected, datetime.datetime) else expected.isoformat()
                return exp_iso == act_iso
            return str(expected).strip() == act_iso

        if isinstance(expected, str) and isinstance(actual, str):
            return expected == actual

        return expected == actual

    def close_session(self, session_id: str) -> None:
        """Close the workbook and quit ONLY the isolated Excel COM instance."""
        with self._lock:
            session = self._sessions.pop(session_id, None)
        if session is None:
            return
        if not session.is_com:
            try:
                if session.workbook is not None:
                    session.workbook.close()
            except Exception:
                pass
            session.workbook = None
            logger.info("Closed openpyxl Excel session %s", session_id)
            return

        def _op() -> None:
            wb = session.workbook
            app = session.app
            pid = session.pid
            session.workbook = None
            session.app = None
            try:
                if wb is not None:
                    wb.Close(SaveChanges=False)
            except Exception:
                pass
            del wb
            gc.collect()
            try:
                import pythoncom  # type: ignore[import-untyped]

                pythoncom.PumpWaitingMessages()
            except Exception:
                pass
            try:
                if app is not None:
                    app.Quit()
            except Exception:
                pass
            del app
            if pid is not None:
                import time

                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and _is_pid_running(pid):
                    time.sleep(0.1)
                if _is_pid_running(pid):
                    _terminate_isolated_pid(pid)

        self._get_worker().submit(_op, timeout_seconds=self._timeout)
        logger.info("Closed isolated Excel session %s", session_id)

    def has_session(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._sessions

    def get_session_info(self, session_id: str) -> Dict[str, Any]:
        session = self._get_session(session_id)
        if not session.is_com:
            return {
                "session_id": session.session_id,
                "file_path": str(session.file_path) if session.file_path else None,
                "active_sheet": session.workbook.active.title,
            }

        def _op() -> Dict[str, Any]:
            return {
                "session_id": session.session_id,
                "file_path": str(session.file_path) if session.file_path else None,
                "active_sheet": session.workbook.ActiveSheet.Name,
            }

        return self._get_worker().submit(_op, timeout_seconds=self._timeout)

    def get_default_export_dir(self) -> Path:
        """
        Return the default export directory inside `allowed_roots`.
        Prefers the current user's Documents folder when authorized; otherwise uses `allowed_roots[0]`.
        """
        docs_dir = get_user_documents_dir()
        for root in self._allowed_roots:
            if docs_dir == root or docs_dir.is_relative_to(root):
                docs_dir.mkdir(parents=True, exist_ok=True)
                return docs_dir
        self._allowed_roots[0].mkdir(parents=True, exist_ok=True)
        return self._allowed_roots[0]

    def resolve_export_path(
        self,
        raw_path: str | Path,
        *,
        default_ext: str = ".xlsx",
        allowed_extensions: Optional[Sequence[str]] = None,
        must_exist: bool = False,
    ) -> Path:
        """
        Centralized secure export-path resolver:
        - Resolves bare/relative filenames into the default Documents (or primary allowed) folder
        - Rejects UNC paths, `..` traversal, symlinks, and unauthorized destinations
        - Validates extension and creates destination directory if needed
        """
        raw_str = str(raw_path or "").strip()
        if not raw_str:
            raise ExcelSecurityError("Workbook path must not be empty.")
        if raw_str.startswith("\\\\") or raw_str.startswith("//"):
            raise ExcelSecurityError("UNC network paths are not permitted.")
        p = Path(raw_str)
        if ".." in p.parts:
            raise ExcelSecurityError("Parent directory traversal ('..') is not permitted.")
        if p.is_symlink():
            raise ExcelSecurityError("Symlink workbook targets are not permitted.")

        exts = (
            frozenset(e.lower() for e in allowed_extensions)
            if allowed_extensions is not None
            else ALLOWED_EXCEL_EXTENSIONS
        )
        if not p.suffix and default_ext:
            norm_ext = default_ext if default_ext.startswith(".") else f".{default_ext}"
            p = Path(f"{raw_str}{norm_ext}")

        if not p.is_absolute():
            p = self.get_default_export_dir() / p

        resolved = p.resolve()
        if not any(resolved.is_relative_to(root) for root in self._allowed_roots):
            raise ExcelSecurityError(
                f"Access denied: '{resolved}' is outside allowed Excel directories."
            )
        if resolved.suffix.lower() not in exts:
            raise ExcelSecurityError(
                f"Unsupported file extension '{resolved.suffix}'. Allowed: {sorted(exts)}"
            )
        if must_exist and not resolved.is_file():
            raise ExcelEngineError(
                f"Workbook file not found: '{resolved}'",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        if not must_exist:
            resolved.parent.mkdir(parents=True, exist_ok=True)
        return resolved

    def resolve_workbook_path(self, raw_path: str | Path, *, must_exist: bool = False) -> Path:
        """
        Resolve relative filenames into the primary export root, then run strict
        validation checks (rejects `..`, UNC paths, symlinks, outside dirs, bad extensions).
        """
        return self.resolve_export_path(raw_path, must_exist=must_exist)

    def format_cells(
        self,
        session_id: str,
        cell_or_range: str,
        format_spec: Optional[str] = None,
        sheet_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Apply basic header/cell formatting (bold, font size, autofit) on a range."""
        session = self._get_session(session_id)
        target_sheet, target = self._parse_sheet_and_range(cell_or_range, sheet_name)
        spec_lower = (format_spec or "bold=true").lower()

        if not session.is_com:
            from openpyxl.styles import Font
            from openpyxl.utils import get_column_letter
            from openpyxl.utils.cell import range_boundaries

            ws = self._openpyxl_select_sheet(session.workbook, target_sheet)
            min_col, min_row, max_col, max_row = range_boundaries(target)
            applied: List[str] = []
            is_bold = "bold" in spec_lower or not format_spec
            is_italic = "italic" in spec_lower
            size_match = re.search(r"size\s*=?\s*(\d+)", spec_lower)
            font_size = int(size_match.group(1)) if size_match else None
            if is_bold:
                applied.append("bold")
            if is_italic:
                applied.append("italic")
            if font_size is not None:
                applied.append(f"size={font_size}")
            font_obj = Font(bold=is_bold, italic=is_italic, size=font_size)
            for r in range(min_row, max_row + 1):
                for c in range(min_col, max_col + 1):
                    ws.cell(row=r, column=c).font = font_obj
            for c in range(min_col, max_col + 1):
                col_letter = get_column_letter(c)
                max_len = max(
                    (len(str(ws.cell(row=r, column=c).value or "")) for r in range(1, ws.max_row + 1)),
                    default=10,
                )
                ws.column_dimensions[col_letter].width = max(max_len + 4, 12)
            applied.append("autofit")
            return {
                "session_id": session_id,
                "sheet": ws.title,
                "range": target,
                "applied": applied,
            }

        def _op() -> Dict[str, Any]:
            ws = self._select_sheet(session.workbook, target_sheet)
            rng = ws.Range(target)
            applied: List[str] = []
            if "bold" in spec_lower or not format_spec:
                rng.Font.Bold = True
                applied.append("bold")
            if "italic" in spec_lower:
                rng.Font.Italic = True
                applied.append("italic")
            size_match = re.search(r"size\s*=?\s*(\d+)", spec_lower)
            if size_match:
                rng.Font.Size = int(size_match.group(1))
                applied.append(f"size={size_match.group(1)}")
            rng.EntireColumn.AutoFit()
            applied.append("autofit")
            return {
                "session_id": session_id,
                "sheet": ws.Name,
                "range": target,
                "applied": applied,
            }

        return self._get_worker().submit(_op, timeout_seconds=self._timeout)

    def shutdown(self) -> None:
        """Close all managed Excel sessions and stop the STA COM worker thread."""
        with self._lock:
            session_ids = list(self._sessions.keys())
        for sid in session_ids:
            try:
                self.close_session(sid)
            except Exception as exc:
                logger.warning("Error closing Excel session %s: %s", sid, exc)
        with self._lock:
            worker = self._worker
            self._worker = None
        if worker is not None:
            worker.shutdown()


_excel_engine_instance: Optional[ExcelAutomationEngine] = None
_excel_engine_lock = threading.Lock()


def get_excel_engine() -> ExcelAutomationEngine:
    """Return singleton ExcelAutomationEngine configured from Settings."""
    global _excel_engine_instance
    with _excel_engine_lock:
        if _excel_engine_instance is None:
            from app.core.config import get_settings

            settings = get_settings()
            roots = [Path(r) for r in settings.excel_allowed_roots]
            for root in roots:
                root.mkdir(parents=True, exist_ok=True)
            _excel_engine_instance = ExcelAutomationEngine(
                allowed_roots=roots,
                visible=settings.excel_visible,
                step_timeout_seconds=settings.excel_step_timeout_seconds,
            )
        return _excel_engine_instance
