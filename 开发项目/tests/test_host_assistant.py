from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import fitz
import httpx
from docx import Document
from fastapi.testclient import TestClient
import pytest

from app import database, host_assistant
from app.config import settings
from app.docx_engine import export_host_script
from app import main as main_module
from app.main import app
from app.schemas import HostGenerateRequest
from app.security import protect_text, unprotect_text
from test_generation import sample_meeting


def _save_meeting() -> dict:
    meeting = sample_meeting()
    company = database.insert_record("companies", meeting["company_snapshot"])
    meeting["company_id"] = company["id"]
    return database.insert_record("meetings", meeting, foreign={"company_id": company["id"]}, status="draft")


def test_windows_encryption_round_trip_and_ciphertext_hides_plaintext():
    encrypted = protect_text("高度敏感的议案正文")
    assert "高度敏感".encode("utf-8") not in encrypted
    assert unprotect_text(encrypted) == "高度敏感的议案正文"


def test_base_url_security_rules():
    assert host_assistant.validate_base_url("https://api.example.com/v1/") == "https://api.example.com/v1"
    assert host_assistant.validate_base_url("http://127.0.0.1:8000/v1") == "http://127.0.0.1:8000/v1"
    with pytest.raises(ValueError):
        host_assistant.validate_base_url("http://api.example.com/v1")
    with pytest.raises(ValueError):
        host_assistant.validate_base_url("https://user:password@api.example.com/v1")


def test_docx_txt_and_text_pdf_extraction():
    doc = Document()
    doc.add_paragraph("董事会议案正文")
    buffer = io.BytesIO()
    doc.save(buffer)
    assert host_assistant.extract_file("议案.docx", buffer.getvalue())[1] == "董事会议案正文"
    assert host_assistant.extract_file("议案.txt", "预算增长原因".encode("utf-8"))[1] == "预算增长原因"

    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "Text proposal with enough searchable content for extraction.")
    assert "Text proposal" in host_assistant.extract_file("proposal.pdf", pdf.tobytes())[1]

    scanned = fitz.open()
    scanned.new_page()
    with pytest.raises(ValueError, match="OCR"):
        host_assistant.extract_file("scan.pdf", scanned.tobytes())


def test_invalid_ai_json_is_repaired_once(monkeypatch):
    responses = iter([
        "不是 JSON",
        json.dumps({"summary": "精华", "host_text": "请各位董事审议。", "uncertainties": [], "source_chunk_ids": ["S1"]}, ensure_ascii=False),
    ])
    monkeypatch.setattr(host_assistant, "call_chat", lambda *_args, **_kwargs: next(responses))
    result = host_assistant.generate_result("测试议案", "测试正文", "", "", "标准")
    assert result.summary == "精华"
    assert result.source_chunk_ids == ["S1"]


def test_compatible_api_retries_rate_limit(monkeypatch):
    host_assistant.update_ai_settings({
        "provider_name": "Retry mock", "base_url": "https://retry.example/v1", "api_key": "test-key",
        "model": "mock", "temperature": 0.2, "timeout_seconds": 10,
    })
    responses = iter([429, 200])

    class FakeClient:
        def __init__(self, **_kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *_args): return None
        def post(self, url, **_kwargs):
            status = next(responses)
            request = httpx.Request("POST", url)
            return httpx.Response(status, request=request, json={"choices": [{"message": {"content": "{\"ok\":true}"}}]})

    monkeypatch.setattr(host_assistant.httpx, "Client", FakeClient)
    monkeypatch.setattr(host_assistant.time, "sleep", lambda *_args: None)
    assert host_assistant.call_chat([{"role": "user", "content": "test"}]) == '{"ok":true}'


def test_partial_generation_job_keeps_successful_item(monkeypatch):
    meeting = _save_meeting()
    job = database.insert_record("host_jobs", {"items": [], "error": ""}, foreign={"meeting_id": meeting["id"]}, status="queued")

    def fake_generate(title, *_args):
        if "预算" in title:
            raise RuntimeError("模拟限流")
        return host_assistant.AIResult(summary="精华", host_text="口播稿", uncertainties=[], source_chunk_ids=["S1"])

    monkeypatch.setattr(host_assistant, "generate_result", fake_generate)
    request = HostGenerateRequest.model_validate({"items": [
        {"proposal_key": "1", "title": "研发议案", "preview_text": "正文一"},
        {"proposal_key": "2", "title": "预算议案", "preview_text": "正文二"},
    ]})
    main_module._run_host_job(job["id"], meeting["id"], request)
    saved = database.get_record("host_jobs", job["id"])
    assert saved and saved["status"] == "completed"
    assert [item["status"] for item in saved["items"]] == ["completed", "failed"]
    assert len(host_assistant.list_drafts(meeting["id"])) == 1


def test_attachment_draft_selection_and_word_export():
    meeting = _save_meeting()
    attachment = host_assistant.save_attachment(meeting["id"], "补充材料.txt", "text/plain", "补充材料正文".encode("utf-8"), "1")
    assert attachment["extracted_text"] == "补充材料正文"
    assert "补充材料正文".encode("utf-8") not in (host_assistant.ATTACHMENT_ROOT / next(host_assistant.ATTACHMENT_ROOT.glob("*.bin")).name).read_bytes()

    first = host_assistant.create_draft(meeting["id"], "1", {
        "title": "测试议案", "summary": "第一版", "host_text": "第一版主持词", "uncertainties": [], "source_chunk_ids": ["S1"], "source_text": "原文",
    })
    second = host_assistant.manual_edit_draft(first["id"], {
        "summary": "第二版", "host_text": "这是已确认的 AI 主持人口播稿。", "uncertainties": [], "source_chunk_ids": ["S1"],
    })
    host_assistant.select_draft(second["id"])
    saved = database.get_record("meetings", meeting["id"])
    assert saved is not None
    host_assistant.apply_selected_drafts(saved)
    target = export_host_script(saved)
    text = "\n".join(paragraph.text for table in Document(target).tables for row in table.rows for cell in row.cells for paragraph in cell.paragraphs)
    assert "这是已确认的 AI 主持人口播稿" in text
    assert "第一版主持词" not in text


def test_ai_settings_api_never_returns_key_and_backup_excludes_secret(tmp_path):
    with TestClient(app) as client:
        token = client.get("/api/session").json()["token"]
        response = client.put("/api/settings/ai", headers={"X-Session-Token": token}, json={
            "provider_name": "Mock provider", "base_url": "https://mock.example/v1", "api_key": "test-api-key-value",
            "model": "mock-model", "temperature": 0.2, "timeout_seconds": 120,
        })
        assert response.status_code == 200
        payload = response.json()
        assert payload["has_api_key"] is True
        assert "test-api-key-value" not in json.dumps(payload)
        assert "api_key" not in payload

    target = database.export_backup(tmp_path / "encrypted-backup.zip")
    with zipfile.ZipFile(target) as archive:
        assert "manifest.json" in archive.namelist()
        assert "board-docs.sqlite3.dpapi" in archive.namelist()
        assert "board-docs.sqlite3" not in archive.namelist()
        assert all("secret" not in name.lower() for name in archive.namelist())
        combined = b"".join(archive.read(name) for name in archive.namelist())
        assert b"test-api-key-value" not in combined
    database.restore_backup(target)
    assert database.get_metadata("ai_provider_name") == "Mock provider"
