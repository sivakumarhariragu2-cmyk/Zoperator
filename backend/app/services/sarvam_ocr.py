from __future__ import annotations

import asyncio
import io
import json
import logging
from pathlib import Path
import time
from typing import Any, Dict, List, Optional
import zipfile

from fastapi import status
import httpx

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError

logger = logging.getLogger("zoperator.documents.sarvam")

ALLOWED_SARVAM_CONTENT_TYPES = frozenset({"printed", "handwritten", "mixed"})


class SarvamOCRError(AppError):
    """Raised when Sarvam Document Intelligence OCR fails or is unavailable."""

    def __init__(
        self,
        message: str,
        status_code: int = status.HTTP_502_BAD_GATEWAY,
        configured: bool = True,
    ) -> None:
        self.configured = configured
        super().__init__(message=message, status_code=status_code)


class SarvamOCRService:
    """
    Async client for Sarvam AI Document Intelligence Parse API:
    Submit/upload -> poll job status -> retrieve JSON/ZIP results -> normalize
    into Z-Operator page/table/bounding-box structure.
    Never logs API keys or raw document contents.
    """

    def __init__(
        self,
        settings: Optional[Settings] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._external_client = http_client

    def is_configured(self) -> bool:
        return bool((self._settings.sarvam_api_key or "").strip())

    @staticmethod
    def normalize_language(ocr_lang: Optional[str]) -> str:
        low = (ocr_lang or "").strip().lower()
        if low in ("ta-in", "tam", "tamil"):
            return "ta-IN"
        if low in ("en-in", "eng", "english"):
            return "en-IN"
        # For mixed/auto Tamil + English, ta-IN handles Tamil + Latin script cleanly
        return "ta-IN"

    @staticmethod
    def normalize_content_type(content_type: Optional[str]) -> str:
        ct = (content_type or "mixed").strip().lower()
        if ct not in ALLOWED_SARVAM_CONTENT_TYPES:
            return "mixed"
        return ct

    def _headers(self) -> Dict[str, str]:
        return {"api-subscription-key": self._settings.sarvam_api_key.strip()}

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        files: Any = None,
        data: Any = None,
    ) -> httpx.Response:
        timeout = float(self._settings.sarvam_timeout_seconds)
        if self._external_client is not None:
            return await self._external_client.request(
                method,
                url,
                headers=headers,
                files=files,
                data=data,
                timeout=timeout,
            )
        async with httpx.AsyncClient(timeout=timeout) as client:
            return await client.request(
                method,
                url,
                headers=headers,
                files=files,
                data=data,
            )

    async def parse_document(
        self,
        file_path: str | Path,
        mime_type: Optional[str] = None,
        language: Optional[str] = None,
        content_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Run Sarvam Document AI Parse job and return normalized Z-Operator pages/tables."""
        if not self.is_configured():
            raise SarvamOCRError(
                "SARVAM_API_KEY is not configured.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                configured=False,
            )

        path = Path(file_path)
        if not path.is_file():
            raise SarvamOCRError(
                f"Document file missing for Sarvam OCR: {path.name}",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        base_url = self._settings.sarvam_doc_ai_base_url.rstrip("/")
        lang_code = self.normalize_language(language)
        ct_val = self.normalize_content_type(content_type)
        raw_bytes = path.read_bytes()
        inferred_mime = mime_type or (
            "application/pdf"
            if path.suffix.lower() == ".pdf"
            else f"image/{'jpeg' if path.suffix.lower() in ('.jpg', '.jpeg') else 'png'}"
        )

        # 1. Create & submit Parse job
        try:
            create_resp = await self._request(
                "POST",
                f"{base_url}/job/parse",
                headers=self._headers(),
                files={"file": (path.name, raw_bytes, inferred_mime)},
                data={
                    "language": lang_code,
                    "content_type": ct_val,
                    "output_format": "json",
                },
            )
        except httpx.TimeoutException as exc:
            raise SarvamOCRError("Sarvam OCR job submission timed out.") from exc
        except httpx.HTTPError as exc:
            raise SarvamOCRError(f"Sarvam OCR network error: {exc}") from exc

        if create_resp.status_code >= 400:
            raise SarvamOCRError(
                f"Sarvam OCR submission failed ({create_resp.status_code}): {create_resp.text[:250]}"
            )

        job_payload = create_resp.json()
        job_id = job_payload.get("job_id")
        if not job_id:
            raise SarvamOCRError("Sarvam OCR response missing job_id.")

        # 2. Poll job status until completed / failed / timeout
        deadline = time.monotonic() + float(self._settings.sarvam_timeout_seconds)
        poll_interval = max(float(self._settings.sarvam_poll_interval_seconds), 0.05)
        job_state = str(job_payload.get("job_state") or job_payload.get("status") or "").lower()

        while job_state not in ("completed", "failed"):
            if time.monotonic() >= deadline:
                raise SarvamOCRError("Sarvam OCR job timed out before completion.")
            await asyncio.sleep(poll_interval)
            try:
                st_resp = await self._request(
                    "GET",
                    f"{base_url}/job/{job_id}/status",
                    headers=self._headers(),
                )
            except httpx.HTTPError as exc:
                raise SarvamOCRError(f"Sarvam OCR status polling failed: {exc}") from exc
            if st_resp.status_code >= 400:
                raise SarvamOCRError(
                    f"Sarvam OCR status check failed ({st_resp.status_code})."
                )
            st_json = st_resp.json()
            job_state = str(st_json.get("job_state") or st_json.get("status") or "").lower()
            if job_state == "failed":
                err_detail = st_json.get("error") or st_json.get("message") or "Sarvam job failed"
                raise SarvamOCRError(f"Sarvam OCR job failed: {err_detail}")

        # 3. Retrieve results (supports JSON payload or ZIP archive containing JSON/MD)
        try:
            res_resp = await self._request(
                "GET",
                f"{base_url}/job/{job_id}/results",
                headers=self._headers(),
            )
        except httpx.HTTPError as exc:
            raise SarvamOCRError(f"Sarvam OCR result download failed: {exc}") from exc

        if res_resp.status_code >= 400:
            raise SarvamOCRError(
                f"Sarvam OCR result retrieval failed ({res_resp.status_code})."
            )

        raw_result = self._decode_sarvam_results(res_resp)
        return self._normalize_sarvam_payload(raw_result, lang_code=lang_code, content_type=ct_val)

    @staticmethod
    def _decode_sarvam_results(res_resp: httpx.Response) -> Dict[str, Any]:
        ctype = (res_resp.headers.get("content-type") or "").lower()
        body = res_resp.content
        if "zip" in ctype or body.startswith(b"PK\x03\x04"):
            with zipfile.ZipFile(io.BytesIO(body), "r") as zf:
                json_names = sorted(n for n in zf.namelist() if n.lower().endswith(".json"))
                if json_names:
                    parsed_pages: List[Dict[str, Any]] = []
                    for idx, name in enumerate(json_names, 1):
                        item = json.loads(zf.read(name).decode("utf-8"))
                        if isinstance(item, dict) and "pages" in item:
                            return item
                        parsed_pages.append({"page_number": idx, **item} if isinstance(item, dict) else {"page_number": idx, "text": str(item)})
                    return {"pages": parsed_pages}
                md_names = sorted(n for n in zf.namelist() if n.lower().endswith((".md", ".txt")))
                if md_names:
                    return {
                        "pages": [
                            {"page_number": i, "text": zf.read(n).decode("utf-8", errors="replace")}
                            for i, n in enumerate(md_names, 1)
                        ]
                    }
            raise SarvamOCRError("Sarvam OCR ZIP archive contained no readable JSON or text files.")

        try:
            data = res_resp.json()
            return data if isinstance(data, dict) else {"pages": [{"page_number": 1, "text": str(data)}]}
        except Exception as exc:
            raise SarvamOCRError(f"Invalid Sarvam OCR result payload: {exc}") from exc

    @staticmethod
    def _normalize_sarvam_payload(
        raw: Dict[str, Any],
        lang_code: str,
        content_type: str,
    ) -> Dict[str, Any]:
        raw_pages = raw.get("pages")
        if not isinstance(raw_pages, list) and isinstance(raw.get("documents"), list):
            collected_pages: List[Dict[str, Any]] = []
            for doc_item in raw["documents"]:
                if isinstance(doc_item, dict) and isinstance(doc_item.get("pages"), list):
                    collected_pages.extend(
                        pg for pg in doc_item["pages"] if isinstance(pg, dict)
                    )
            if collected_pages:
                raw_pages = collected_pages
        if not isinstance(raw_pages, list):
            # Fallback if Sarvam returns single-page {text, tables, blocks}
            raw_pages = [raw]

        pages: List[Dict[str, Any]] = []
        all_tables: List[Dict[str, Any]] = []
        all_headings: List[str] = []

        for idx, p in enumerate(raw_pages, 1):
            if not isinstance(p, dict):
                continue
            pnum = int(p.get("page_number") or p.get("page_num") or p.get("page") or idx)
            text = (p.get("text") or p.get("markdown") or p.get("content") or "").strip()
            blocks = p.get("blocks") or p.get("elements") or []
            bboxes: List[Dict[str, Any]] = []
            page_headings: List[str] = list(p.get("headings") or [])

            if not text and isinstance(blocks, list):
                block_lines: List[str] = []
                for blk in blocks:
                    if not isinstance(blk, dict):
                        continue
                    btxt = (blk.get("text") or blk.get("content") or "").strip()
                    btype = blk.get("type") or blk.get("layout_tag")
                    if btxt:
                        block_lines.append(btxt)
                    if str(btype or "").lower() in ("heading", "title") and btxt:
                        if btxt not in page_headings:
                            page_headings.append(btxt)
                    bbox = blk.get("bbox") or blk.get("bounding_box") or blk.get("coordinates")
                    if bbox is not None:
                        bboxes.append({"text": btxt, "bbox": bbox, "type": btype})
                text = "\n".join(block_lines)
            elif isinstance(blocks, list):
                for blk in blocks:
                    if isinstance(blk, dict):
                        bbox = blk.get("bbox") or blk.get("bounding_box") or blk.get("coordinates")
                        if bbox is not None:
                            bboxes.append(
                                {
                                    "text": (blk.get("text") or blk.get("content") or "").strip(),
                                    "bbox": bbox,
                                    "type": blk.get("type") or blk.get("layout_tag"),
                                }
                            )

            page_tables: List[Dict[str, Any]] = []
            for t_idx, tbl in enumerate(p.get("tables") or [], 1):
                if not isinstance(tbl, dict):
                    continue
                headers = [str(h) for h in (tbl.get("headers") or [])]
                rows = [[str(c) if c is not None else "" for c in r] for r in (tbl.get("rows") or [])]
                if not headers and rows:
                    headers = rows[0]
                    rows = rows[1:]
                t_obj = {
                    "name": str(tbl.get("name") or f"Page {pnum} Table {t_idx}"),
                    "page_number": pnum,
                    "headers": headers,
                    "rows": rows,
                }
                page_tables.append(t_obj)
                all_tables.append(t_obj)

            for h in page_headings:
                if h not in all_headings:
                    all_headings.append(h)

            pages.append(
                {
                    "page_number": pnum,
                    "title": str(p.get("title") or f"Page {pnum}"),
                    "text": text,
                    "headings": page_headings,
                    "tables": page_tables,
                    "bounding_boxes": bboxes,
                    "ocr_used": True,
                }
            )

        pages.sort(key=lambda item: item["page_number"])
        if not any((p.get("text") or "").strip() or p.get("tables") for p in pages):
            raise SarvamOCRError("Sarvam OCR completed but returned empty text.")

        return {
            "pages": pages,
            "headings": all_headings,
            "tables": all_tables,
            "ocr_used": True,
            "ocr_provider": "sarvam",
            "warnings": [
                f"Extracted using Sarvam AI Document Intelligence ({lang_code}, content_type={content_type})."
            ],
        }
