from __future__ import annotations

import copy
import csv
from datetime import datetime, timezone
import logging
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Literal, Optional
import uuid

from openpyxl.utils import get_column_letter
from sqlalchemy.orm import Session

from app.core.config import get_user_documents_dir
from app.models.execution_log import ExecutionLog
from app.models.task import Task, TaskExecutionStep
from app.schemas.extraction import StructuredExtractionResult
from app.schemas.plan import TaskExecutionPlan
from app.services.cross_website import (
    extract_retail_urls_from_prompt,
    validate_cross_website_urls,
)
from app.services.dom_intelligence import parse_price_and_currency
from app.services.excel_engine import ExcelEngineError

logger = logging.getLogger("zoperator.continuation")

ContinuationRoutingMode = Literal[
    "export_excel",
    "export_csv",
    "export_pdf",
    "filter_reuse",
    "summarize_reuse",
    "compare_reuse",
    "resume_unfinished",
    "additional_search",
    "needs_input",
]

_EXCEL_EXPORT_RE = re.compile(
    r"\b(?:excel|xlsx|spreadsheet|workbook)\b",
    re.IGNORECASE,
)
_NEGATED_EXCEL_RE = re.compile(
    r"\b(?:do\s+not|don't|dont|no|never|without)\s+(?:export\s+(?:to\s+)?|create\s+|save\s+)?(?:an?\s+)?(?:excel|xlsx|spreadsheet|workbook)\b",
    re.IGNORECASE,
)
_CSV_EXPORT_RE = re.compile(r"\bcsv\b", re.IGNORECASE)
_NEGATED_CSV_RE = re.compile(
    r"\b(?:do\s+not|don't|dont|no|never|without)\s+(?:export\s+(?:to\s+)?|create\s+|save\s+)?csv\b",
    re.IGNORECASE,
)
_PDF_EXPORT_RE = re.compile(r"\bpdf\b", re.IGNORECASE)
_NEGATED_PDF_RE = re.compile(
    r"\b(?:do\s+not|don't|dont|no|never|without)\s+(?:export\s+(?:to\s+)?|create\s+|save\s+)?pdf\b",
    re.IGNORECASE,
)
_RESUME_RE = re.compile(
    r"\b(?:resume|retry|unfinished|remaining|continue\s+(?:from|unfinished|remaining|failed|the\s+previous|previous)|finish\s+remaining)\b",
    re.IGNORECASE,
)
_SUMMARIZE_RE = re.compile(r"\b(?:summarize|summary|overview|key\s+points?)\b", re.IGNORECASE)
_COMPARE_RE = re.compile(r"\b(?:compare|comparison|difference|versus|vs\.?)\b", re.IGNORECASE)
_FILTER_RE = re.compile(
    r"\b(?:filter|under|below|less\s+than|above|over|greater\s+than|cheapest|lowest|highest|sort|rank|only|in\s+stock|top\s+\d+)\b",
    re.IGNORECASE,
)
_ADDITIONAL_SEARCH_RE = re.compile(
    r"\b(?:also\s+check|also\s+search|add\s+website|compare\s+on|search\s+for|check\s+on|extract\s+from)\b",
    re.IGNORECASE,
)
_FRESH_OR_NO_REUSE_RE = re.compile(
    r"\b(?:"
    r"fresh\s+(?:cross[- ]website\s+)?(?:task|comparison|search|run)"
    r"|(?:do\s+not|don't|dont|never|no)\s+(?:reuse|use)\s+(?:of\s+)?(?:old|previous|prior|existing)\s+(?:task|results?|data|comparison)"
    r"|reuse\s+of\s+previous\s+task"
    r")\b",
    re.IGNORECASE,
)
_NORMAL_CONTINUATION_RE = re.compile(
    r"(?:"
    r"\b(?:from|of|using|use)\s+(?:the\s+)?(?:previous|last|latest|earlier|prior|existing)\s+(?:task|results?|comparison|workflow|data|records?|extraction)\b"
    r"|\bpreviously\s+extracted\b"
    r"|\bcontinue\s+(?:the\s+)?(?:previous|last|latest|earlier)\s+(?:task|workflow|comparison)\b"
    r"|\bexport\s+(?:the\s+)?(?:latest|previous|last)\s+(?:task|results?|comparison|data)\b"
    r")",
    re.IGNORECASE,
)


def _flatten_parent_records(task: Task) -> List[Dict[str, Any]]:
    """Extract normalized flat dict records from a task's persisted results without inventing data."""
    sr = task.structured_results_json
    if isinstance(sr, dict) and isinstance(sr.get("cross_website_report"), dict):
        rep = sr["cross_website_report"]
        flat: List[Dict[str, Any]] = []
        task_ts = task.completed_at.isoformat() if task.completed_at else None
        for site in rep.get("site_results") or []:
            if not isinstance(site, dict):
                continue
            site_label = str(site.get("website_label") or "").strip()
            site_url = str(site.get("website_url") or "").strip() or None
            for rec in site.get("records") or []:
                if not isinstance(rec, dict):
                    continue
                norm = rec.get("normalized_values") or {}
                orig = rec.get("original_values") or {}
                specs = (
                    norm.get("key_specifications")
                    or orig.get("key_specifications")
                    or norm.get("specifications")
                    or orig.get("specifications")
                )
                item: Dict[str, Any] = {
                    "website": site_label or rec.get("website_label"),
                    "title": norm.get("title") or orig.get("title"),
                    "price": norm.get("price") if norm.get("price") is not None else orig.get("price"),
                    "mrp": norm.get("mrp") if norm.get("mrp") is not None else orig.get("mrp"),
                    "rating": norm.get("rating") if norm.get("rating") is not None else orig.get("rating"),
                    "review_count": (
                        norm.get("review_count")
                        if norm.get("review_count") is not None
                        else orig.get("review_count")
                    ),
                    "availability": (
                        norm.get("availability")
                        if norm.get("availability") is not None
                        else orig.get("availability")
                    ),
                    "key_specifications": specs,
                    "url": rec.get("record_url") or norm.get("url") or orig.get("url"),
                    "source_website": site_url or rec.get("source_url"),
                    "extraction_timestamp": rec.get("timestamp") or site.get("timestamp") or task_ts,
                }
                for k, v in norm.items():
                    if k not in item and v is not None:
                        item[k] = v
                flat.append(item)
        if flat:
            return flat

    if isinstance(task.extracted_data_json, list) and task.extracted_data_json:
        out: List[Dict[str, Any]] = []
        for rec in task.extracted_data_json:
            if isinstance(rec, dict):
                norm = rec.get("normalized_values")
                if isinstance(norm, dict):
                    merged = dict(norm)
                    if rec.get("website_label") and "website" not in merged:
                        merged["website"] = rec.get("website_label")
                    if rec.get("record_url") and not merged.get("url"):
                        merged["url"] = rec.get("record_url")
                    out.append(merged)
                else:
                    out.append(dict(rec))
            elif str(rec).strip():
                out.append({"value": str(rec).strip()})
        if out:
            return out

    if isinstance(sr, dict) and isinstance(sr.get("records"), list) and sr["records"]:
        return [dict(r) if isinstance(r, dict) else {"value": r} for r in sr["records"]]

    return []


def _collect_source_urls(task: Task) -> List[str]:
    urls: List[str] = []
    seen = set()

    def _add(u: Any) -> None:
        s = str(u or "").strip()
        if s.lower().startswith(("http://", "https://")) and s not in seen:
            seen.add(s)
            urls.append(s)

    sr = task.structured_results_json
    if isinstance(sr, dict) and isinstance(sr.get("cross_website_report"), dict):
        for u in sr["cross_website_report"].get("urls") or []:
            _add(u)
    _add(task.target_url)
    if isinstance(task.plan_json, dict):
        for step in task.plan_json.get("ordered_steps") or []:
            if isinstance(step, dict) and step.get("action_type") == "navigate":
                _add(step.get("target_description"))
    return urls


def build_parent_task_context(db: Session, source_task: Task) -> Dict[str, Any]:
    """
    Reconstruct persistent execution context from source_task and its ancestor
    continuation lineage (up to 5 hops).
    """
    lineage_ids: List[str] = []
    records: List[Dict[str, Any]] = []
    source_urls: List[str] = []
    seen_urls = set()

    cursor: Optional[Task] = source_task
    hops = 0
    while cursor is not None and hops < 5:
        lineage_ids.append(cursor.id)
        if not records:
            records = _flatten_parent_records(cursor)
        for u in _collect_source_urls(cursor):
            if u not in seen_urls:
                seen_urls.add(u)
                source_urls.append(u)
        if cursor.parent_task_id:
            cursor = db.get(Task, cursor.parent_task_id)
        else:
            cursor = None
        hops += 1

    unfinished_steps: List[int] = []
    for st in sorted(source_task.steps or [], key=lambda s: s.step_index):
        if st.status in ("pending", "failed", "awaiting_approval"):
            unfinished_steps.append(st.step_index)

    return {
        "parent_task_id": source_task.id,
        "parent_prompt": source_task.prompt,
        "parent_mode": source_task.mode,
        "parent_status": source_task.status,
        "workflow_id": source_task.workflow_id,
        "lineage_ids": lineage_ids,
        "records": records,
        "source_urls": source_urls,
        "verifications": list(source_task.verifications_json or []),
        "unfinished_steps": unfinished_steps,
    }


def classify_continuation_command(
    command: str,
    context: Dict[str, Any],
) -> ContinuationRoutingMode:
    """Classify a continuation instruction into a deterministic execution mode."""
    cmd = (command or "").strip()
    has_records = bool(context.get("records"))
    new_retail_urls = extract_retail_urls_from_prompt(cmd)

    if _EXCEL_EXPORT_RE.search(cmd) and not _NEGATED_EXCEL_RE.search(cmd):
        return "export_excel" if has_records else "needs_input"

    if _CSV_EXPORT_RE.search(cmd) and not _NEGATED_CSV_RE.search(cmd):
        return "export_csv" if has_records else "needs_input"

    if _PDF_EXPORT_RE.search(cmd) and not _NEGATED_PDF_RE.search(cmd):
        return "export_pdf" if has_records else "needs_input"

    if new_retail_urls or _ADDITIONAL_SEARCH_RE.search(cmd):
        return "additional_search"

    if _RESUME_RE.search(cmd) and context.get("unfinished_steps"):
        return "resume_unfinished"

    if _SUMMARIZE_RE.search(cmd):
        return "summarize_reuse" if has_records else "needs_input"

    if _COMPARE_RE.search(cmd):
        return "compare_reuse" if has_records else "needs_input"

    if _FILTER_RE.search(cmd):
        return "filter_reuse" if has_records else "needs_input"

    if context.get("unfinished_steps") and context.get("parent_status") in ("failed", "partial_success", "paused"):
        return "resume_unfinished"

    if has_records:
        return "filter_reuse"

    return "needs_input"


def detect_normal_task_continuation_intent(prompt: str) -> bool:
    """Return True when a normal task prompt explicitly asks to continue or reuse previous task results."""
    cleaned = (prompt or "").strip()
    if not cleaned:
        return False
    if _FRESH_OR_NO_REUSE_RE.search(cleaned):
        return False
    retail_urls = extract_retail_urls_from_prompt(cleaned)
    if len(retail_urls) >= 2:
        return False
    if retail_urls and not _NORMAL_CONTINUATION_RE.search(cleaned):
        return False
    return bool(_NORMAL_CONTINUATION_RE.search(cleaned))


def find_candidate_parent_tasks(
    db: Session,
    prompt: str,
    exclude_task_id: Optional[str] = None,
) -> tuple[Optional[Task], List[Task]]:
    """
    Find the most relevant previous completed/partial/paused task(s) for a continuation prompt.
    Returns (selected_task, candidates). If multiple candidates tie without 'latest'/'last',
    returns (None, top_candidates) so the caller can ask the user to choose.
    """
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    stmt = (
        select(Task)
        .options(selectinload(Task.steps))
        .where(Task.status.in_(("completed", "partial_success", "paused", "failed")))
        .order_by(Task.created_at.desc(), Task.id.desc())
        .limit(30)
    )
    rows = list(db.scalars(stmt).all())
    candidates: List[Task] = []
    for t in rows:
        if exclude_task_id and t.id == exclude_task_id:
            continue
        has_recs = bool(_flatten_parent_records(t))
        has_unfinished = any(
            st.status in ("pending", "failed", "awaiting_approval")
            for st in (t.steps or [])
        )
        if has_recs or (_RESUME_RE.search(prompt) and has_unfinished and t.plan_json):
            candidates.append(t)

    if not candidates:
        return None, []
    if len(candidates) == 1:
        return candidates[0], candidates

    low = prompt.lower()
    explicit_latest = bool(
        re.search(r"\b(?:latest|last|most\s+recent)\b", low)
    )
    prompt_tokens = {
        tok
        for tok in re.findall(r"[a-z0-9]{3,}", low)
        if tok
        not in {
            "the", "and", "for", "from", "with", "create", "export", "excel",
            "xlsx", "csv", "pdf", "report", "task", "tasks", "previous",
            "latest", "last", "results", "result", "data", "continue",
            "workflow", "use", "previously", "extracted", "into", "file",
        }
    }

    scored: List[tuple[int, Task]] = []
    for idx, t in enumerate(candidates):
        score = 0
        t_low = (t.prompt or "").lower()
        if "comparison" in low or "compare" in low:
            if t.mode == "cross_website" or "compare" in t_low:
                score += 5
        for tok in prompt_tokens:
            if tok in t_low:
                score += 3
        if t.status in ("completed", "partial_success"):
            score += 1
        scored.append((score, t))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    top_score = scored[0][0]
    top_matches = [t for s, t in scored if s == top_score]

    if explicit_latest or len(top_matches) == 1:
        return scored[0][1], candidates

    # Multiple candidates tied at the top score and user did not specify "latest"/"last"
    return None, top_matches


def _extract_output_filename(command: str, default_ext: str) -> str:
    m = re.search(rf"([A-Za-z0-9_\-]+\.{default_ext})\b", command, re.IGNORECASE)
    if m:
        return m.group(1)
    return f"Task_Continuation_{uuid.uuid4().hex[:8]}.{default_ext}"


def _filter_records_from_command(
    records: List[Dict[str, Any]],
    command: str,
) -> List[Dict[str, Any]]:
    """Apply deterministic filtering/sorting on inherited records."""
    filtered = [dict(r) for r in records]
    low = command.lower()

    # Price threshold: under / below / less than X
    under_m = re.search(
        r"\b(?:under|below|less\s+than|<=?)\s*(?:₹|rs\.?|\$|€)?\s*([0-9,]+(?:\.\d+)?)",
        low,
    )
    if under_m:
        limit = float(under_m.group(1).replace(",", ""))
        kept: List[Dict[str, Any]] = []
        for r in filtered:
            num_s, _ = parse_price_and_currency(str(r.get("price") or ""))
            if num_s and float(num_s) <= limit:
                kept.append(r)
        filtered = kept

    # Price threshold: above / over / greater than X
    over_m = re.search(
        r"\b(?:above|over|greater\s+than|more\s+than|>=?)\s*(?:₹|rs\.?|\$|€)?\s*([0-9,]+(?:\.\d+)?)",
        low,
    )
    if over_m:
        floor = float(over_m.group(1).replace(",", ""))
        kept = []
        for r in filtered:
            num_s, _ = parse_price_and_currency(str(r.get("price") or ""))
            if num_s and float(num_s) >= floor:
                kept.append(r)
        filtered = kept

    if "in stock" in low or "in-stock" in low or "available" in low:
        filtered = [
            r
            for r in filtered
            if "in stock" in str(r.get("availability") or "").lower()
            or (r.get("availability") is None and r.get("price") is not None)
        ]

    if any(k in low for k in ("cheapest", "lowest", "sort by price")):
        def _price_key(rec: Dict[str, Any]) -> float:
            num_s, _ = parse_price_and_currency(str(rec.get("price") or ""))
            return float(num_s) if num_s else float("inf")

        filtered.sort(key=_price_key)
        if "cheapest" in low or "lowest" in low:
            with_prices = [r for r in filtered if parse_price_and_currency(str(r.get("price") or ""))[0]]
            if with_prices:
                filtered = [with_prices[0]]

    top_m = re.search(r"\btop\s+(\d+)\b", low)
    if top_m:
        filtered = filtered[: max(1, int(top_m.group(1)))]

    return filtered


def _build_excel_table(records: List[Dict[str, Any]]) -> tuple[List[str], List[List[Any]]]:
    """Build headers and rows for Excel export; uses standardized comparison columns when product records exist."""
    is_comparison = any(
        (r.get("website") or r.get("retailer"))
        and any(r.get(k) is not None for k in ("title", "price", "mrp", "url"))
        for r in records
    )
    if is_comparison:
        headers = [
            "Retailer",
            "Product Name",
            "Selling Price",
            "MRP",
            "Rating",
            "Review Count",
            "Availability",
            "Key Specifications",
            "Product URL",
            "Source Website",
            "Extraction Timestamp",
        ]
        seen_retailers = set()
        rows: List[List[Any]] = [headers]
        for r in records:
            retailer = str(r.get("website") or r.get("retailer") or "").strip()
            key = retailer.lower()
            if key and key in seen_retailers:
                continue
            if key:
                seen_retailers.add(key)

            def _cell(val: Any) -> Any:
                return "" if val is None else val

            rows.append([
                _cell(retailer or None),
                _cell(r.get("title") or r.get("product_name")),
                _cell(r.get("price") or r.get("selling_price")),
                _cell(r.get("mrp")),
                _cell(r.get("rating")),
                _cell(r.get("review_count")),
                _cell(r.get("availability")),
                _cell(r.get("key_specifications") or r.get("specifications")),
                _cell(r.get("url") or r.get("product_url")),
                _cell(r.get("source_website") or r.get("source_url")),
                _cell(r.get("extraction_timestamp") or r.get("timestamp")),
            ])
        return headers, rows

    headers = list(records[0].keys())
    for r in records[1:]:
        for k in r.keys():
            if k not in headers:
                headers.append(k)
    rows = [headers] + [
        [("" if r.get(h) is None else r.get(h)) for h in headers]
        for r in records
    ]
    return headers, rows


def _resolve_safe_export_path(
    excel_engine: Any,
    filename: str,
    *,
    default_ext: str,
    allowed_extensions: List[str],
) -> Path:
    if hasattr(excel_engine, "resolve_export_path"):
        return excel_engine.resolve_export_path(
            filename,
            default_ext=default_ext,
            allowed_extensions=allowed_extensions,
            must_exist=False,
        )
    docs_dir = get_user_documents_dir()
    docs_dir.mkdir(parents=True, exist_ok=True)
    return (docs_dir / Path(filename).name).resolve()


async def execute_task_continuation(
    *,
    db: Session,
    orchestrator: Any,
    source_task: Task,
    new_task: Task,
    context: Dict[str, Any],
    routing_mode: ContinuationRoutingMode,
) -> Task:
    """Execute a continued task reusing persisted parent context without repeating unnecessary steps."""
    started_perf = time.perf_counter()
    now_iso = datetime.now(timezone.utc).isoformat()
    records: List[Dict[str, Any]] = list(context.get("records") or [])

    if routing_mode == "needs_input":
        msg = (
            f"Cannot continue '{new_task.prompt}' from task '{source_task.id}' because no "
            "extracted records or actionable context were found. Please provide a target URL, "
            "additional websites, or re-run extraction first."
        )
        new_task.status = "paused"
        new_task.error_message = msg
        new_task.completed_at = datetime.now(timezone.utc)
        new_task.duration_ms = int((time.perf_counter() - started_perf) * 1000)
        db.add(
            ExecutionLog(
                task_id=new_task.id,
                level="WARNING",
                source="continuation",
                message=msg,
                metadata_json={"parent_task_id": source_task.id, "routing_mode": routing_mode},
            )
        )
        db.commit()
        db.refresh(new_task)
        return new_task

    if routing_mode == "export_excel":
        new_task.status = "running"
        new_task.started_at = datetime.now(timezone.utc)
        db.commit()

        filename = _extract_output_filename(new_task.prompt, "xlsx")
        headers, rows = _build_excel_table(records)
        end_col = get_column_letter(len(headers))
        range_spec = f"A1:{end_col}{len(rows)}"

        excel_engine = orchestrator.excel_engine
        excel_sid: Optional[str] = None
        saved_path: Optional[Path] = None
        try:
            target_path = _resolve_safe_export_path(
                excel_engine,
                filename,
                default_ext=".xlsx",
                allowed_extensions=[".xlsx", ".xlsm", ".xls"],
            )
            excel_sid = excel_engine.create_workbook("Results")
            excel_engine.write_cells(excel_sid, f"Results!{range_spec}", rows)
            if hasattr(excel_engine, "format_cells"):
                try:
                    excel_engine.format_cells(
                        excel_sid, f"Results!A1:{end_col}1", "bold=true,autofit=true"
                    )
                except Exception as fmt_exc:
                    logger.warning("Optional Excel header formatting skipped: %s", fmt_exc)
            saved_path = excel_engine.save_workbook(excel_sid, target_path)
        except Exception as exc:
            msg = f"Excel export continuation failed: {exc}"
            new_task.status = "failed"
            new_task.error_message = msg
            new_task.completed_at = datetime.now(timezone.utc)
            new_task.duration_ms = int((time.perf_counter() - started_perf) * 1000)
            db.add(
                TaskExecutionStep(
                    task_id=new_task.id,
                    step_index=1,
                    action="excel_export",
                    target=filename,
                    status="failed",
                    duration_ms=new_task.duration_ms,
                    note=msg,
                )
            )
            db.add(
                ExecutionLog(
                    task_id=new_task.id,
                    level="ERROR",
                    source="continuation",
                    message=msg,
                )
            )
            db.commit()
            db.refresh(new_task)
            return new_task
        finally:
            if excel_sid:
                try:
                    excel_engine.close_session(excel_sid)
                except Exception:
                    pass

        try:
            expected_cells: Dict[str, Any] = {}
            for r_idx, row in enumerate(rows, start=1):
                for c_idx, val in enumerate(row, start=1):
                    expected_cells[f"Results!{get_column_letter(c_idx)}{r_idx}"] = val
            ver = excel_engine.verify_saved_values(
                saved_path,
                expected_cells=expected_cells,
                sheet_name="Results",
            )
            if not ver.verified:
                raise ExcelEngineError(
                    f"Workbook verification failed: {ver.mismatches[:3] or 'mismatch'}"
                )
        except Exception as exc:
            msg = f"Excel export verification failed: {exc}"
            new_task.status = "failed"
            new_task.error_message = msg
            new_task.completed_at = datetime.now(timezone.utc)
            new_task.duration_ms = int((time.perf_counter() - started_perf) * 1000)
            db.add(
                TaskExecutionStep(
                    task_id=new_task.id,
                    step_index=1,
                    action="excel_export",
                    target=str(saved_path or filename),
                    status="failed",
                    duration_ms=new_task.duration_ms,
                    note=msg,
                )
            )
            db.add(
                ExecutionLog(
                    task_id=new_task.id,
                    level="ERROR",
                    source="continuation",
                    message=msg,
                    metadata_json={"saved_path": str(saved_path) if saved_path else None},
                )
            )
            db.commit()
            db.refresh(new_task)
            return new_task

        from app.services.generated_files import persist_generated_excel

        try:
            gen_file = persist_generated_excel(db, new_task, saved_path)
        except Exception as exc:
            msg = f"Failed to persist exported Excel workbook: {exc}"
            new_task.status = "failed"
            new_task.error_message = msg
            new_task.completed_at = datetime.now(timezone.utc)
            new_task.duration_ms = int((time.perf_counter() - started_perf) * 1000)
            db.add(
                TaskExecutionStep(
                    task_id=new_task.id,
                    step_index=1,
                    action="excel_export",
                    target=filename,
                    status="failed",
                    duration_ms=new_task.duration_ms,
                    note=msg,
                )
            )
            db.commit()
            db.refresh(new_task)
            return new_task

        data_row_count = max(0, len(rows) - 1)
        dur = int((time.perf_counter() - started_perf) * 1000)
        is_supabase = gen_file is not None and gen_file.storage_status == "stored_supabase"
        display_target = saved_path.name if is_supabase else str(saved_path)
        new_task.status = "completed"
        new_task.target_url = display_target
        new_task.completed_at = datetime.now(timezone.utc)
        new_task.duration_ms = dur
        new_task.extracted_data_json = copy.deepcopy(records)
        structured_payload = StructuredExtractionResult(
            type="generic",
            records=[
                {
                    "file_path": display_target,
                    "rows_written": data_row_count,
                    "source_task_id": source_task.id,
                    "routing_mode": routing_mode,
                }
            ],
            total_extracted=data_row_count,
        ).model_dump(mode="json")
        if gen_file is not None:
            structured_payload["generated_file"] = {
                "id": gen_file.id,
                "originalFilename": gen_file.original_filename,
                "fileType": gen_file.file_type,
                "sizeBytes": gen_file.size_bytes,
                "storageStatus": gen_file.storage_status,
                "createdAt": gen_file.created_at.isoformat(),
            }
        new_task.structured_results_json = structured_payload
        new_task.verifications_json = [
            {
                "id": f"ver-{uuid.uuid4().hex[:8]}",
                "label": f"Exported {data_row_count} record(s) to {saved_path.name}",
                "type": "assertion",
                "status": "passed",
                "detail": (
                    f"Verified {len(rows)} row(s) in {saved_path.name} (saved to Generated Files)"
                    if is_supabase
                    else f"Verified {len(rows)} row(s) in {saved_path}"
                ),
                "confidence": 1.0,
                "timestamp": now_iso,
            }
        ]
        db.add(
            TaskExecutionStep(
                task_id=new_task.id,
                step_index=1,
                action="excel_export",
                target=str(saved_path),
                status="completed",
                duration_ms=dur,
                note=f"Exported {data_row_count} inherited record(s) to '{saved_path}' without re-running browser extraction.",
            )
        )
        db.add(
            ExecutionLog(
                task_id=new_task.id,
                level="INFO",
                source="continuation",
                message=f"Exported {data_row_count} record(s) from '{source_task.id}' to '{saved_path}'.",
                metadata_json={
                    "saved_path": str(saved_path),
                    "record_count": data_row_count,
                    "parent_task_id": source_task.id,
                    "routing_mode": routing_mode,
                },
            )
        )
        db.commit()
        db.refresh(new_task)
        return new_task

    if routing_mode == "export_csv":
        new_task.status = "running"
        new_task.started_at = datetime.now(timezone.utc)
        filename = _extract_output_filename(new_task.prompt, "csv")
        out_path = _resolve_safe_export_path(
            orchestrator.excel_engine,
            filename,
            default_ext=".csv",
            allowed_extensions=[".csv"],
        )

        headers = list(records[0].keys())
        for r in records[1:]:
            for k in r.keys():
                if k not in headers:
                    headers.append(k)
        with out_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=headers, extrasaction="ignore")
            writer.writeheader()
            for r in records:
                writer.writerow({h: ("" if r.get(h) is None else r.get(h)) for h in headers})

        dur = int((time.perf_counter() - started_perf) * 1000)
        new_task.status = "completed"
        new_task.target_url = str(out_path)
        new_task.completed_at = datetime.now(timezone.utc)
        new_task.duration_ms = dur
        new_task.extracted_data_json = copy.deepcopy(records)
        new_task.structured_results_json = StructuredExtractionResult(
            type="generic",
            records=[
                {
                    "file_path": str(out_path),
                    "rows_written": len(records),
                    "source_task_id": source_task.id,
                    "routing_mode": routing_mode,
                }
            ],
            total_extracted=len(records),
        ).model_dump(mode="json")
        new_task.verifications_json = [
            {
                "id": f"ver-{uuid.uuid4().hex[:8]}",
                "label": f"Exported {len(records)} record(s) to {out_path.name}",
                "type": "assertion",
                "status": "passed",
                "detail": f"CSV saved at {out_path}",
                "confidence": 1.0,
                "timestamp": now_iso,
            }
        ]
        db.add(
            TaskExecutionStep(
                task_id=new_task.id,
                step_index=1,
                action="csv_export",
                target=str(out_path),
                status="completed",
                duration_ms=dur,
                note=f"Exported {len(records)} inherited records to CSV at '{out_path}'.",
            )
        )
        db.add(
            ExecutionLog(
                task_id=new_task.id,
                level="INFO",
                source="continuation",
                message=f"Exported {len(records)} record(s) from '{source_task.id}' to '{out_path}'.",
                metadata_json={"saved_path": str(out_path), "record_count": len(records)},
            )
        )
        db.commit()
        db.refresh(new_task)
        return new_task

    if routing_mode == "export_pdf":
        new_task.status = "running"
        new_task.started_at = datetime.now(timezone.utc)
        filename = _extract_output_filename(new_task.prompt, "pdf")
        out_path = _resolve_safe_export_path(
            orchestrator.excel_engine,
            filename,
            default_ext=".pdf",
            allowed_extensions=[".pdf"],
        )
        try:
            import fitz  # PyMuPDF

            doc = fitz.open()
            page = doc.new_page()
            lines = [
                f"Z-Operator Task Report ({new_task.id})",
                f"Source Task: {source_task.id}",
                f"Objective: {source_task.prompt}",
                "",
            ]
            for idx, rec in enumerate(records, start=1):
                summary_parts = [f"{k}: {v}" for k, v in rec.items() if v is not None and v != ""]
                lines.append(f"{idx}. " + " | ".join(summary_parts))
            y = 50
            for line in lines:
                if y > 780:
                    page = doc.new_page()
                    y = 50
                page.insert_text((40, y), line[:110], fontsize=10)
                y += 16
            doc.save(str(out_path))
            doc.close()
            if not out_path.is_file() or out_path.stat().st_size == 0:
                raise RuntimeError(f"Saved PDF missing or empty: {out_path}")
        except Exception as exc:
            msg = f"PDF export continuation failed: {exc}"
            new_task.status = "failed"
            new_task.error_message = msg
            new_task.completed_at = datetime.now(timezone.utc)
            new_task.duration_ms = int((time.perf_counter() - started_perf) * 1000)
            db.commit()
            db.refresh(new_task)
            return new_task

        dur = int((time.perf_counter() - started_perf) * 1000)
        new_task.status = "completed"
        new_task.target_url = str(out_path)
        new_task.completed_at = datetime.now(timezone.utc)
        new_task.duration_ms = dur
        new_task.extracted_data_json = copy.deepcopy(records)
        new_task.structured_results_json = StructuredExtractionResult(
            type="generic",
            records=[{"file_path": str(out_path), "rows_written": len(records), "source_task_id": source_task.id}],
            total_extracted=len(records),
        ).model_dump(mode="json")
        new_task.verifications_json = [
            {
                "id": f"ver-{uuid.uuid4().hex[:8]}",
                "label": f"Exported {len(records)} record(s) to {out_path.name}",
                "type": "assertion",
                "status": "passed",
                "detail": f"PDF saved at {out_path}",
                "confidence": 1.0,
                "timestamp": now_iso,
            }
        ]
        db.add(
            TaskExecutionStep(
                task_id=new_task.id,
                step_index=1,
                action="pdf_export",
                target=str(out_path),
                status="completed",
                duration_ms=dur,
                note=f"Exported {len(records)} inherited records to PDF.",
            )
        )
        db.commit()
        db.refresh(new_task)
        return new_task

    if routing_mode in ("summarize_reuse", "compare_reuse"):
        dur = int((time.perf_counter() - started_perf) * 1000)
        new_task.status = "completed"
        new_task.started_at = datetime.now(timezone.utc)
        new_task.completed_at = datetime.now(timezone.utc)
        new_task.duration_ms = dur
        new_task.extracted_data_json = copy.deepcopy(records)
        rec_type = "product" if any(r.get("price") is not None for r in records) else "generic"
        new_task.structured_results_json = StructuredExtractionResult(
            type=rec_type,
            records=copy.deepcopy(records),
            total_extracted=len(records),
        ).model_dump(mode="json")
        action_name = "summarize_results" if routing_mode == "summarize_reuse" else "compare_results"
        new_task.verifications_json = [
            {
                "id": f"ver-{uuid.uuid4().hex[:8]}",
                "label": f"Reused {len(records)} record(s) for {action_name}",
                "type": "assertion",
                "status": "passed",
                "detail": f"Reused parent task '{source_task.id}' context without re-running browser extraction.",
                "confidence": 1.0,
                "timestamp": now_iso,
            }
        ]
        db.add(
            TaskExecutionStep(
                task_id=new_task.id,
                step_index=1,
                action=action_name,
                target=source_task.id,
                status="completed",
                duration_ms=dur,
                note=f"Reused {len(records)} record(s) from parent task without browser navigation.",
            )
        )
        db.add(
            ExecutionLog(
                task_id=new_task.id,
                level="INFO",
                source="continuation",
                message=f"Executed {routing_mode} on {len(records)} record(s) from '{source_task.id}'.",
                metadata_json={"parent_task_id": source_task.id, "record_count": len(records)},
            )
        )
        db.commit()
        db.refresh(new_task)
        return new_task

    if routing_mode == "filter_reuse":
        filtered = _filter_records_from_command(records, new_task.prompt)
        dur = int((time.perf_counter() - started_perf) * 1000)
        new_task.status = "completed"
        new_task.started_at = datetime.now(timezone.utc)
        new_task.completed_at = datetime.now(timezone.utc)
        new_task.duration_ms = dur
        new_task.extracted_data_json = filtered
        rec_type = "product" if any(r.get("price") is not None for r in filtered) else "generic"
        new_task.structured_results_json = StructuredExtractionResult(
            type=rec_type,
            records=filtered,
            total_extracted=len(filtered),
            requested_count=None,
        ).model_dump(mode="json")
        new_task.verifications_json = [
            {
                "id": f"ver-{uuid.uuid4().hex[:8]}",
                "label": f"Filtered {len(filtered)} of {len(records)} inherited record(s)",
                "type": "assertion",
                "status": "passed",
                "detail": f"Reused parent task '{source_task.id}' context without re-running browser extraction.",
                "confidence": 1.0,
                "timestamp": now_iso,
            }
        ]
        db.add(
            TaskExecutionStep(
                task_id=new_task.id,
                step_index=1,
                action="filter_results",
                target=source_task.id,
                status="completed",
                duration_ms=dur,
                note=f"Filtered {len(records)} -> {len(filtered)} record(s) from parent context.",
            )
        )
        db.add(
            ExecutionLog(
                task_id=new_task.id,
                level="INFO",
                source="continuation",
                message=f"Reused and filtered {len(records)} -> {len(filtered)} records from '{source_task.id}'.",
                metadata_json={"parent_count": len(records), "filtered_count": len(filtered)},
            )
        )
        db.commit()
        db.refresh(new_task)
        return new_task

    if routing_mode == "resume_unfinished" and source_task.plan_json:
        validated_plan = TaskExecutionPlan.model_validate(source_task.plan_json)
        first_unfinished = min(context["unfinished_steps"])
        new_task.plan_json = copy.deepcopy(source_task.plan_json)
        for st in sorted(source_task.steps or [], key=lambda s: s.step_index):
            if st.step_index < first_unfinished and st.status == "completed":
                db.add(
                    TaskExecutionStep(
                        task_id=new_task.id,
                        step_index=st.step_index,
                        action=st.action,
                        target=st.target,
                        selector=st.selector,
                        status="completed",
                        duration_ms=st.duration_ms,
                        note=f"{st.note or 'Completed'} [Inherited from parent task]",
                    )
                )
        db.commit()
        return await orchestrator.run_task(
            db,
            new_task,
            approved_steps=None,
            start_from_step=first_unfinished,
        )

    # additional_search
    extra_urls = extract_retail_urls_from_prompt(new_task.prompt)
    combined_urls = list(context.get("source_urls") or [])
    for u in extra_urls:
        if u not in combined_urls:
            combined_urls.append(u)
    try:
        validated_urls = validate_cross_website_urls(combined_urls)
    except ValueError:
        validated_urls = []

    if len(validated_urls) >= 2:
        new_task.mode = "cross_website"
        objective = context.get("parent_prompt") or new_task.prompt
        from app.services.cross_website import extract_clean_comparison_subject

        clean_obj = extract_clean_comparison_subject(objective, urls=validated_urls)
        await orchestrator.run_cross_website_task(
            db=db,
            task=new_task,
            objective=clean_obj,
            urls=validated_urls,
        )
        db.refresh(new_task)
        return new_task

    return await orchestrator.run_task(db, new_task)
