from __future__ import annotations

import asyncio
import base64
import json
import os
import secrets
import shutil
import sqlite3
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from . import database
from .config import settings
from .docx_engine import export_host_script, generate_meeting_package
from . import host_assistant
from . import shareholder_meeting
from .providers import ProviderError, infer_director_kind, preview_personnel, search_companies
from .schemas import (
    BackupRequest,
    AISettingsInput,
    CompanyInput,
    MeetingInput,
    OutputDirectoryRequest,
    PersonInput,
    PersonnelConfirmRequest,
    PersonnelOrderInput,
    PersonnelPreviewRequest,
    HostDraftEditRequest,
    HostGenerateRequest,
    HostReviseRequest,
    ShareholderMeetingInput,
    ShareholderRestoreRequest,
)
from .template_manifest import verify_templates
from .validation import validate_meeting


def _require_session(token: str | None) -> None:
    if token != settings.session_token:
        raise HTTPException(status_code=403, detail="本地会话令牌无效，请刷新应用。")


def _server_authorized(request: Request) -> bool:
    if not settings.server_mode:
        return True
    authorization = request.headers.get("Authorization", "")
    if not authorization.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(authorization[6:], validate=True).decode("utf-8")
        username, password = decoded.split(":", 1)
    except (ValueError, UnicodeDecodeError):
        return False
    return secrets.compare_digest(username, settings.server_username) and secrets.compare_digest(
        password, settings.server_password
    )


async def _daily_backup_loop() -> None:
    while True:
        await asyncio.sleep(60 * 60)
        await asyncio.to_thread(database.create_daily_backup)


def _normalize_person(row: dict[str, Any]) -> dict[str, Any]:
    """Backfill director subtype for records saved before the field existed."""
    categories = row.get("categories") or []
    if "director" in categories and not row.get("director_kind"):
        row["director_kind"] = infer_director_kind(row.get("roles") or [], True)
    return row


def _list_people(company_id: int) -> list[dict[str, Any]]:
    return [
        _normalize_person(row)
        for row in database.list_records("people", "company_id=?", (company_id,))
    ]


def _fail_interrupted_generation_jobs() -> None:
    """Close jobs whose daemon worker disappeared with the previous app process."""
    for job in database.list_records(
        "generation_jobs", "status IN (?, ?)", ("queued", "running")
    ):
        database.update_record(
            "generation_jobs",
            job["id"],
            {
                "result": None,
                "error": "上次生成任务因程序关闭而中断，请重新点击生成。",
                "progress": {"stage": "failed", "message": "上次生成任务已中断。"},
            },
            status="failed",
        )
    for job in database.list_records("host_jobs", "status IN (?, ?)", ("queued", "running")):
        database.update_record(
            "host_jobs",
            job["id"],
            {"items": job.get("items") or [], "error": "上次 AI 任务因程序关闭而中断，可从现有版本继续生成。"},
            status="failed",
        )
    for job in database.list_records(
        "shareholder_generation_jobs", "status IN (?, ?)", ("queued", "running")
    ):
        database.update_record(
            "shareholder_generation_jobs",
            job["id"],
            {"result": None, "error": "上次股东会文件生成因程序关闭而中断，请重新生成。",
             "progress": {"stage": "failed", "message": "上次生成任务已中断。"}},
            status="failed",
        )


@asynccontextmanager
async def lifespan(_: FastAPI):
    database.initialize_database()
    _fail_interrupted_generation_jobs()
    backup_task = asyncio.create_task(_daily_backup_loop()) if settings.server_mode else None
    try:
        yield
    finally:
        if backup_task:
            backup_task.cancel()
            try:
                await backup_task
            except asyncio.CancelledError:
                pass


app = FastAPI(
    title="公司治理文件助手",
    version="1.1.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)


@app.middleware("http")
async def server_basic_auth(request: Request, call_next):
    if not _server_authorized(request):
        return Response(
            status_code=401,
            content="需要服务器管理员账号和密码。",
            media_type="text/plain; charset=utf-8",
            headers={"WWW-Authenticate": 'Basic realm="Corporate Governance File Assistant"'},
        )
    return await call_next(request)


@app.get("/api/session")
def session() -> dict[str, str]:
    return {"token": settings.session_token}


@app.get("/api/health")
def health() -> dict[str, Any]:
    word_paths = [
        Path(r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE"),
        Path(r"C:\Program Files (x86)\Microsoft Office\root\Office16\WINWORD.EXE"),
    ]
    return {
        "ok": True,
        "data_dir": str(settings.data_dir),
        "output_root": str(database.current_output_root()),
        "template_dir": str(settings.template_dir),
        "template_errors": verify_templates(settings.template_dir, True),
        "word_available": any(path.exists() for path in word_paths),
        "frontend_built": (settings.frontend_dist / "index.html").exists(),
        "server_mode": settings.server_mode,
        "backup_dir": str(settings.backup_dir),
    }


@app.get("/api/companies/search")
async def company_search(q: str = Query(min_length=1)) -> list[dict[str, Any]]:
    try:
        return await search_companies(q)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"公司检索失败：{exc}") from exc


@app.get("/api/companies")
def companies() -> list[dict[str, Any]]:
    rows = database.list_records("companies")
    for row in rows:
        row["people"] = _list_people(row["id"])
    return rows


@app.post("/api/companies")
def create_company(
    body: CompanyInput,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    return database.insert_record("companies", body.model_dump(mode="json"))


@app.get("/api/companies/{company_id}")
def company(company_id: int) -> dict[str, Any]:
    row = database.get_record("companies", company_id)
    if not row:
        raise HTTPException(404, "公司不存在")
    row["people"] = _list_people(company_id)
    row["snapshots"] = database.list_records(
        "personnel_snapshots", "company_id=?", (company_id,)
    )
    return row


@app.put("/api/companies/{company_id}")
def update_company(
    company_id: int,
    body: CompanyInput,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    row = database.update_record("companies", company_id, body.model_dump(mode="json"))
    if not row:
        raise HTTPException(404, "公司不存在")
    return row


@app.delete("/api/companies/{company_id}")
def remove_company(
    company_id: int,
    x_session_token: str | None = Header(default=None),
) -> dict[str, bool]:
    _require_session(x_session_token)
    try:
        deleted = database.delete_record("companies", company_id)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "该公司已有会议记录，不能删除。") from exc
    return {"deleted": deleted}


@app.get("/api/companies/{company_id}/people")
def people(company_id: int) -> list[dict[str, Any]]:
    return _list_people(company_id)


@app.post("/api/companies/{company_id}/people")
def create_person(
    company_id: int,
    body: PersonInput,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    if not database.get_record("companies", company_id):
        raise HTTPException(404, "公司不存在")
    return database.insert_record(
        "people",
        body.model_dump(mode="json", exclude={"id", "company_id"}),
        foreign={"company_id": company_id},
    )


@app.put("/api/people/{person_id}")
def update_person(
    person_id: int,
    body: PersonInput,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    row = database.update_record(
        "people", person_id, body.model_dump(mode="json", exclude={"id", "company_id"})
    )
    if not row:
        raise HTTPException(404, "人员不存在")
    return row


@app.put("/api/companies/{company_id}/people-order")
def update_people_order(
    company_id: int,
    body: PersonnelOrderInput,
    x_session_token: str | None = Header(default=None),
) -> list[dict[str, Any]]:
    _require_session(x_session_token)
    current = _list_people(company_id)
    current_by_id = {int(person["id"]): person for person in current}
    requested_ids = body.person_ids
    if len(requested_ids) != len(set(requested_ids)):
        raise HTTPException(400, "人员排序中存在重复人员。")
    if set(requested_ids) != set(current_by_id):
        raise HTTPException(400, "人员排序名单与当前公司人员名册不一致，请刷新后重试。")

    payload_fields = set(PersonInput.model_fields) - {"id", "company_id"}
    updated: list[dict[str, Any]] = []
    for sort_order, person_id in enumerate(requested_ids, start=1):
        person = current_by_id[person_id]
        payload = {field: person.get(field) for field in payload_fields}
        payload["sort_order"] = sort_order
        row = database.update_record("people", person_id, payload)
        if row:
            updated.append(row)
    return updated


@app.delete("/api/people/{person_id}")
def remove_person(
    person_id: int,
    x_session_token: str | None = Header(default=None),
) -> dict[str, bool]:
    _require_session(x_session_token)
    return {"deleted": database.delete_record("people", person_id)}


@app.post("/api/companies/{company_id}/personnel-preview")
async def personnel_preview(
    company_id: int,
    body: PersonnelPreviewRequest,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    current = _list_people(company_id)
    try:
        preview = await preview_personnel(body.stock_code, body.exchange)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"人员检索失败：{exc}") from exc
    current_map = {row["name"]: row for row in current}
    incoming_map = {row["name"]: row for row in preview["people"]}
    preview["diff"] = {
        "added": [name for name in incoming_map if name not in current_map],
        "possibly_removed": [name for name in current_map if name not in incoming_map],
        "changed": [
            name
            for name in incoming_map.keys() & current_map.keys()
            if any(
                incoming_map[name].get(field) != current_map[name].get(field)
                for field in ("roles", "director_kind", "committee_memberships", "committee_chairs")
            )
        ],
    }
    return preview


@app.post("/api/companies/{company_id}/personnel-confirm")
def personnel_confirm(
    company_id: int,
    body: PersonnelConfirmRequest,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    company_row = database.get_record("companies", company_id)
    if not company_row:
        raise HTTPException(404, "公司不存在")
    database.insert_snapshot(
        company_id,
        "confirmed_network_preview",
        body.model_dump(mode="json"),
    )
    with database.connection() as conn:
        conn.execute("DELETE FROM people WHERE company_id=?", (company_id,))
    saved_people = [
        database.insert_record(
            "people",
            person.model_dump(mode="json", exclude={"id", "company_id"}),
            foreign={"company_id": company_id},
        )
        for person in body.people
    ]
    payload = {
        key: value
        for key, value in company_row.items()
        if key not in {"id", "created_at", "updated_at"}
    }
    payload.update(body.company_updates)
    database.update_record("companies", company_id, payload)
    return {"company": database.get_record("companies", company_id), "people": saved_people}


@app.get("/api/meetings")
def meetings(company_id: int | None = None) -> list[dict[str, Any]]:
    if company_id is None:
        return database.list_records("meetings")
    return database.list_records("meetings", "company_id=?", (company_id,))


@app.post("/api/meetings")
def create_meeting(
    body: MeetingInput,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    return database.insert_record(
        "meetings",
        body.model_dump(mode="json"),
        foreign={"company_id": body.company_id},
        status="draft",
    )


@app.get("/api/meetings/{meeting_id}")
def meeting(meeting_id: int) -> dict[str, Any]:
    row = database.get_record("meetings", meeting_id)
    if not row:
        raise HTTPException(404, "会议不存在")
    return row


@app.put("/api/meetings/{meeting_id}")
def update_meeting(
    meeting_id: int,
    body: MeetingInput,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    current = database.get_record("meetings", meeting_id)
    if not current:
        raise HTTPException(404, "会议不存在")
    if current.get("status") == "generated":
        raise HTTPException(409, "已生成会议是不可变快照，请复制后再修改。")
    row = database.update_record(
        "meetings", meeting_id, body.model_dump(mode="json"), status="draft"
    )
    return row or {}


@app.delete("/api/meetings/{meeting_id}")
def remove_meeting(
    meeting_id: int,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    row = database.get_record("meetings", meeting_id)
    if not row:
        raise HTTPException(404, "会议资料不存在")

    generated = row.get("generated_result") or {}
    output_root = database.current_output_root().resolve()
    removable: list[Path] = []
    for key in ("output_dir", "zip_path"):
        raw_path = generated.get(key)
        if not raw_path:
            continue
        candidate = Path(raw_path).resolve()
        try:
            candidate.relative_to(output_root)
        except ValueError:
            continue
        removable.append(candidate)

    host_assistant.delete_meeting_attachments(meeting_id)
    deleted = database.delete_record("meetings", meeting_id)
    if not deleted:
        raise HTTPException(404, "会议资料不存在")
    for path in removable:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    return {
        "deleted": True,
        "removed_files": [str(path) for path in removable],
    }


@app.post("/api/meetings/{meeting_id}/clone")
def clone_meeting(
    meeting_id: int,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    current = database.get_record("meetings", meeting_id)
    if not current:
        raise HTTPException(404, "会议不存在")
    payload = {
        key: value
        for key, value in current.items()
        if key not in {"id", "status", "created_at", "updated_at", "company_id"}
    }
    payload["proposals"] = []
    payload["proposals_by_type"] = {}
    for item in payload.get("attendance") or []:
        item["status"] = "onsite"
        item["proxy_person_id"] = None
        item["proxy_person_name"] = ""
    return database.insert_record(
        "meetings",
        payload,
        foreign={"company_id": current["company_id"]},
        status="draft",
    )


@app.post("/api/meetings/{meeting_id}/copy-for-edit")
def copy_meeting_for_edit(
    meeting_id: int,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Copy an immutable generated snapshot with all agenda data preserved."""
    _require_session(x_session_token)
    current = database.get_record("meetings", meeting_id)
    if not current:
        raise HTTPException(404, "会议不存在")
    payload = {
        key: value
        for key, value in current.items()
        if key
        not in {
            "id",
            "status",
            "created_at",
            "updated_at",
            "company_id",
            "generated_result",
        }
    }
    return database.insert_record(
        "meetings",
        payload,
        foreign={"company_id": current["company_id"]},
        status="draft",
    )


@app.post("/api/meetings/{meeting_id}/validate")
def validate_saved_meeting(
    meeting_id: int,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    row = database.get_record("meetings", meeting_id)
    if not row:
        raise HTTPException(404, "会议不存在")
    return validate_meeting(row)


def _run_generation_job(job_id: int, meeting_id: int) -> None:
    try:
        meeting_row = database.get_record("meetings", meeting_id)
        if not meeting_row:
            raise RuntimeError("会议不存在")
        host_assistant.apply_selected_drafts(meeting_row)
        meeting_types = meeting_row.get("meeting_types") or [meeting_row.get("meeting_type", "board")]
        is_combined = len(dict.fromkeys(meeting_types)) > 1
        progress = {
            "stage": "generating_documents" if is_combined else "word_qa",
            "message": (
                "正在生成组合会议文件；文件较多，将跳过逐份 Word 检查以避免长时间等待。"
                if is_combined
                else "正在生成文件并进行 Word 排版检查，请稍候。"
            ),
        }
        database.update_record(
            "generation_jobs",
            job_id,
            {"result": None, "error": "", "progress": progress},
            status="running",
        )
        result = generate_meeting_package(meeting_row, run_word_validation=True)
        database.update_record(
            "generation_jobs",
            job_id,
            {
                "result": result,
                "error": "",
                "progress": {"stage": "completed", "message": "文件包已生成。"},
            },
            status="completed",
        )
        payload = {
            key: value
            for key, value in meeting_row.items()
            if key not in {"id", "status", "created_at", "updated_at", "company_id"}
        }
        payload["generated_result"] = result
        database.update_record("meetings", meeting_id, payload, status="generated")
    except Exception as exc:
        database.update_record(
            "generation_jobs",
            job_id,
            {
                "result": None,
                "error": str(exc),
                "progress": {"stage": "failed", "message": "生成失败。"},
            },
            status="failed",
        )


@app.post("/api/meetings/{meeting_id}/generate")
def generate(
    meeting_id: int,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    row = database.get_record("meetings", meeting_id)
    if not row:
        raise HTTPException(404, "会议不存在")
    validation = validate_meeting(row)
    if not validation["valid"]:
        raise HTTPException(422, detail=validation)
    job = database.insert_record(
        "generation_jobs",
        {
            "result": None,
            "error": "",
            "progress": {"stage": "queued", "message": "任务已提交，正在准备文件。"},
        },
        foreign={"meeting_id": meeting_id},
        status="queued",
    )
    thread = threading.Thread(
        target=_run_generation_job,
        args=(job["id"], meeting_id),
        daemon=True,
    )
    thread.start()
    return job


@app.get("/api/generation-jobs/{job_id}")
def generation_job(job_id: int) -> dict[str, Any]:
    row = database.get_record("generation_jobs", job_id)
    if not row:
        raise HTTPException(404, "生成任务不存在")
    return row


@app.get("/api/generation-jobs/{job_id}/download")
def download_generation(job_id: int) -> FileResponse:
    row = database.get_record("generation_jobs", job_id)
    if not row or row.get("status") != "completed":
        raise HTTPException(409, "生成任务尚未完成")
    path = Path(row["result"]["zip_path"]).resolve()
    output_dir = Path(row["result"]["output_dir"]).resolve()
    if not path.exists() or path.parent != output_dir.parent:
        raise HTTPException(404, "生成压缩包不存在")
    return FileResponse(path, filename=path.name, media_type="application/zip")


def _select_local_folder(title: str) -> Path | None:
    """Open the Windows folder picker and return the selected local path."""
    try:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        try:
            shell = win32com.client.Dispatch("Shell.Application")
            selected = shell.BrowseForFolder(
                0,
                title,
                0x51,  # File-system folders, modern dialog, manual path entry.
                0,  # ssfDESKTOP: include Desktop as well as This PC and every local drive.
            )
            if selected is None:
                return None
            return Path(selected.Self.Path).resolve()
        finally:
            pythoncom.CoUninitialize()
    except Exception as exc:
        raise HTTPException(500, f"无法打开目录选择器：{exc}") from exc


@app.post("/api/generation-jobs/{job_id}/export-zip")
def export_generation_zip(
    job_id: int,
    x_session_token: str | None = Header(default=None),
) -> dict[str, str]:
    """Save a generated ZIP through a native folder picker.

    WebView2 does not consistently honor an HTML anchor's download attribute,
    so the desktop workflow copies the ZIP to a folder chosen by the user.
    """
    _require_session(x_session_token)
    row = database.get_record("generation_jobs", job_id)
    if not row or row.get("status") != "completed":
        raise HTTPException(409, "生成任务尚未完成")
    source = Path(row["result"]["zip_path"]).resolve()
    output_dir = Path(row["result"]["output_dir"]).resolve()
    if not source.exists() or source.parent != output_dir.parent:
        raise HTTPException(404, "生成压缩包不存在")
    folder = _select_local_folder("请选择 ZIP 保存目录（可从“此电脑”进入任意磁盘）")
    if folder is None:
        return {"path": ""}
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / source.name
    if target.resolve() != source:
        shutil.copy2(source, target)
    return {"path": str(target)}


def _open_local_folder(path: Path) -> None:
    path = path.resolve()
    if not path.exists() or not path.is_dir():
        raise HTTPException(404, f"文件夹不存在：{path}")
    try:
        os.startfile(str(path))  # type: ignore[attr-defined]
    except Exception as exc:
        raise HTTPException(500, f"无法打开文件夹：{exc}") from exc


@app.post("/api/generation-jobs/{job_id}/open-folder")
def open_generation_folder(
    job_id: int,
    x_session_token: str | None = Header(default=None),
) -> dict[str, str]:
    _require_session(x_session_token)
    row = database.get_record("generation_jobs", job_id)
    if not row or row.get("status") != "completed" or not row.get("result"):
        raise HTTPException(409, "生成任务尚未完成")
    folder = Path(row["result"]["output_dir"]).resolve()
    _open_local_folder(folder)
    return {"path": str(folder)}


@app.get("/api/settings/output-directory")
def output_directory() -> dict[str, str]:
    return {"path": str(database.current_output_root())}


@app.put("/api/settings/output-directory")
def update_output_directory(
    body: OutputDirectoryRequest,
    x_session_token: str | None = Header(default=None),
) -> dict[str, str]:
    _require_session(x_session_token)
    if not body.path.strip():
        raise HTTPException(422, "输出目录不能为空")
    path = Path(body.path).expanduser().resolve()
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".board-doc-generator-write-test"
        probe.touch(exist_ok=True)
        probe.unlink(missing_ok=True)
    except Exception as exc:
        raise HTTPException(422, f"输出目录不可写：{exc}") from exc
    database.set_metadata("output_root", str(path))
    return {"path": str(path)}


@app.post("/api/settings/output-directory/select")
def select_output_directory(
    x_session_token: str | None = Header(default=None),
) -> dict[str, str]:
    _require_session(x_session_token)
    folder = _select_local_folder(
        "请选择董事会文件输出目录（可从“此电脑”进入任意磁盘）"
    )
    return {"path": str(folder) if folder else ""}


@app.post("/api/settings/output-directory/open")
def open_output_directory(
    x_session_token: str | None = Header(default=None),
) -> dict[str, str]:
    _require_session(x_session_token)
    folder = database.current_output_root()
    _open_local_folder(folder)
    return {"path": str(folder)}


@app.get("/api/settings/ai")
def ai_settings() -> dict[str, Any]:
    result = host_assistant.get_ai_settings()
    result["consent_required"] = not host_assistant.has_consent(result)
    return result


@app.put("/api/settings/ai")
def save_ai_settings(
    body: AISettingsInput,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    try:
        result = host_assistant.update_ai_settings(body.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    result["consent_required"] = not host_assistant.has_consent(result)
    return result


@app.post("/api/settings/ai/test")
def test_ai_settings(
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    try:
        return host_assistant.test_connection()
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


def _require_board_draft(meeting_id: int) -> dict[str, Any]:
    row = database.get_record("meetings", meeting_id)
    if not row:
        raise HTTPException(404, "会议不存在")
    if row.get("status") == "generated":
        raise HTTPException(409, "已生成会议是不可变快照，请复制为草稿后再使用主持词助手")
    meeting_types = row.get("meeting_types") or [row.get("meeting_type", "board")]
    if "board" not in meeting_types:
        raise HTTPException(422, "第一版主持词助手仅支持董事会会议")
    return row


@app.post("/api/meetings/{meeting_id}/host-assistant/attachments")
async def upload_host_attachments(
    meeting_id: int,
    files: list[UploadFile] = File(...),
    proposal_key: str = Form(default=""),
    x_session_token: str | None = Header(default=None),
) -> list[dict[str, Any]]:
    _require_session(x_session_token)
    _require_board_draft(meeting_id)
    if len(files) > host_assistant.MAX_FILES:
        raise HTTPException(422, "每次最多上传 20 份文件")
    saved: list[dict[str, Any]] = []
    try:
        for upload in files:
            content = await upload.read(host_assistant.MAX_FILE_BYTES + 1)
            saved.append(host_assistant.save_attachment(
                meeting_id, upload.filename or "attachment", upload.content_type or "application/octet-stream", content, proposal_key
            ))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return saved


@app.get("/api/meetings/{meeting_id}/host-assistant/attachments")
def host_attachments(meeting_id: int) -> list[dict[str, Any]]:
    _require_board_draft(meeting_id)
    try:
        return host_assistant.list_attachments(meeting_id)
    except Exception as exc:
        raise HTTPException(422, "附件无法解密，请确认由当前 Windows 用户创建或重新上传") from exc


@app.delete("/api/meetings/{meeting_id}/host-assistant/attachments/{attachment_id}")
def remove_host_attachment(
    meeting_id: int,
    attachment_id: int,
    x_session_token: str | None = Header(default=None),
) -> dict[str, bool]:
    _require_session(x_session_token)
    return {"deleted": host_assistant.delete_attachment(meeting_id, attachment_id)}


def _run_host_job(job_id: int, meeting_id: int, request: HostGenerateRequest) -> None:
    results: list[dict[str, Any]] = []
    database.update_record("host_jobs", job_id, {"items": [], "error": ""}, status="running")
    meeting_row = database.get_record("meetings", meeting_id)
    if not meeting_row:
        database.update_record("host_jobs", job_id, {"items": [], "error": "会议不存在"}, status="failed")
        return
    for item in request.items:
        try:
            title = item.title
            proposal_title = ""
            proposal_body = ""
            if item.source_type == "proposal":
                proposal_title, proposal_body = host_assistant.proposal_source(meeting_row, item.proposal_key)
                title = title or proposal_title
            if item.preview_text.strip():
                source = item.preview_text.strip()
            elif item.source_type == "attachment" and item.attachment_id:
                attachment = host_assistant.get_attachment(item.attachment_id)
                if not attachment or int(attachment["meeting_id"]) != meeting_id:
                    raise ValueError("附件不存在或不属于当前会议")
                title = title or Path(attachment["filename"]).stem
                source = attachment["extracted_text"]
            else:
                source = proposal_body
            if not source.strip():
                raise ValueError("没有可发送的议案正文")
            generated = host_assistant.generate_result(
                title, source, request.global_instruction, item.instruction, item.target_length
            )
            payload = generated.model_dump()
            payload.update({"title": title, "source_text": source, "instruction": item.instruction, "target_length": item.target_length})
            draft = host_assistant.create_draft(meeting_id, item.proposal_key, payload)
            results.append({"proposal_key": item.proposal_key, "status": "completed", "draft_id": draft["id"]})
        except Exception as exc:
            results.append({"proposal_key": item.proposal_key, "status": "failed", "error": str(exc)})
        database.update_record("host_jobs", job_id, {"items": results, "error": ""}, status="running")
    status = "completed" if any(item["status"] == "completed" for item in results) else "failed"
    database.update_record("host_jobs", job_id, {"items": results, "error": "" if status == "completed" else "全部议案生成失败"}, status=status)


@app.post("/api/meetings/{meeting_id}/host-assistant/generate")
def generate_host_drafts(
    meeting_id: int,
    body: HostGenerateRequest,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    _require_board_draft(meeting_id)
    ai = host_assistant.get_ai_settings()
    if not ai["has_api_key"]:
        raise HTTPException(422, "请先在设置中填写 AI API Key")
    if not host_assistant.has_consent(ai):
        if not body.consent:
            filenames = [item.title or f"议案{item.proposal_key}" for item in body.items]
            chars = sum(len(item.preview_text) for item in body.items)
            raise HTTPException(409, detail={
                "consent_required": True, "provider": ai["provider_name"], "base_url": ai["base_url"],
                "model": ai["model"], "files": filenames, "estimated_characters": chars,
            })
        host_assistant.record_consent(ai)
    job = database.insert_record(
        "host_jobs", {"items": [], "error": ""}, foreign={"meeting_id": meeting_id}, status="queued"
    )
    threading.Thread(target=_run_host_job, args=(job["id"], meeting_id, body), daemon=True).start()
    return job


@app.get("/api/host-assistant/jobs/{job_id}")
def host_job(job_id: int) -> dict[str, Any]:
    row = database.get_record("host_jobs", job_id)
    if not row:
        raise HTTPException(404, "主持词任务不存在")
    return row


@app.get("/api/meetings/{meeting_id}/host-assistant/drafts")
def host_drafts(meeting_id: int) -> list[dict[str, Any]]:
    _require_board_draft(meeting_id)
    try:
        return host_assistant.list_drafts(meeting_id)
    except Exception as exc:
        raise HTTPException(422, "主持词草稿无法解密，请确认由当前 Windows 用户创建") from exc


@app.post("/api/host-assistant/drafts/{draft_id}/revise")
def revise_host_draft(
    draft_id: int,
    body: HostReviseRequest,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    try:
        return host_assistant.revise_draft(draft_id, body.instruction)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@app.put("/api/host-assistant/drafts/{draft_id}")
def edit_host_draft(
    draft_id: int,
    body: HostDraftEditRequest,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    try:
        return host_assistant.manual_edit_draft(draft_id, body.model_dump())
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post("/api/host-assistant/drafts/{draft_id}/select")
def select_host_draft(
    draft_id: int,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    try:
        return host_assistant.select_draft(draft_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post("/api/meetings/{meeting_id}/host-assistant/export")
def export_host_assistant(
    meeting_id: int,
    x_session_token: str | None = Header(default=None),
) -> dict[str, str]:
    _require_session(x_session_token)
    meeting_row = _require_board_draft(meeting_id)
    host_assistant.apply_selected_drafts(meeting_row)
    try:
        target = export_host_script(meeting_row)
    except Exception as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"path": str(target)}


@app.post("/api/backups/export")
def backup_export(
    body: BackupRequest,
    x_session_token: str | None = Header(default=None),
) -> dict[str, str]:
    _require_session(x_session_token)
    target = Path(body.target_path).expanduser().resolve()
    if target.suffix.lower() not in {".zip", ".sqlite3"}:
        target = target.with_suffix(".zip")
    result = database.export_backup(target)
    return {"path": str(result)}


@app.post("/api/backups/import")
def backup_import(
    body: BackupRequest,
    x_session_token: str | None = Header(default=None),
) -> dict[str, str]:
    _require_session(x_session_token)
    source = Path(body.target_path).expanduser().resolve()
    try:
        database.restore_backup(source)
    except Exception as exc:
        raise HTTPException(422, f"恢复失败：{exc}") from exc
    return {"path": str(source), "status": "restored"}


@app.get("/api/generation-jobs")
def generation_jobs() -> list[dict[str, Any]]:
    return database.list_records("generation_jobs")


@app.get("/api/shareholder-meetings")
def shareholder_meetings(company_id: int | None = None) -> list[dict[str, Any]]:
    if company_id is None:
        return database.list_records("shareholder_meetings")
    return database.list_records("shareholder_meetings", "company_id=?", (company_id,))


@app.post("/api/shareholder-meetings")
def create_shareholder_meeting(
    body: ShareholderMeetingInput,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    if not database.get_record("companies", body.company_id):
        raise HTTPException(404, "公司不存在")
    return database.insert_record(
        "shareholder_meetings",
        body.model_dump(mode="json", exclude={"company_id"}),
        foreign={"company_id": body.company_id},
        status="draft",
    )


@app.get("/api/shareholder-meetings/{project_id}")
def get_shareholder_meeting(project_id: int) -> dict[str, Any]:
    row = database.get_record("shareholder_meetings", project_id)
    if not row:
        raise HTTPException(404, "股东会项目不存在")
    row["sources"] = shareholder_meeting.list_sources(project_id)
    return row


@app.put("/api/shareholder-meetings/{project_id}")
def update_shareholder_meeting(
    project_id: int,
    body: ShareholderMeetingInput,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    current = database.get_record("shareholder_meetings", project_id)
    if not current:
        raise HTTPException(404, "股东会项目不存在")
    if int(current["company_id"]) != body.company_id:
        raise HTTPException(422, "不能修改股东会项目所属公司")
    payload = shareholder_meeting.audit_overrides(body.model_dump(mode="json", exclude={"company_id"}))
    row = database.update_record("shareholder_meetings", project_id, payload, status="draft")
    shareholder_meeting._snapshot(project_id, payload, "保存草稿")
    return row or {}


@app.delete("/api/shareholder-meetings/{project_id}")
def delete_shareholder_meeting(
    project_id: int,
    x_session_token: str | None = Header(default=None),
) -> dict[str, bool]:
    _require_session(x_session_token)
    row = database.get_record("shareholder_meetings", project_id)
    if not row:
        raise HTTPException(404, "股东会项目不存在")
    shareholder_meeting.delete_project_files(project_id)
    return {"deleted": database.delete_record("shareholder_meetings", project_id)}


@app.post("/api/shareholder-meetings/{project_id}/source")
async def upload_shareholder_source(
    project_id: int,
    file: UploadFile = File(...),
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    content = await file.read(shareholder_meeting.MAX_SOURCE_BYTES + 1)
    try:
        return shareholder_meeting.save_source(
            project_id, file.filename or "公告决议.doc", file.content_type or "application/octet-stream", content
        )
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/shareholder-meetings/{project_id}/validate")
def validate_shareholder_meeting(
    project_id: int,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    row = database.get_record("shareholder_meetings", project_id)
    if not row:
        raise HTTPException(404, "股东会项目不存在")
    return shareholder_meeting.validate_project(row)


@app.get("/api/shareholder-meetings/{project_id}/versions")
def shareholder_versions(project_id: int) -> list[dict[str, Any]]:
    if not database.get_record("shareholder_meetings", project_id):
        raise HTTPException(404, "股东会项目不存在")
    return shareholder_meeting.list_versions(project_id)


@app.post("/api/shareholder-meetings/{project_id}/versions/{version}/restore")
def restore_shareholder_version(
    project_id: int,
    version: int,
    body: ShareholderRestoreRequest,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    try:
        return shareholder_meeting.restore_version(project_id, version, body.reason)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.delete("/api/shareholder-meetings/{project_id}/versions/{version}")
def delete_shareholder_version(
    project_id: int,
    version: int,
    x_session_token: str | None = Header(default=None),
) -> dict[str, bool]:
    _require_session(x_session_token)
    try:
        deleted = shareholder_meeting.delete_version(project_id, version)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    if not deleted:
        raise HTTPException(404, "历史版本不存在")
    return {"deleted": True}


def _run_shareholder_generation(job_id: int, project_id: int) -> None:
    try:
        project = database.get_record("shareholder_meetings", project_id)
        if not project:
            raise RuntimeError("股东会项目不存在")
        database.update_record(
            "shareholder_generation_jobs", job_id,
            {"result": None, "error": "", "progress": {"stage": "word_qa", "message": "正在生成并检查两份 Word 文件。"}},
            status="running",
        )
        result = shareholder_meeting.generate_package(project, run_word_validation=True)
        database.update_record(
            "shareholder_generation_jobs", job_id,
            {"result": result, "error": "", "progress": {"stage": "completed", "message": "股东会决议和会议记录已生成。"}},
            status="completed",
        )
        payload = shareholder_meeting._project_payload(project)
        payload["latest_result"] = result
        database.update_record("shareholder_meetings", project_id, payload, status="generated")
        shareholder_meeting._snapshot(project_id, payload, f"生成{result['version']}")
    except Exception as exc:
        database.update_record(
            "shareholder_generation_jobs", job_id,
            {"result": None, "error": str(exc), "progress": {"stage": "failed", "message": "生成失败。"}},
            status="failed",
        )


@app.post("/api/shareholder-meetings/{project_id}/generate")
def generate_shareholder_meeting(
    project_id: int,
    x_session_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_session(x_session_token)
    project = database.get_record("shareholder_meetings", project_id)
    if not project:
        raise HTTPException(404, "股东会项目不存在")
    validation = shareholder_meeting.validate_project(project)
    if not validation["valid"]:
        raise HTTPException(422, detail=validation)
    job = database.insert_record(
        "shareholder_generation_jobs",
        {"result": None, "error": "", "progress": {"stage": "queued", "message": "任务已提交。"}},
        foreign={"shareholder_meeting_id": project_id}, status="queued",
    )
    threading.Thread(target=_run_shareholder_generation, args=(job["id"], project_id), daemon=True).start()
    return job


@app.get("/api/shareholder-generation-jobs/{job_id}")
def shareholder_generation_job(job_id: int) -> dict[str, Any]:
    row = database.get_record("shareholder_generation_jobs", job_id)
    if not row:
        raise HTTPException(404, "股东会生成任务不存在")
    return row


@app.get("/api/shareholder-meetings/{project_id}/downloads/{file_id}")
def download_shareholder_file(project_id: int, file_id: str) -> FileResponse:
    project = database.get_record("shareholder_meetings", project_id)
    if not project or not project.get("latest_result"):
        raise HTTPException(404, "尚无可下载的生成文件")
    path_text = (project["latest_result"].get("files") or {}).get(file_id)
    if not path_text:
        raise HTTPException(404, "生成文件不存在")
    path = Path(path_text).resolve()
    output_root = database.current_output_root().resolve()
    try:
        path.relative_to(output_root)
    except ValueError as exc:
        raise HTTPException(403, "非法文件路径") from exc
    if not path.is_file():
        raise HTTPException(404, "生成文件已被移动或删除")
    media = "application/zip" if path.suffix.lower() == ".zip" else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    return FileResponse(path, filename=path.name, media_type=media)


@app.post("/api/shareholder-meetings/{project_id}/export/{file_id}")
def export_shareholder_file(
    project_id: int,
    file_id: str,
    x_session_token: str | None = Header(default=None),
) -> dict[str, str]:
    _require_session(x_session_token)
    project = database.get_record("shareholder_meetings", project_id)
    if not project or not project.get("latest_result"):
        raise HTTPException(404, "尚无可导出的生成文件")
    source_text = (project["latest_result"].get("files") or {}).get(file_id)
    if not source_text:
        raise HTTPException(404, "生成文件不存在")
    source = Path(source_text).resolve()
    output_root = database.current_output_root().resolve()
    try:
        source.relative_to(output_root)
    except ValueError as exc:
        raise HTTPException(403, "非法文件路径") from exc
    if not source.is_file():
        raise HTTPException(404, "生成文件已被移动或删除")
    folder = _select_local_folder("请选择股东会文件保存目录（可选“桌面”，也可从“此电脑”进入任意磁盘）")
    if folder is None:
        return {"path": ""}
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / source.name
    if target.resolve() != source:
        shutil.copy2(source, target)
    return {"path": str(target)}


if settings.frontend_dist.exists():
    assets = settings.frontend_dist / "assets"
    if assets.exists():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")


@app.get("/", response_class=HTMLResponse)
def frontend_index() -> HTMLResponse:
    index = settings.frontend_dist / "index.html"
    if index.exists():
        return HTMLResponse(index.read_text(encoding="utf-8"))
    return HTMLResponse(
        """
        <h1>公司治理文件助手后端已启动</h1>
        <p>前端尚未构建，请在 frontend 目录运行 pnpm build。</p>
        <p><a href="/api/docs">打开 API 文档</a></p>
        """
    )


@app.get("/{client_path:path}", response_class=HTMLResponse)
def spa_fallback(client_path: str) -> HTMLResponse:
    if client_path.startswith("api/"):
        raise HTTPException(404)
    index = settings.frontend_dist / "index.html"
    if index.exists():
        return HTMLResponse(index.read_text(encoding="utf-8"))
    raise HTTPException(404)
