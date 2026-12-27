import hashlib
import io
from pathlib import Path

from fastapi.testclient import TestClient
import openpyxl
import pytest

from app.api.routes.documents import get_document_processor
from app.core.config import Settings
from app.main import app as fastapi_app
from app.services.document_processor import DocumentProcessor


def _make_processor(tmp_path: Path, max_bytes: int = 25 * 1024 * 1024) -> DocumentProcessor:
    settings = Settings(
        document_storage_dir=str(tmp_path / "workspace_documents"),
        document_max_upload_bytes=max_bytes,
        tesseract_cmd="",
    )
    return DocumentProcessor(settings=settings)


def _build_pdf_bytes(text_pages: list[str]) -> bytes:
    import fitz

    doc = fitz.open()
    for page_text in text_pages:
        page = doc.new_page()
        if page_text:
            page.insert_text((72, 72), page_text, fontsize=14)
    data = doc.tobytes()
    doc.close()
    return data


def _build_scanned_pdf_bytes() -> bytes:
    import fitz
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (400, 120), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((20, 40), "Scanned Invoice Total 500", fill=(0, 0, 0))
    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")

    doc = fitz.open()
    page = doc.new_page()
    page.insert_image(fitz.Rect(20, 20, 420, 140), stream=img_buf.getvalue())
    data = doc.tobytes()
    doc.close()
    return data


def _build_docx_bytes() -> bytes:
    import docx

    doc = docx.Document()
    doc.add_heading("Project Overview", level=1)
    doc.add_paragraph("Z-Operator processes documents safely.")
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "Metric"
    tbl.cell(0, 1).text = "Value"
    tbl.cell(1, 0).text = "Status"
    tbl.cell(1, 1).text = "Active"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _build_xlsx_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Inventory"
    ws1.append(["Item", "Qty"])
    ws1.append(["Laptop", 5])
    ws2 = wb.create_sheet("Summary")
    ws2.append(["Region", "Total"])
    ws2.append(["South", 120])
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def test_upload_extract_edit_export_delete_all_five_formats_and_preserve_sha256(
    client: TestClient, tmp_path: Path
) -> None:
    proc = _make_processor(tmp_path)
    fastapi_app.dependency_overrides[get_document_processor] = lambda: proc
    try:
        pdf_bytes = _build_pdf_bytes(["Quarterly Report\nRevenue grew by 20%.", "Page Two\nAll targets met."])
        docx_bytes = _build_docx_bytes()
        txt_bytes = "# Release Notes\nUTF-8 text content.".encode("utf-8")
        csv_bytes = b"Name,Role\nAarav,Engineer\nDiya,Designer\n"
        xlsx_bytes = _build_xlsx_bytes()

        cases = [
            ("report.pdf", pdf_bytes, "application/pdf", "pdf", 2, "Quarterly Report"),
            ("overview.docx", docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx", 1, "Z-Operator processes documents safely."),
            ("notes.txt", txt_bytes, "text/plain", "txt", 1, "UTF-8 text content."),
            ("team.csv", csv_bytes, "text/csv", "csv", 1, "Aarav"),
            ("stock.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx", 2, "Laptop"),
        ]

        doc_ids: list[str] = []
        for fname, raw, mime, expected_type, expected_pages, expected_snippet in cases:
            expected_sha = hashlib.sha256(raw).hexdigest()
            resp = client.post(
                "/api/documents/upload",
                files={"file": (fname, raw, mime)},
            )
            assert resp.status_code == 201, resp.text
            body = resp.json()
            doc_ids.append(body["id"])
            assert body["originalFilename"] == fname
            assert body["fileType"] == expected_type
            assert body["sha256"] == expected_sha
            assert body["pageCount"] == expected_pages
            assert body["hasEdits"] is False
            all_text = "\n".join(p["text"] for p in body["extracted"]["pages"])
            assert expected_snippet in all_text

            if expected_type in ("docx", "csv", "xlsx"):
                assert len(body["extracted"]["tables"]) >= 1

        # List & Get
        listed = client.get("/api/documents").json()
        assert len(listed) == 5

        # Edit DOCX separately & verify original file SHA-256 is unchanged
        docx_id = doc_ids[1]
        detail = client.get(f"/api/documents/{docx_id}").json()
        edited_pages = list(detail["extracted"]["pages"])
        edited_pages[0]["text"] = "Edited DOCX paragraph text."
        edit_resp = client.put(
            f"/api/documents/{docx_id}/edit",
            json={"pages": edited_pages},
        )
        assert edit_resp.status_code == 200
        edited_body = edit_resp.json()
        assert edited_body["hasEdits"] is True
        assert edited_body["edited"]["pages"][0]["text"] == "Edited DOCX paragraph text."
        assert edited_body["extracted"]["pages"][0]["text"] != "Edited DOCX paragraph text."

        # Export TXT, CSV, XLSX, JSON
        for fmt in ("txt", "csv", "xlsx", "json"):
            exp = client.get(f"/api/documents/{docx_id}/export?format={fmt}")
            assert exp.status_code == 200
            assert f"_edited.{fmt}" in exp.headers.get("content-disposition", "")
            assert len(exp.content) > 0

        # Original stored file still matches original SHA-256
        stored_files = list((tmp_path / "workspace_documents").iterdir())
        assert len(stored_files) == 5
        assert any(hashlib.sha256(f.read_bytes()).hexdigest() == hashlib.sha256(docx_bytes).hexdigest() for f in stored_files)

        # Delete cleans up DB and disk file
        del_resp = client.delete(f"/api/documents/{docx_id}")
        assert del_resp.status_code == 204
        assert client.get(f"/api/documents/{docx_id}").status_code == 404
        assert len(list((tmp_path / "workspace_documents").iterdir())) == 4
    finally:
        fastapi_app.dependency_overrides.pop(get_document_processor, None)


def test_document_validation_rejects_unsupported_oversized_malformed_and_traversal(
    client: TestClient, tmp_path: Path
) -> None:
    proc = _make_processor(tmp_path, max_bytes=1024)
    fastapi_app.dependency_overrides[get_document_processor] = lambda: proc
    try:
        # Unsupported extension
        r1 = client.post(
            "/api/documents/upload",
            files={"file": ("malware.exe", b"MZ...", "application/octet-stream")},
        )
        assert r1.status_code == 400

        # Path traversal
        r2 = client.post(
            "/api/documents/upload",
            files={"file": ("../../etc/passwd.txt", b"hello", "text/plain")},
        )
        assert r2.status_code == 400

        # Oversized (> 1024 bytes)
        r3 = client.post(
            "/api/documents/upload",
            files={"file": ("big.txt", b"A" * 2048, "text/plain")},
        )
        assert r3.status_code == 413

        # Malformed PDF signature
        r4 = client.post(
            "/api/documents/upload",
            files={"file": ("fake.pdf", b"NOT_A_PDF_HEADER", "application/pdf")},
        )
        assert r4.status_code == 422

        # Malformed DOCX signature
        r5 = client.post(
            "/api/documents/upload",
            files={"file": ("fake.docx", b"NOT_A_ZIP", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
        assert r5.status_code == 422

        # No orphan files left on disk
        assert list((tmp_path / "workspace_documents").iterdir()) == []
    finally:
        fastapi_app.dependency_overrides.pop(get_document_processor, None)


def test_scanned_pdf_reports_clear_error_when_tesseract_missing_and_extracts_when_available(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = _make_processor(tmp_path)
    scanned_pdf = _build_scanned_pdf_bytes()
    fastapi_app.dependency_overrides[get_document_processor] = lambda: proc
    try:
        monkeypatch.setattr(proc, "_resolve_tesseract_cmd", lambda: None)
        r_missing = client.post(
            "/api/documents/upload",
            files={"file": ("scanned.pdf", scanned_pdf, "application/pdf")},
        )
        assert r_missing.status_code == 422
        assert "Tesseract OCR" in r_missing.json()["detail"]
        assert list((tmp_path / "workspace_documents").iterdir()) == []

        # Simulate Tesseract available
        import pytesseract

        monkeypatch.setattr(proc, "_resolve_tesseract_cmd", lambda: "tesseract")
        monkeypatch.setattr(pytesseract, "get_languages", lambda config="": ["eng", "tam"])
        monkeypatch.setattr(
            pytesseract,
            "image_to_string",
            lambda img, lang="eng", config="": "Scanned Invoice Total 500",
        )
        r_ok = client.post(
            "/api/documents/upload",
            files={"file": ("scanned.pdf", scanned_pdf, "application/pdf")},
        )
        assert r_ok.status_code == 201
        body = r_ok.json()
        assert body["extracted"]["ocrUsed"] is True
        assert "Scanned Invoice Total 500" in body["extracted"]["pages"][0]["text"]
    finally:
        fastapi_app.dependency_overrides.pop(get_document_processor, None)


def _build_image_bytes(fmt: str, lines: list[str]) -> bytes:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (600, 200), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    y = 20
    for ln in lines:
        draw.text((20, y), ln, fill=(0, 0, 0))
        y += 35
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def test_handwritten_and_printed_image_ocr_eng_tam_validation_and_sha256(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pytesseract

    proc = _make_processor(tmp_path)
    fastapi_app.dependency_overrides[get_document_processor] = lambda: proc
    try:
        png_bytes = _build_image_bytes("PNG", ["Printed Note Line 1", "Printed Note Line 2"])
        jpg_bytes = _build_image_bytes("JPEG", ["Handwritten Memo", "Meeting at 3 PM"])

        # Malformed PNG & JPEG rejected
        r_bad_png = client.post(
            "/api/documents/upload",
            files={"file": ("bad.png", b"NOT_PNG", "image/png")},
        )
        assert r_bad_png.status_code == 422

        r_bad_jpg = client.post(
            "/api/documents/upload",
            files={"file": ("bad.jpg", b"NOT_JPG", "image/jpeg")},
        )
        assert r_bad_jpg.status_code == 422

        # Missing Tamil language pack raises clear actionable error
        monkeypatch.setattr(proc, "_resolve_tesseract_cmd", lambda: "tesseract")
        monkeypatch.setattr(pytesseract, "get_languages", lambda config="": ["eng"])
        r_no_tam = client.post(
            "/api/documents/upload?ocr_lang=eng+tam",
            files={"file": ("note.png", png_bytes, "image/png")},
        )
        assert r_no_tam.status_code == 422
        assert "tam" in r_no_tam.json()["detail"].lower()

        # Printed PNG + Handwritten JPG/JPEG with eng+tam preserve line breaks, warning, and SHA-256
        monkeypatch.setattr(pytesseract, "get_languages", lambda config="": ["eng", "tam"])
        seen_langs: list[str] = []

        def _mock_ocr(img, lang="eng", config=""):
            seen_langs.append(lang)
            if len(seen_langs) == 1:
                return "Printed Note Line 1\nPrinted Note Line 2"
            return "Handwritten Memo\nMeeting at 3 PM\nவணக்கம்"

        monkeypatch.setattr(pytesseract, "image_to_string", _mock_ocr)

        r_png = client.post(
            "/api/documents/upload?ocr_lang=eng+tam",
            files={"file": ("printed.png", png_bytes, "image/png")},
        )
        assert r_png.status_code == 201
        b_png = r_png.json()
        assert b_png["fileType"] == "png"
        assert b_png["sha256"] == hashlib.sha256(png_bytes).hexdigest()
        assert b_png["extracted"]["ocrUsed"] is True
        assert b_png["extracted"]["pages"][0]["text"] == "Printed Note Line 1\nPrinted Note Line 2"
        assert any("may contain errors" in w.lower() for w in b_png["extracted"]["warnings"])

        r_jpg = client.post(
            "/api/documents/upload?ocr_lang=eng+tam",
            files={"file": ("handwritten.jpeg", jpg_bytes, "image/jpeg")},
        )
        assert r_jpg.status_code == 201
        b_jpg = r_jpg.json()
        assert b_jpg["fileType"] == "jpeg"
        assert b_jpg["sha256"] == hashlib.sha256(jpg_bytes).hexdigest()
        assert "Handwritten Memo\nMeeting at 3 PM\nவணக்கம்" == b_jpg["extracted"]["pages"][0]["text"]
        assert seen_langs == ["eng+tam", "eng+tam"]

        # Verify original files on disk still match original SHA-256
        stored_hashes = {
            hashlib.sha256(f.read_bytes()).hexdigest()
            for f in (tmp_path / "workspace_documents").iterdir()
        }
        assert hashlib.sha256(png_bytes).hexdigest() in stored_hashes
        assert hashlib.sha256(jpg_bytes).hexdigest() in stored_hashes
    finally:
        fastapi_app.dependency_overrides.pop(get_document_processor, None)
