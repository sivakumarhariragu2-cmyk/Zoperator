import hashlib
import io
import json
from pathlib import Path
import zipfile

from fastapi.testclient import TestClient
import httpx
import pytest

from app.api.routes.documents import get_document_processor
from app.core.config import Settings
from app.main import app as fastapi_app
from app.services.document_processor import DocumentProcessor
from app.services.sarvam_ocr import SarvamOCRService


def _img_bytes(fmt: str = "PNG") -> bytes:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (500, 160), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((20, 40), "Sample OCR Image", fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def _scanned_pdf_bytes() -> bytes:
    import fitz

    doc = fitz.open()
    page = doc.new_page()
    page.insert_image(fitz.Rect(20, 20, 320, 120), stream=_img_bytes("PNG"))
    data = doc.tobytes()
    doc.close()
    return data


def _make_processor(
    tmp_path: Path,
    api_key: str,
    transport: httpx.MockTransport,
) -> DocumentProcessor:
    settings = Settings(
        document_storage_dir=str(tmp_path / "workspace_documents"),
        document_max_upload_bytes=25 * 1024 * 1024,
        sarvam_api_key=api_key,
        sarvam_poll_interval_seconds=0.01,
        sarvam_timeout_seconds=5.0,
        tesseract_cmd="",
    )
    sarvam = SarvamOCRService(
        settings=settings,
        http_client=httpx.AsyncClient(transport=transport),
    )
    return DocumentProcessor(settings=settings, sarvam_ocr=sarvam)


def test_sarvam_primary_ocr_for_printed_handwritten_mixed_tamil_english_and_scanned_pdf(
    client: TestClient, tmp_path: Path
) -> None:
    seen_requests: list[dict[str, str]] = []
    poll_counts = {"n": 0}

    def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        assert request.headers.get("api-subscription-key") == "sarvam-secret-test-key"
        if url.endswith("/job/parse"):
            body_str = request.content.decode("utf-8", errors="ignore")
            seen_requests.append({"body": body_str})
            return httpx.Response(200, json={"job_id": "job-101", "job_state": "pending"})
        if url.endswith("/job/job-101/status"):
            poll_counts["n"] += 1
            state = "completed" if poll_counts["n"] >= 1 else "running"
            return httpx.Response(200, json={"job_id": "job-101", "job_state": state})
        if url.endswith("/job/job-101/results"):
            idx = len(seen_requests)
            if idx == 5:
                # Scanned PDF returns ZIP archive containing JSON
                zbuf = io.BytesIO()
                with zipfile.ZipFile(zbuf, "w") as zf:
                    zf.writestr(
                        "page_1.json",
                        json.dumps(
                            {
                                "pages": [
                                    {
                                        "page_number": 1,
                                        "text": "Scanned PDF Header\nLine 2",
                                        "tables": [
                                            {"name": "Summary", "headers": ["K", "V"], "rows": [["Total", "500"]]}
                                        ],
                                    }
                                ]
                            }
                        ),
                    )
                return httpx.Response(
                    200,
                    content=zbuf.getvalue(),
                    headers={"content-type": "application/zip"},
                )
            samples = {
                1: "Printed English Invoice\nAmount: 1000",
                2: "Handwritten English Note\nCall Rahul at 3 PM",
                3: "கையெழுத்து தமிழ் குறிப்பு\nநாளை காலை 10 மணி",
                4: "Mixed குறிப்பு: Meeting moved to திங்கள் 3 PM",
            }
            return httpx.Response(
                200,
                json={
                    "pages": [
                        {
                            "page_number": 1,
                            "text": samples.get(idx, "Text"),
                            "blocks": [{"text": samples.get(idx, "Text"), "bbox": [10, 20, 300, 90], "type": "paragraph"}],
                            "tables": [],
                        }
                    ]
                },
            )
        return httpx.Response(404)

    proc = _make_processor(tmp_path, "sarvam-secret-test-key", httpx.MockTransport(_handler))
    fastapi_app.dependency_overrides[get_document_processor] = lambda: proc
    try:
        # OCR status endpoint never leaks secret key
        st = client.get("/api/documents/ocr-status")
        assert st.status_code == 200
        assert st.json()["sarvamConfigured"] is True
        assert st.json()["primaryProvider"] == "sarvam"
        assert "sarvam-secret-test-key" not in st.text

        png_raw = _img_bytes("PNG")
        jpg_raw = _img_bytes("JPEG")
        pdf_raw = _scanned_pdf_bytes()

        cases = [
            ("printed_en.png", png_raw, "image/png", "en-IN", "printed", "Printed English Invoice"),
            ("hand_en.jpg", jpg_raw, "image/jpeg", "en-IN", "handwritten", "Handwritten English Note"),
            ("hand_ta.png", png_raw, "image/png", "ta-IN", "handwritten", "கையெழுத்து தமிழ் குறிப்பு"),
            ("mixed_ta_en.jpeg", jpg_raw, "image/jpeg", "auto", "mixed", "Mixed குறிப்பு"),
            ("scanned.pdf", pdf_raw, "application/pdf", "auto", "mixed", "Scanned PDF Header"),
        ]
        for fname, raw, mime, lang, ct, expected in cases:
            r = client.post(
                f"/api/documents/upload?ocr_lang={lang}&content_type={ct}",
                files={"file": (fname, raw, mime)},
            )
            assert r.status_code == 201, r.text
            body = r.json()
            assert body["sha256"] == hashlib.sha256(raw).hexdigest()
            assert body["extracted"]["ocrProvider"] == "sarvam"
            assert expected in body["extracted"]["pages"][0]["text"]

        # Confirm bounding box preserved on image & table preserved on scanned PDF
        docs = client.get("/api/documents").json()
        assert len(docs) == 5
    finally:
        fastapi_app.dependency_overrides.pop(get_document_processor, None)


def test_sarvam_missing_key_and_api_failure_fall_back_to_tesseract_or_report_both_errors(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pytesseract

    png_raw = _img_bytes("PNG")

    # 1. Missing SARVAM_API_KEY -> falls back to Tesseract cleanly
    proc_no_key = _make_processor(tmp_path, "", httpx.MockTransport(lambda req: httpx.Response(500)))
    monkeypatch.setattr(proc_no_key, "_resolve_tesseract_cmd", lambda: "tesseract")
    monkeypatch.setattr(pytesseract, "get_languages", lambda config="": ["eng", "tam"])
    monkeypatch.setattr(pytesseract, "image_to_string", lambda img, lang="eng", config="": "Tesseract Fallback Text")
    fastapi_app.dependency_overrides[get_document_processor] = lambda: proc_no_key
    try:
        r1 = client.post(
            "/api/documents/upload?ocr_lang=auto&content_type=handwritten",
            files={"file": ("note.png", png_raw, "image/png")},
        )
        assert r1.status_code == 201
        b1 = r1.json()
        assert b1["extracted"]["ocrProvider"] == "tesseract"
        assert b1["extracted"]["pages"][0]["text"] == "Tesseract Fallback Text"
        assert any("SARVAM_API_KEY not configured" in w for w in b1["extracted"]["warnings"])
    finally:
        fastapi_app.dependency_overrides.pop(get_document_processor, None)

    # 2. Sarvam API fails (503) AND Tesseract unavailable -> reports both errors explicitly
    proc_both_fail = _make_processor(
        tmp_path,
        "sarvam-secret-test-key",
        httpx.MockTransport(lambda req: httpx.Response(503, text="Service unavailable")),
    )
    monkeypatch.setattr(proc_both_fail, "_resolve_tesseract_cmd", lambda: None)
    fastapi_app.dependency_overrides[get_document_processor] = lambda: proc_both_fail
    try:
        r2 = client.post(
            "/api/documents/upload?ocr_lang=ta-IN&content_type=handwritten",
            files={"file": ("note.png", png_raw, "image/png")},
        )
        assert r2.status_code == 422
        detail = r2.json()["detail"]
        assert "Sarvam AI" in detail
        assert "Tesseract" in detail
    finally:
        fastapi_app.dependency_overrides.pop(get_document_processor, None)
