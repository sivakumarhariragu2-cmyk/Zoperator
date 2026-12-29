from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
from typing import Any, Dict, Optional

from app.core.config import BACKEND_DIR

logger = logging.getLogger("zoperator.diagnostics")

DIAGNOSTICS_DIR = BACKEND_DIR / "workspace_diagnostics"

_TOKEN_RE = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9._-]+|"
    r"(?:gsk_|sk-|AIza|ghp_|xoxb-)[A-Za-z0-9_-]{8,}|"
    r"(?:session[-_]?id|csrf[-_]?token|auth[-_]?token|access[-_]?token|cookie)\s*[:=]\s*['\"]?[^'\"\s;&<>]+)",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PWD_INPUT_RE = re.compile(
    r'(<input[^>]*type=(?:["\']?password["\']?)[^>]*?)value=(?:["\'][^"\']*["\']|[^\s>]+)',
    re.IGNORECASE,
)
_SCRIPT_TAG_RE = re.compile(r"<script\b[^>]*>.*?</script>", re.IGNORECASE | re.DOTALL)


def redact_sensitive_text(raw: Optional[str], max_len: int = 120000) -> str:
    """Redact cookies, auth tokens, passwords, and emails before persisting diagnostics."""
    if not raw:
        return ""
    cleaned = _SCRIPT_TAG_RE.sub("<script>[REDACTED]</script>", raw)
    cleaned = _PWD_INPUT_RE.sub(r'\1value="[REDACTED]"', cleaned)
    cleaned = _TOKEN_RE.sub("[REDACTED_TOKEN]", cleaned)
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    if len(cleaned) > max_len:
        return cleaned[:max_len] + "\n<!-- TRUNCATED -->"
    return cleaned


def save_failure_diagnostics(
    *,
    engine: str,
    stage: str,
    task_id: Optional[str] = None,
    url: str = "",
    title: str = "",
    ready_state: str = "",
    total_cards: int = 0,
    visible_cards: int = 0,
    html: Optional[str] = None,
    screenshot_bytes: Optional[bytes] = None,
    screenshot_data_url: Optional[str] = None,
    timings_ms: Optional[Dict[str, Any]] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Persist redacted failure diagnostics (JSON, HTML, PNG) under backend/workspace_diagnostics."""
    DIAGNOSTICS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safe_task = re.sub(r"[^A-Za-z0-9_-]", "_", task_id or "adhoc")
    safe_engine = re.sub(r"[^A-Za-z0-9_-]", "_", engine)
    prefix = f"{ts}_{safe_task}_{safe_engine}"

    saved: Dict[str, str] = {}

    if html:
        html_path = DIAGNOSTICS_DIR / f"{prefix}.html"
        html_path.write_text(redact_sensitive_text(html), encoding="utf-8", errors="replace")
        saved["htmlPath"] = str(html_path)

    raw_png = screenshot_bytes
    if raw_png is None and screenshot_data_url and screenshot_data_url.startswith("data:image/"):
        try:
            _, b64_part = screenshot_data_url.split(",", 1)
            raw_png = base64.b64decode(b64_part)
        except Exception:
            raw_png = None

    if raw_png:
        png_path = DIAGNOSTICS_DIR / f"{prefix}.png"
        png_path.write_bytes(raw_png)
        saved["screenshotPath"] = str(png_path)

    meta = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "task_id": task_id,
        "engine": engine,
        "stage": stage,
        "url": redact_sensitive_text(url, max_len=2048),
        "title": redact_sensitive_text(title, max_len=512),
        "ready_state": ready_state,
        "total_cards": total_cards,
        "visible_cards": visible_cards,
        "timings_ms": timings_ms or {},
        "extra": extra or {},
        "files": saved,
    }
    json_path = DIAGNOSTICS_DIR / f"{prefix}.json"
    json_path.write_text(json.dumps(meta, indent=2, default=str), encoding="utf-8")
    saved["jsonPath"] = str(json_path)
    logger.info("Saved redacted failure diagnostics to %s", json_path)
    return saved
