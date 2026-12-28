from __future__ import annotations

import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Dict, List, Optional, Tuple
import uuid

from fastapi import status
import openpyxl

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.services.sarvam_ocr import SarvamOCRError, SarvamOCRService

logger = logging.getLogger("zoperator.documents")

ALLOWED_DOCUMENT_EXTENSIONS = frozenset({".pdf", ".docx", ".txt", ".csv", ".xlsx", ".jpg", ".jpeg", ".png"})
_OCR_LANG_RE = re.compile(r"^[a-z]{3}(?:\+[a-z]{3})*$")


class DocumentError(AppError):
    """Base error for document upload, validation, extraction, or export."""

    def __init__(
        self,
        message: str,
        status_code: int = status.HTTP_422_UNPROCESSABLE_CONTENT,
    ) -> None:
        super().__init__(message=message, status_code=status_code)


class DocumentSecurityError(DocumentError):
    def __init__(self, message: str) -> None:
        super().__init__(message=message, status_code=status.HTTP_400_BAD_REQUEST)


class DocumentTooLargeError(DocumentError):
    def __init__(self, max_bytes: int) -> None:
        mb = max_bytes / (1024 * 1024)
        super().__init__(
            message=f"File exceeds maximum allowed upload size of {mb:.0f} MB.",
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        )


class DocumentOCRUnavailableError(DocumentError):
    def __init__(self, message: str) -> None:
        super().__init__(message=message, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT)


class DocumentProcessor:
    """
    Secure document storage and multi-format structured extractor.
    - Stores original uploads with UUID filenames in `workspace_documents/`.
    - Never modifies original files.
    - Never logs document contents or secrets.
    """

    def __init__(
        self,
        settings: Optional[Settings] = None,
        sarvam_ocr: Optional[SarvamOCRService] = None,
    ) -> None:
        self._settings = settings or get_settings()
        self.storage_dir = self._resolve_writable_storage_dir(
            Path(self._settings.document_storage_dir)
        )
        self.max_upload_bytes = int(self._settings.document_max_upload_bytes)
        self.sarvam_ocr = sarvam_ocr or SarvamOCRService(settings=self._settings)

    @staticmethod
    def _resolve_writable_storage_dir(configured: Path) -> Path:
        """Use configured storage dir if writable; fall back to system temp dir on read-only/ephemeral hosts."""
        candidates = [
            configured.resolve(),
            (Path(tempfile.gettempdir()) / "zoperator_documents").resolve(),
        ]
        for candidate in candidates:
            try:
                candidate.mkdir(parents=True, exist_ok=True)
                probe = candidate / ".write_probe"
                probe.write_bytes(b"")
                probe.unlink(missing_ok=True)
                return candidate
            except OSError as exc:
                logger.warning("Document storage path '%s' is not writable (%s); trying fallback.", candidate, exc)
        return configured.resolve()

    def sanitize_filename(self, raw_filename: Optional[str]) -> Tuple[str, str]:
        if not raw_filename or not str(raw_filename).strip():
            raise DocumentSecurityError("Uploaded filename must not be empty.")
        raw = str(raw_filename).strip()
        if "\x00" in raw or ".." in raw or "/" in raw or "\\" in raw:
            raise DocumentSecurityError("Invalid filename: path traversal or directory separators are not permitted.")
        clean_name = Path(raw).name
        ext = Path(clean_name).suffix.lower()
        if ext not in ALLOWED_DOCUMENT_EXTENSIONS:
            raise DocumentSecurityError(
                f"Unsupported file type '{ext}'. Allowed formats: {sorted(ALLOWED_DOCUMENT_EXTENSIONS)}"
            )
        return clean_name, ext

    @staticmethod
    def validate_signature(ext: str, content: bytes) -> None:
        if not content:
            raise DocumentError("Uploaded file is empty (0 bytes).")

        if ext == ".pdf":
            if not content.lstrip().startswith(b"%PDF-"):
                raise DocumentError("Malformed PDF file: missing %PDF- header signature.")
        elif ext in (".docx", ".xlsx"):
            if not content.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
                raise DocumentError(f"Malformed {ext.upper()} file: invalid ZIP container signature.")
        elif ext == ".png":
            if not content.startswith(b"\x89PNG\r\n\x1a\n"):
                raise DocumentError("Malformed PNG file: invalid PNG signature.")
        elif ext in (".jpg", ".jpeg"):
            if not content.startswith(b"\xff\xd8\xff"):
                raise DocumentError(f"Malformed {ext.upper()} file: invalid JPEG signature.")
        elif ext in (".txt", ".csv"):
            if content.startswith((b"%PDF-", b"PK\x03\x04", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) or b"\x00" in content[:4096]:
                raise DocumentError(f"Malformed {ext.upper()} file: binary content detected.")

    def save_original(self, raw_filename: Optional[str], content: bytes) -> Dict[str, Any]:
        clean_name, ext = self.sanitize_filename(raw_filename)
        if len(content) > self.max_upload_bytes:
            raise DocumentTooLargeError(self.max_upload_bytes)
        self.validate_signature(ext, content)

        doc_id = f"doc-{uuid.uuid4().hex[:12]}"
        storage_name = f"{uuid.uuid4().hex}{ext}"
        dest = (self.storage_dir / storage_name).resolve()
        if not dest.is_relative_to(self.storage_dir):
            raise DocumentSecurityError("Resolved storage path escapes workspace_documents.")

        dest.write_bytes(content)
        self._upload_to_supabase_storage(storage_name, content)
        sha256 = hashlib.sha256(content).hexdigest()
        logger.info("Stored original document %s (%s, %d bytes)", doc_id, ext, len(content))
        return {
            "id": doc_id,
            "original_filename": clean_name,
            "file_type": ext.lstrip("."),
            "size_bytes": len(content),
            "sha256": sha256,
            "storage_path": str(dest),
        }

    def delete_stored_file(self, storage_path: str) -> None:
        if not storage_path:
            return
        try:
            p = Path(storage_path).resolve()
            self._delete_from_supabase_storage(p.name)
            if p.is_relative_to(self.storage_dir) and p.is_file():
                p.unlink()
        except OSError as exc:
            logger.warning("Failed to remove stored document file: %s", exc)

    def _supabase_storage_configured(self) -> bool:
        return bool(
            (self._settings.supabase_url or "").strip()
            and (self._settings.supabase_service_role_key or "").strip()
            and (self._settings.supabase_storage_bucket or "").strip()
        )

    def _upload_to_supabase_storage(self, object_name: str, content: bytes) -> None:
        if not self._supabase_storage_configured():
            return
        import httpx

        base_url = self._settings.supabase_url.strip().rstrip("/")
        bucket = self._settings.supabase_storage_bucket.strip()
        key = self._settings.supabase_service_role_key.strip()
        url = f"{base_url}/storage/v1/object/{bucket}/{object_name}"
        try:
            resp = httpx.post(
                url,
                content=content,
                headers={
                    "Authorization": f"Bearer {key}",
                    "apikey": key,
                    "Content-Type": "application/octet-stream",
                    "x-upsert": "true",
                },
                timeout=30.0,
            )
            if resp.status_code >= 400:
                logger.warning(
                    "Supabase Storage upload returned HTTP %s for '%s'",
                    resp.status_code,
                    object_name,
                )
        except Exception as exc:
            logger.warning("Supabase Storage upload skipped/failed for '%s': %s", object_name, exc)

    def _delete_from_supabase_storage(self, object_name: str) -> None:
        if not self._supabase_storage_configured() or not object_name:
            return
        import httpx

        base_url = self._settings.supabase_url.strip().rstrip("/")
        bucket = self._settings.supabase_storage_bucket.strip()
        key = self._settings.supabase_service_role_key.strip()
        url = f"{base_url}/storage/v1/object/{bucket}"
        try:
            httpx.request(
                "DELETE",
                url,
                json={"prefixes": [object_name]},
                headers={
                    "Authorization": f"Bearer {key}",
                    "apikey": key,
                },
                timeout=15.0,
            )
        except Exception as exc:
            logger.warning("Supabase Storage delete failed for '%s': %s", object_name, exc)

    def _resolve_tesseract_cmd(self) -> Optional[str]:
        configured = (self._settings.tesseract_cmd or "").strip()
        if configured and Path(configured).is_file():
            return configured
        found = shutil.which("tesseract")
        if found:
            return found
        win_default = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
        if win_default.is_file():
            return str(win_default)
        return None

    def _validate_ocr_languages(self, raw_lang: Optional[str]) -> str:
        raw = (raw_lang or self._settings.ocr_languages or "eng").strip().lower()
        # Map Sarvam/UI BCP-47 & friendly codes to Tesseract traineddata codes
        if raw in ("ta-in", "tam", "tamil"):
            return "tam"
        if raw in ("en-in", "eng", "english"):
            return "eng"
        if raw in ("auto", "mixed", "ta+en", "en+ta"):
            return "eng+tam"
        lang = re.sub(r"[\s,]+", "+", raw)
        if not _OCR_LANG_RE.match(lang):
            raise DocumentSecurityError(
                f"Invalid OCR language specification '{raw_lang}'. Use codes like 'eng', 'tam', 'eng+tam', 'ta-IN', 'en-IN', or 'auto'."
            )
        return lang

    def _run_tesseract_ocr(self, img: Any, ocr_lang: Optional[str] = None) -> Tuple[str, List[str]]:
        tess_cmd = self._resolve_tesseract_cmd()
        if not tess_cmd:
            raise DocumentOCRUnavailableError(
                "Tesseract OCR is not installed or configured. "
                "Install Tesseract OCR (with 'eng'/'tam' traineddata) or set TESSERACT_CMD in backend/.env."
            )
        lang = self._validate_ocr_languages(ocr_lang)
        try:
            import pytesseract

            pytesseract.pytesseract.tesseract_cmd = tess_cmd
            if (self._settings.tessdata_prefix or "").strip():
                os.environ["TESSDATA_PREFIX"] = self._settings.tessdata_prefix.strip()
            if hasattr(pytesseract, "get_languages"):
                try:
                    available = set(pytesseract.get_languages(config="") or [])
                    if available:
                        missing = [part for part in lang.split("+") if part not in available]
                        if missing:
                            raise DocumentOCRUnavailableError(
                                f"Missing Tesseract OCR language pack(s): {', '.join(missing)}. "
                                f"Install {', '.join(f'{m}.traineddata' for m in missing)} in Tesseract's tessdata folder "
                                f"or upload with ocr_lang=eng."
                            )
                except DocumentOCRUnavailableError:
                    raise
                except Exception:
                    pass

            text = (pytesseract.image_to_string(img, lang=lang, config="--psm 6") or "").strip()
        except DocumentOCRUnavailableError:
            raise
        except Exception as exc:
            err_str = str(exc)
            if "failed loading language" in err_str.lower() or "traineddata" in err_str.lower():
                raise DocumentOCRUnavailableError(
                    f"Tesseract OCR language pack missing for '{lang}': {err_str}"
                ) from exc
            raise DocumentOCRUnavailableError(f"Tesseract OCR failed: {exc}") from exc

        warnings = [
            f"OCR extracted using Tesseract ({lang}). Printed and handwritten recognition may contain errors; please review."
        ]
        if not text:
            warnings.append("OCR completed but detected no readable text in the image.")
        return text, warnings

    def get_ocr_status(self) -> Dict[str, Any]:
        sarvam_ok = self.sarvam_ocr.is_configured()
        tess_cmd = self._resolve_tesseract_cmd()
        tess_langs: List[str] = []
        if tess_cmd:
            try:
                import pytesseract

                pytesseract.pytesseract.tesseract_cmd = tess_cmd
                if (self._settings.tessdata_prefix or "").strip():
                    os.environ["TESSDATA_PREFIX"] = self._settings.tessdata_prefix.strip()
                tess_langs = list(pytesseract.get_languages(config="") or [])
            except Exception:
                tess_langs = []
        primary = "sarvam" if sarvam_ok else ("tesseract" if tess_cmd else "none")
        return {
            "sarvam_configured": sarvam_ok,
            "tesseract_available": bool(tess_cmd),
            "primary_provider": primary,
            "tesseract_languages": tess_langs,
        }

    async def extract_document_async(
        self,
        file_path: str | Path,
        file_type: str,
        mime_type: Optional[str] = None,
        ocr_lang: Optional[str] = None,
        content_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Extract structured document content.
        - DOCX, TXT, CSV, XLSX never go through OCR.
        - Images (JPG, JPEG, PNG) and scanned PDFs use Sarvam AI Parse API as primary OCR,
          falling back cleanly to local Tesseract OCR when Sarvam is unconfigured or fails.
        """
        path = Path(file_path)
        ft = file_type.lower().lstrip(".")
        if ft in ("docx", "txt", "csv", "xlsx"):
            return self.extract_document(path, ft, ocr_lang=ocr_lang)

        if ft in ("jpg", "jpeg", "png"):
            # Validate image readability before calling any remote OCR
            from PIL import Image

            try:
                with Image.open(str(path)) as img_check:
                    img_check.load()
            except Exception as exc:
                raise DocumentError(f"Malformed or unreadable image file: {exc}") from exc

            sarvam_err: Optional[str] = None
            if self.sarvam_ocr.is_configured():
                try:
                    return await self.sarvam_ocr.parse_document(
                        path,
                        mime_type=mime_type,
                        language=ocr_lang,
                        content_type=content_type,
                    )
                except SarvamOCRError as exc:
                    sarvam_err = exc.message
                    logger.warning("Sarvam OCR failed; falling back to Tesseract: %s", sarvam_err)
            else:
                sarvam_err = "SARVAM_API_KEY not configured"

            try:
                tess_res = self._extract_image(path, ocr_lang=ocr_lang)
                tess_res["ocr_provider"] = "tesseract"
                prefix_warn = (
                    f"Sarvam AI OCR unavailable ({sarvam_err}); fell back to local Tesseract OCR."
                )
                tess_res["warnings"] = [prefix_warn] + list(tess_res.get("warnings") or [])
                return tess_res
            except DocumentOCRUnavailableError as tess_exc:
                raise DocumentOCRUnavailableError(
                    f"OCR failed. Primary (Sarvam AI): {sarvam_err}. Fallback (Tesseract): {tess_exc.message}"
                ) from tess_exc

        if ft == "pdf":
            import fitz

            try:
                doc = fitz.open(str(path))
                has_scanned_pages = False
                try:
                    if doc.page_count == 0:
                        raise DocumentError("PDF document contains 0 pages.")
                    for i in range(doc.page_count):
                        if not (doc.load_page(i).get_text("text") or "").strip():
                            has_scanned_pages = True
                            break
                finally:
                    doc.close()
            except DocumentError:
                raise
            except Exception as exc:
                raise DocumentError(f"Malformed or unreadable PDF file: {exc}") from exc

            if has_scanned_pages:
                sarvam_err = None
                if self.sarvam_ocr.is_configured():
                    try:
                        return await self.sarvam_ocr.parse_document(
                            path,
                            mime_type="application/pdf",
                            language=ocr_lang,
                            content_type=content_type,
                        )
                    except SarvamOCRError as exc:
                        sarvam_err = exc.message
                        logger.warning("Sarvam PDF OCR failed; falling back to Tesseract: %s", sarvam_err)
                else:
                    sarvam_err = "SARVAM_API_KEY not configured"

                try:
                    tess_pdf = self._extract_pdf(path, ocr_lang=ocr_lang)
                    tess_pdf["ocr_provider"] = "tesseract"
                    tess_pdf["warnings"] = [
                        f"Sarvam AI OCR unavailable ({sarvam_err}); used local Tesseract OCR fallback for scanned pages."
                    ] + list(tess_pdf.get("warnings") or [])
                    return tess_pdf
                except DocumentOCRUnavailableError as tess_exc:
                    raise DocumentOCRUnavailableError(
                        f"Scanned PDF OCR failed. Primary (Sarvam AI): {sarvam_err}. Fallback (Tesseract): {tess_exc.message}"
                    ) from tess_exc

            return self._extract_pdf(path, ocr_lang=ocr_lang)

        raise DocumentSecurityError(f"Unsupported file type: {file_type}")

    def extract_document(
        self, file_path: str | Path, file_type: str, ocr_lang: Optional[str] = None
    ) -> Dict[str, Any]:
        path = Path(file_path)
        ft = file_type.lower().lstrip(".")
        if ft == "pdf":
            return self._extract_pdf(path, ocr_lang=ocr_lang)
        if ft == "docx":
            return self._extract_docx(path)
        if ft == "txt":
            return self._extract_txt(path)
        if ft == "csv":
            return self._extract_csv(path)
        if ft == "xlsx":
            return self._extract_xlsx(path)
        if ft in ("jpg", "jpeg", "png"):
            return self._extract_image(path, ocr_lang=ocr_lang)
        raise DocumentSecurityError(f"Unsupported file type: {file_type}")

    def _extract_image(self, path: Path, ocr_lang: Optional[str] = None) -> Dict[str, Any]:
        from PIL import Image, ImageOps

        try:
            with Image.open(str(path)) as raw_img:
                raw_img.load()
                img = ImageOps.exif_transpose(raw_img).convert("L")
                img = ImageOps.autocontrast(img)
                # Upscale smaller images for better handwriting/printed line recognition
                if img.width < 1200:
                    scale = max(2, int(1200 / max(img.width, 1)))
                    img = img.resize((img.width * scale, img.height * scale))
        except Exception as exc:
            raise DocumentError(f"Malformed or unreadable image file: {exc}") from exc

        text, warnings = self._run_tesseract_ocr(img, ocr_lang=ocr_lang)
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        normalized_text = "\n".join(lines)
        return {
            "pages": [
                {
                    "page_number": 1,
                    "title": f"Image ({path.suffix.lstrip('.').upper()})",
                    "text": normalized_text,
                    "headings": [],
                    "tables": [],
                    "bounding_boxes": [],
                    "ocr_used": True,
                }
            ],
            "headings": [],
            "tables": [],
            "ocr_used": True,
            "ocr_provider": "tesseract",
            "warnings": warnings,
        }

    def _extract_pdf(self, path: Path, ocr_lang: Optional[str] = None) -> Dict[str, Any]:
        import fitz  # PyMuPDF

        try:
            doc = fitz.open(str(path))
        except Exception as exc:
            raise DocumentError(f"Malformed or unreadable PDF file: {exc}") from exc

        pages: List[Dict[str, Any]] = []
        all_headings: List[str] = []
        all_tables: List[Dict[str, Any]] = []
        warnings: List[str] = []
        any_ocr = False

        try:
            if doc.page_count == 0:
                raise DocumentError("PDF document contains 0 pages.")

            for idx in range(doc.page_count):
                page = doc.load_page(idx)
                page_num = idx + 1
                text = (page.get_text("text") or "").strip()
                page_headings: List[str] = []
                page_tables: List[Dict[str, Any]] = []
                ocr_used = False

                # Detect headings via larger font spans
                try:
                    blocks = page.get_text("dict").get("blocks", [])
                    sizes: List[float] = []
                    lines_with_size: List[Tuple[float, str]] = []
                    for b in blocks:
                        for ln in b.get("lines", []):
                            spans = ln.get("spans", [])
                            if not spans:
                                continue
                            line_txt = "".join(s.get("text", "") for s in spans).strip()
                            max_sz = max(float(s.get("size", 0)) for s in spans)
                            if line_txt:
                                sizes.append(max_sz)
                                lines_with_size.append((max_sz, line_txt))
                    if sizes:
                        median_sz = sorted(sizes)[len(sizes) // 2]
                        for sz, ltxt in lines_with_size:
                            if sz >= median_sz * 1.2 and len(ltxt) <= 140 and ltxt not in page_headings:
                                page_headings.append(ltxt)
                except Exception:
                    pass

                # Extract tables if PyMuPDF find_tables is available
                if hasattr(page, "find_tables"):
                    try:
                        tf = page.find_tables()
                        for t_idx, tbl in enumerate(getattr(tf, "tables", []) or [], 1):
                            raw_rows = tbl.extract() or []
                            cleaned_rows = [
                                [str(c).strip() if c is not None else "" for c in row]
                                for row in raw_rows
                            ]
                            if cleaned_rows:
                                headers = cleaned_rows[0]
                                data_rows = cleaned_rows[1:]
                                t_obj = {
                                    "name": f"Page {page_num} Table {t_idx}",
                                    "page_number": page_num,
                                    "headers": headers,
                                    "rows": data_rows,
                                }
                                page_tables.append(t_obj)
                                all_tables.append(t_obj)
                    except Exception:
                        pass

                # Scanned PDF fallback via Tesseract OCR when page has no selectable text
                if not text:
                    from PIL import Image

                    pix = page.get_pixmap(dpi=200)
                    img = Image.open(io.BytesIO(pix.tobytes("png")))
                    ocr_text, ocr_warnings = self._run_tesseract_ocr(img, ocr_lang=ocr_lang)
                    text = ocr_text
                    ocr_used = True
                    any_ocr = True
                    for w in ocr_warnings:
                        if w not in warnings:
                            warnings.append(w)

                all_headings.extend(h for h in page_headings if h not in all_headings)
                pages.append(
                    {
                        "page_number": page_num,
                        "title": f"Page {page_num}",
                        "text": text,
                        "headings": page_headings,
                        "tables": page_tables,
                        "ocr_used": ocr_used,
                    }
                )
        finally:
            doc.close()

        return {
            "pages": pages,
            "headings": all_headings,
            "tables": all_tables,
            "ocr_used": any_ocr,
            "ocr_provider": "tesseract" if any_ocr else None,
            "warnings": warnings,
        }

    def _extract_docx(self, path: Path) -> Dict[str, Any]:
        import docx

        try:
            doc = docx.Document(str(path))
        except Exception as exc:
            raise DocumentError(f"Malformed or unreadable DOCX file: {exc}") from exc

        headings: List[str] = []
        lines: List[str] = []
        for para in doc.paragraphs:
            txt = (para.text or "").strip()
            if not txt:
                continue
            lines.append(txt)
            style_name = (para.style.name if para.style else "") or ""
            if style_name.lower().startswith("heading"):
                headings.append(txt)

        tables: List[Dict[str, Any]] = []
        for t_idx, tbl in enumerate(doc.tables, 1):
            raw_rows = [
                [re.sub(r"\s+", " ", cell.text or "").strip() for cell in row.cells]
                for row in tbl.rows
            ]
            if raw_rows:
                t_obj = {
                    "name": f"Table {t_idx}",
                    "page_number": 1,
                    "headers": raw_rows[0],
                    "rows": raw_rows[1:],
                }
                tables.append(t_obj)

        return {
            "pages": [
                {
                    "page_number": 1,
                    "title": "Document",
                    "text": "\n".join(lines),
                    "headings": headings,
                    "tables": tables,
                    "ocr_used": False,
                }
            ],
            "headings": headings,
            "tables": tables,
            "ocr_used": False,
            "warnings": [],
        }

    def _extract_txt(self, path: Path) -> Dict[str, Any]:
        raw = path.read_bytes()
        decoded: Optional[str] = None
        warnings: List[str] = []
        for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                decoded = raw.decode(enc)
                if enc not in ("utf-8-sig", "utf-8"):
                    warnings.append(f"Decoded using fallback encoding '{enc}'.")
                break
            except UnicodeDecodeError:
                continue
        if decoded is None:
            raise DocumentError("Unable to decode TXT file with supported text encodings.")

        headings = [
            ln.lstrip("#").strip()
            for ln in decoded.splitlines()
            if ln.strip().startswith("#")
        ]
        return {
            "pages": [
                {
                    "page_number": 1,
                    "title": "Text Document",
                    "text": decoded.strip(),
                    "headings": headings,
                    "tables": [],
                    "ocr_used": False,
                }
            ],
            "headings": headings,
            "tables": [],
            "ocr_used": False,
            "warnings": warnings,
        }

    def _extract_csv(self, path: Path) -> Dict[str, Any]:
        import pandas as pd

        try:
            df = pd.read_csv(str(path), dtype=str, keep_default_na=False)
        except Exception as exc:
            raise DocumentError(f"Malformed or unreadable CSV file: {exc}") from exc

        headers = [str(c) for c in df.columns.tolist()]
        rows = [[str(v) for v in row] for row in df.values.tolist()]
        table = {
            "name": path.stem or "CSV Table",
            "page_number": 1,
            "headers": headers,
            "rows": rows,
        }
        text_lines = [", ".join(headers)] + [", ".join(r) for r in rows]
        return {
            "pages": [
                {
                    "page_number": 1,
                    "title": "CSV Sheet",
                    "text": "\n".join(text_lines),
                    "headings": [],
                    "tables": [table],
                    "ocr_used": False,
                }
            ],
            "headings": [],
            "tables": [table],
            "ocr_used": False,
            "warnings": [],
        }

    def _extract_xlsx(self, path: Path) -> Dict[str, Any]:
        try:
            wb = openpyxl.load_workbook(filename=str(path), read_only=True, data_only=True)
        except Exception as exc:
            raise DocumentError(f"Malformed or unreadable XLSX file: {exc}") from exc

        pages: List[Dict[str, Any]] = []
        all_tables: List[Dict[str, Any]] = []
        try:
            for idx, sheet_name in enumerate(wb.sheetnames, 1):
                ws = wb[sheet_name]
                raw_rows = [
                    ["" if v is None else str(v) for v in row]
                    for row in ws.iter_rows(values_only=True)
                ]
                non_empty_rows = [r for r in raw_rows if any(c.strip() for c in r)]
                headers = non_empty_rows[0] if non_empty_rows else []
                data_rows = non_empty_rows[1:] if len(non_empty_rows) > 1 else []
                table = {
                    "name": sheet_name,
                    "page_number": idx,
                    "headers": headers,
                    "rows": data_rows,
                }
                all_tables.append(table)
                text_lines = [" | ".join(r) for r in non_empty_rows]
                pages.append(
                    {
                        "page_number": idx,
                        "title": sheet_name,
                        "text": "\n".join(text_lines),
                        "headings": [sheet_name],
                        "tables": [table],
                        "ocr_used": False,
                    }
                )
        finally:
            wb.close()

        return {
            "pages": pages,
            "headings": [p["title"] for p in pages],
            "tables": all_tables,
            "ocr_used": False,
            "warnings": [],
        }

    @staticmethod
    def build_export_bytes(
        payload: Dict[str, Any], fmt: str, base_name: str
    ) -> Tuple[bytes, str, str]:
        """Build downloadable export bytes in memory without touching the original file."""
        fmt_low = (fmt or "txt").strip().lower()
        stem = Path(base_name).stem or "document"
        pages = payload.get("pages") or []
        tables = payload.get("tables") or []

        if fmt_low == "json":
            data = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
            return data, "application/json", f"{stem}_edited.json"

        if fmt_low == "txt":
            parts = []
            for p in pages:
                page_title = p.get("title") or f"Page {p.get('page_number', 1)}"
                parts.append(f"=== {page_title} ===")
                if p.get("text"):
                    parts.append(str(p["text"]))
            data = "\n\n".join(parts).encode("utf-8")
            return data, "text/plain; charset=utf-8", f"{stem}_edited.txt"

        if fmt_low == "csv":
            import pandas as pd

            if tables:
                first_tbl = tables[0]
                df = pd.DataFrame(first_tbl.get("rows") or [], columns=first_tbl.get("headers") or None)
            else:
                df = pd.DataFrame(
                    [
                        {
                            "page_number": p.get("page_number"),
                            "title": p.get("title"),
                            "text": p.get("text"),
                        }
                        for p in pages
                    ]
                )
            return df.to_csv(index=False).encode("utf-8"), "text/csv; charset=utf-8", f"{stem}_edited.csv"

        if fmt_low == "xlsx":
            wb = openpyxl.Workbook()
            ws = wb.active
            if tables:
                for t_idx, tbl in enumerate(tables):
                    target_ws = ws if t_idx == 0 else wb.create_sheet()
                    target_ws.title = re.sub(r"[:\\/?*\[\]]", "_", str(tbl.get("name") or f"Table {t_idx + 1}"))[:31] or "Sheet1"
                    if tbl.get("headers"):
                        target_ws.append(list(tbl["headers"]))
                    for row in tbl.get("rows") or []:
                        target_ws.append(list(row))
            else:
                ws.title = "Extracted Content"
                ws.append(["Page", "Title", "Text"])
                for p in pages:
                    ws.append([p.get("page_number"), p.get("title"), p.get("text")])
            buf = io.BytesIO()
            wb.save(buf)
            wb.close()
            return (
                buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                f"{stem}_edited.xlsx",
            )

        raise DocumentSecurityError(
            f"Unsupported export format '{fmt}'. Allowed: json, txt, csv, xlsx."
        )


def get_document_processor() -> DocumentProcessor:
    return DocumentProcessor()
