from __future__ import annotations

import hashlib
import io
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import fitz
import httpx
from docx import Document
from pydantic import BaseModel, Field, ValidationError

from . import database
from .config import settings
from .security import load_secret, masked_secret, protect_bytes, protect_text, save_secret, unprotect_bytes, unprotect_text


MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_FILES = 20
API_KEY_PATH = settings.data_dir / "secrets" / "ai-api-key.bin"
ATTACHMENT_ROOT = settings.data_dir / "host-attachments"


class AIResult(BaseModel):
    summary: str = Field(min_length=1)
    host_text: str = Field(min_length=1)
    uncertainties: list[str] = Field(default_factory=list)
    source_chunk_ids: list[str] = Field(default_factory=list)


def get_ai_settings() -> dict[str, Any]:
    try:
        key = load_secret(API_KEY_PATH)
    except Exception:
        key = ""
    return {
        "provider_name": database.get_metadata("ai_provider_name", "OpenAI compatible"),
        "base_url": database.get_metadata("ai_base_url", "https://api.openai.com/v1"),
        "model": database.get_metadata("ai_model", "gpt-4.1-mini"),
        "temperature": float(database.get_metadata("ai_temperature", "0.2")),
        "timeout_seconds": int(database.get_metadata("ai_timeout_seconds", "120")),
        "has_api_key": bool(key),
        "api_key_masked": masked_secret(key),
    }


def validate_base_url(value: str) -> str:
    value = value.strip().rstrip("/")
    parsed = urlparse(value)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Base URL 不允许包含账号、密码、查询参数或片段")
    host = (parsed.hostname or "").lower()
    local = host in {"localhost", "127.0.0.1", "::1"}
    if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
        raise ValueError("Base URL 必须使用 HTTPS；仅 localhost/127.0.0.1 可使用 HTTP")
    if not host:
        raise ValueError("Base URL 格式无效")
    return value


def update_ai_settings(data: dict[str, Any]) -> dict[str, Any]:
    base_url = validate_base_url(str(data.get("base_url") or ""))
    provider = str(data.get("provider_name") or "").strip() or "OpenAI compatible"
    model = str(data.get("model") or "").strip()
    if not model:
        raise ValueError("模型名称不能为空")
    temperature = float(data.get("temperature", 0.2))
    timeout = int(data.get("timeout_seconds", 120))
    if not 0 <= temperature <= 2:
        raise ValueError("温度必须在 0 到 2 之间")
    if not 5 <= timeout <= 600:
        raise ValueError("请求超时必须在 5 到 600 秒之间")
    database.set_metadata("ai_provider_name", provider)
    database.set_metadata("ai_base_url", base_url)
    database.set_metadata("ai_model", model)
    database.set_metadata("ai_temperature", str(temperature))
    database.set_metadata("ai_timeout_seconds", str(timeout))
    if data.get("clear_api_key"):
        API_KEY_PATH.unlink(missing_ok=True)
    elif str(data.get("api_key") or "").strip():
        save_secret(API_KEY_PATH, str(data["api_key"]).strip())
    return get_ai_settings()


def _chat_url(base_url: str) -> str:
    return base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"


def provider_fingerprint(ai: dict[str, Any] | None = None) -> str:
    ai = ai or get_ai_settings()
    raw = f"{ai['provider_name']}\n{ai['base_url']}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def has_consent(ai: dict[str, Any] | None = None) -> bool:
    fingerprint = provider_fingerprint(ai)
    with database.connection() as conn:
        return conn.execute("SELECT 1 FROM ai_consents WHERE fingerprint=?", (fingerprint,)).fetchone() is not None


def record_consent(ai: dict[str, Any] | None = None) -> None:
    fingerprint = provider_fingerprint(ai)
    with database.connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO ai_consents(fingerprint, confirmed_at) VALUES(?,?)",
            (fingerprint, database.utc_now()),
        )


def call_chat(messages: list[dict[str, str]], *, json_mode: bool = True) -> str:
    ai = get_ai_settings()
    key = load_secret(API_KEY_PATH)
    if not key:
        raise RuntimeError("尚未设置 API Key")
    payload: dict[str, Any] = {
        "model": ai["model"],
        "messages": messages,
        "temperature": ai["temperature"],
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with httpx.Client(timeout=ai["timeout_seconds"], follow_redirects=False) as client:
                response = client.post(_chat_url(ai["base_url"]), headers=headers, json=payload)
            if response.status_code == 400 and json_mode and "response_format" in payload:
                payload.pop("response_format", None)
                continue
            if response.status_code == 429 or response.status_code >= 500:
                raise RuntimeError(f"AI 服务暂时不可用（HTTP {response.status_code}）")
            response.raise_for_status()
            body = response.json()
            return str(body["choices"][0]["message"]["content"])
        except (httpx.TimeoutException, httpx.TransportError, RuntimeError, KeyError, ValueError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(0.25 * (attempt + 1))
    raise RuntimeError(f"AI 请求失败：{last_error}")


def test_connection() -> dict[str, Any]:
    content = call_chat(
        [{"role": "user", "content": "请仅返回 JSON：{\"ok\":true}"}], json_mode=True
    )
    return {"ok": True, "message": "连接成功", "response_preview": content[:80]}


def _extract_json(raw: str) -> AIResult:
    raw = raw.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", raw, re.S)
    if fenced:
        raw = fenced.group(1)
    elif not raw.startswith("{"):
        match = re.search(r"\{.*\}", raw, re.S)
        if match:
            raw = match.group(0)
    return AIResult.model_validate_json(raw)


def _proposal_plain_text(body: dict[str, Any]) -> str:
    paragraphs: list[str] = []

    def walk(node: Any, current: list[str]) -> None:
        if isinstance(node, dict):
            if node.get("type") == "text":
                current.append(str(node.get("text") or ""))
            children = node.get("content")
            if isinstance(children, list):
                local: list[str] = []
                for child in children:
                    walk(child, local)
                if node.get("type") in {"paragraph", "heading", "listItem"} and local:
                    paragraphs.append("".join(local).strip())
                else:
                    current.extend(local)
        elif isinstance(node, list):
            for child in node:
                walk(child, current)

    walk(body, [])
    return "\n".join(item for item in paragraphs if item)


def _board_proposals(meeting: dict[str, Any]) -> list[dict[str, Any]]:
    proposals_by_type = meeting.get("proposals_by_type") or {}
    if "board" in proposals_by_type:
        return proposals_by_type["board"]
    return meeting.get("proposals") or []


def proposal_source(meeting: dict[str, Any], proposal_key: str) -> tuple[str, str]:
    for index, proposal in enumerate(_board_proposals(meeting), start=1):
        key = str(proposal.get("order") or index)
        if key == proposal_key:
            return str(proposal.get("title") or f"议案{key}"), _proposal_plain_text(proposal.get("body_json") or {})
    raise KeyError("未找到对应议案")


def extract_file(filename: str, content: bytes) -> tuple[str, str]:
    suffix = Path(filename).suffix.lower()
    if suffix == ".docx":
        doc = Document(io.BytesIO(content))
        blocks = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                text = "\t".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if text:
                    blocks.append(text)
        result = "\n".join(blocks)
        kind = "docx"
    elif suffix == ".pdf":
        with fitz.open(stream=content, filetype="pdf") as pdf:
            result = "\n".join(page.get_text("text").strip() for page in pdf).strip()
        kind = "pdf"
        if len(re.sub(r"\s+", "", result)) < 30:
            raise ValueError("该 PDF 未提取到有效文字，可能是扫描件。请先 OCR 后重新上传。")
    elif suffix == ".txt":
        kind = "txt"
        try:
            result = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            result = content.decode("gb18030")
    else:
        raise ValueError("仅支持 DOCX、文字型 PDF 和 TXT 文件")
    if not result.strip():
        raise ValueError("文件中没有可用正文")
    return kind, result.strip()


def save_attachment(meeting_id: int, filename: str, content_type: str, content: bytes, proposal_key: str = "") -> dict[str, Any]:
    if len(content) > MAX_FILE_BYTES:
        raise ValueError("单个文件不能超过 25MB")
    kind, extracted = extract_file(filename, content)
    ATTACHMENT_ROOT.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}.bin"
    path = ATTACHMENT_ROOT / stored_name
    path.write_bytes(protect_bytes(content))
    metadata = {
        "filename": Path(filename).name,
        "content_type": content_type,
        "kind": kind,
        "byte_size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "extracted_text": extracted,
        "proposal_key": proposal_key,
    }
    now = database.utc_now()
    with database.connection() as conn:
        cursor = conn.execute(
            "INSERT INTO host_attachments(meeting_id,payload_blob,encrypted_path,created_at,updated_at) VALUES(?,?,?,?,?)",
            (meeting_id, protect_text(json.dumps(metadata, ensure_ascii=False)), stored_name, now, now),
        )
        attachment_id = int(cursor.lastrowid)
    return {"id": attachment_id, "meeting_id": meeting_id, **metadata, "extracted_text": extracted}


def _decode_attachment(row: Any, include_text: bool = True) -> dict[str, Any]:
    metadata = json.loads(unprotect_text(bytes(row["payload_blob"])))
    if not include_text:
        metadata.pop("extracted_text", None)
    return {"id": row["id"], "meeting_id": row["meeting_id"], "created_at": row["created_at"], **metadata}


def list_attachments(meeting_id: int, include_text: bool = True) -> list[dict[str, Any]]:
    with database.connection() as conn:
        rows = conn.execute("SELECT * FROM host_attachments WHERE meeting_id=? ORDER BY id", (meeting_id,)).fetchall()
    return [_decode_attachment(row, include_text) for row in rows]


def get_attachment(attachment_id: int) -> dict[str, Any] | None:
    with database.connection() as conn:
        row = conn.execute("SELECT * FROM host_attachments WHERE id=?", (attachment_id,)).fetchone()
    return _decode_attachment(row) if row else None


def delete_attachment(meeting_id: int, attachment_id: int) -> bool:
    with database.connection() as conn:
        row = conn.execute("SELECT encrypted_path FROM host_attachments WHERE id=? AND meeting_id=?", (attachment_id, meeting_id)).fetchone()
        if not row:
            return False
        conn.execute("DELETE FROM host_attachments WHERE id=?", (attachment_id,))
    (ATTACHMENT_ROOT / row["encrypted_path"]).unlink(missing_ok=True)
    return True


def delete_meeting_attachments(meeting_id: int) -> None:
    with database.connection() as conn:
        rows = conn.execute("SELECT id FROM host_attachments WHERE meeting_id=?", (meeting_id,)).fetchall()
    for row in rows:
        delete_attachment(meeting_id, int(row["id"]))


def _chunks(text: str, size: int = 10000, overlap: int = 500) -> list[tuple[str, str]]:
    if len(text) <= size:
        return [("S1", text)]
    chunks = []
    start = 0
    while start < len(text):
        chunks.append((f"S{len(chunks)+1}", text[start:start + size]))
        if start + size >= len(text):
            break
        start += size - overlap
    return chunks


def generate_result(title: str, source: str, global_instruction: str, instruction: str, target_length: str) -> AIResult:
    chunks = _chunks(source)
    if len(chunks) > 2:
        condensed: list[tuple[str, str]] = []
        for chunk_id, text in chunks:
            raw = call_chat([
                {"role": "system", "content": "只提炼原文已有事实，不补充内容；只输出 JSON。"},
                {"role": "user", "content": (
                    f"提炼议案《{title}》材料片段 [{chunk_id}]，返回 summary、host_text、uncertainties、source_chunk_ids；"
                    f"host_text 暂与 summary 相同，source_chunk_ids 只填 {chunk_id}。\n\n{text}"
                )},
            ])
            try:
                mapped = _extract_json(raw)
            except Exception:
                repaired = call_chat([
                    {"role": "system", "content": "修复为含 summary、host_text、uncertainties、source_chunk_ids 的有效 JSON，只输出 JSON。"},
                    {"role": "user", "content": raw},
                ])
                mapped = _extract_json(repaired)
            uncertainty_text = "；".join(mapped.uncertainties)
            condensed.append((chunk_id, f"{mapped.summary}\n不确定事项：{uncertainty_text}" if uncertainty_text else mapped.summary))
        source_text = "\n\n".join(f"[{chunk_id}]\n{text}" for chunk_id, text in condensed)
    else:
        source_text = "\n\n".join(f"[{chunk_id}]\n{text}" for chunk_id, text in chunks)
    prompt = f"""你是上市公司董事会主持词编辑助手。根据材料为议案《{title}》生成主持内容。
目标长度：{target_length or '标准'}。
整体要求：{global_instruction or '无'}。
单项要求：{instruction or '无'}。
规则：只总结材料已有内容；不得补充材料中没有的数字、日期、人物、原因、结论或表决结果；不确定处列入 uncertainties；source_chunk_ids 只能使用材料片段编号。母议案只写衔接说明。
严格返回 JSON 对象，字段为 summary、host_text、uncertainties、source_chunk_ids。

材料：
{source_text}"""
    messages = [
        {"role": "system", "content": "你只输出有效 JSON，不输出 Markdown。"},
        {"role": "user", "content": prompt},
    ]
    raw = call_chat(messages)
    try:
        result = _extract_json(raw)
    except (ValidationError, ValueError, json.JSONDecodeError):
        repaired = call_chat([
            {"role": "system", "content": "修复为有效 JSON，只输出 JSON。不得新增原回复没有的事实。"},
            {"role": "user", "content": raw},
        ])
        result = _extract_json(repaired)
    valid_ids = {chunk_id for chunk_id, _ in chunks}
    result.source_chunk_ids = [chunk_id for chunk_id in result.source_chunk_ids if chunk_id in valid_ids]
    if not result.source_chunk_ids:
        result.source_chunk_ids = [chunk_id for chunk_id, _ in chunks]
    return result


def create_draft(meeting_id: int, proposal_key: str, payload: dict[str, Any], parent_id: int | None = None) -> dict[str, Any]:
    with database.connection() as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(version),0) FROM host_drafts WHERE meeting_id=? AND proposal_key=?",
            (meeting_id, proposal_key),
        ).fetchone()
        version = int(row[0]) + 1
        now = database.utc_now()
        cursor = conn.execute(
            "INSERT INTO host_drafts(meeting_id,proposal_key,version,parent_id,selected,payload_blob,created_at,updated_at) VALUES(?,?,?,?,0,?,?,?)",
            (meeting_id, proposal_key, version, parent_id, protect_text(json.dumps(payload, ensure_ascii=False)), now, now),
        )
        draft_id = int(cursor.lastrowid)
    return get_draft(draft_id) or {}


def _decode_draft(row: Any) -> dict[str, Any]:
    payload = json.loads(unprotect_text(bytes(row["payload_blob"])))
    return {
        "id": row["id"], "meeting_id": row["meeting_id"], "proposal_key": row["proposal_key"],
        "version": row["version"], "parent_id": row["parent_id"], "selected": bool(row["selected"]),
        "created_at": row["created_at"], **payload,
    }


def get_draft(draft_id: int) -> dict[str, Any] | None:
    with database.connection() as conn:
        row = conn.execute("SELECT * FROM host_drafts WHERE id=?", (draft_id,)).fetchone()
    return _decode_draft(row) if row else None


def list_drafts(meeting_id: int) -> list[dict[str, Any]]:
    with database.connection() as conn:
        rows = conn.execute("SELECT * FROM host_drafts WHERE meeting_id=? ORDER BY proposal_key,version DESC", (meeting_id,)).fetchall()
    return [_decode_draft(row) for row in rows]


def select_draft(draft_id: int) -> dict[str, Any]:
    draft = get_draft(draft_id)
    if not draft:
        raise KeyError("主持词版本不存在")
    with database.connection() as conn:
        conn.execute("UPDATE host_drafts SET selected=0 WHERE meeting_id=? AND proposal_key=?", (draft["meeting_id"], draft["proposal_key"]))
        conn.execute("UPDATE host_drafts SET selected=1,updated_at=? WHERE id=?", (database.utc_now(), draft_id))
    return get_draft(draft_id) or draft


def revise_draft(draft_id: int, instruction: str) -> dict[str, Any]:
    draft = get_draft(draft_id)
    if not draft:
        raise KeyError("主持词版本不存在")
    current = json.dumps({key: draft.get(key) for key in ("summary", "host_text", "uncertainties", "source_chunk_ids")}, ensure_ascii=False)
    raw = call_chat([
        {"role": "system", "content": "你是董事会主持词编辑助手。只修改当前议案，禁止新增事实，只输出规定 JSON。"},
        {"role": "user", "content": f"当前版本：{current}\n修改要求：{instruction}\n返回 summary、host_text、uncertainties、source_chunk_ids。"},
    ])
    result = _extract_json(raw)
    payload = result.model_dump()
    payload.update({"title": draft.get("title", ""), "source_text": draft.get("source_text", ""), "instruction": instruction})
    return create_draft(draft["meeting_id"], draft["proposal_key"], payload, draft_id)


def manual_edit_draft(draft_id: int, data: dict[str, Any]) -> dict[str, Any]:
    draft = get_draft(draft_id)
    if not draft:
        raise KeyError("主持词版本不存在")
    payload = {**draft, **data, "manual_edit": True}
    for key in ("id", "meeting_id", "proposal_key", "version", "parent_id", "selected", "created_at"):
        payload.pop(key, None)
    return create_draft(draft["meeting_id"], draft["proposal_key"], payload, draft_id)


def apply_selected_drafts(meeting: dict[str, Any]) -> dict[str, Any]:
    meeting_id = meeting.get("id")
    if not meeting_id:
        return meeting
    selected = {draft["proposal_key"]: draft for draft in list_drafts(int(meeting_id)) if draft["selected"]}
    proposal_groups = [_board_proposals(meeting)]
    root_proposals = meeting.get("proposals") or []
    if root_proposals is not proposal_groups[0]:
        proposal_groups.append(root_proposals)
    for proposals in proposal_groups:
        for index, proposal in enumerate(proposals, start=1):
            key = str(proposal.get("order") or index)
            if key in selected:
                proposal["host_script_text"] = selected[key].get("host_text", "")
    return meeting
