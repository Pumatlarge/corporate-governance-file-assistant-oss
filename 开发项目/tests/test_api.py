import sys
import types

from fastapi.testclient import TestClient

from app import database, main as main_module
from app.config import load_settings, settings
from app.main import _fail_interrupted_generation_jobs, app
from app.schemas import MeetingInput


def test_interrupted_generation_job_is_recoverable(monkeypatch):
    updates = []
    monkeypatch.setattr(
        database,
        "list_records",
        lambda *_args, **_kwargs: [{"id": 7, "status": "running"}],
    )
    monkeypatch.setattr(
        database,
        "update_record",
        lambda *args, **kwargs: updates.append((args, kwargs)),
    )
    _fail_interrupted_generation_jobs()
    args, kwargs = updates[0]
    assert args[:2] == ("generation_jobs", 7)
    assert kwargs["status"] == "failed"
    assert "重新点击生成" in args[2]["error"]


def test_meeting_snapshot_keeps_person_ids():
    payload = {
        "company_id": 1,
        "company_snapshot": {"full_name": "测试公司"},
        "people_snapshot": [{"id": 88, "company_id": 1, "name": "测试董事"}],
        "held_at": "2026-08-04T10:00:00",
        "notice_at": "2026-08-01",
        "attendance": [{"person_id": 88, "person_name": "测试董事"}],
    }
    dumped = MeetingInput.model_validate(payload).model_dump(mode="json")
    assert dumped["people_snapshot"][0]["id"] == 88
    assert dumped["attendance"][0]["person_id"] == 88


def test_export_generation_zip_copies_to_selected_folder(monkeypatch, tmp_path):
    output_dir = tmp_path / "generated" / "v001"
    output_dir.mkdir(parents=True)
    source = output_dir.parent / "v001.zip"
    source.write_bytes(b"zip-content")
    target_dir = tmp_path / "downloads"

    monkeypatch.setattr(
        database,
        "get_record",
        lambda *_args, **_kwargs: {
            "status": "completed",
            "result": {
                "zip_path": str(source),
                "output_dir": str(output_dir),
            },
        },
    )
    monkeypatch.setattr(main_module, "_select_local_folder", lambda _title: target_dir)

    result = main_module.export_generation_zip(7, settings.session_token)

    target = target_dir / source.name
    assert result == {"path": str(target)}
    assert target.read_bytes() == b"zip-content"


def test_folder_picker_starts_at_desktop_root(monkeypatch, tmp_path):
    calls = []
    pythoncom = types.ModuleType("pythoncom")
    pythoncom.CoInitialize = lambda: None
    pythoncom.CoUninitialize = lambda: None
    client = types.ModuleType("win32com.client")

    class Shell:
        def BrowseForFolder(self, *args):
            calls.append(args)
            return types.SimpleNamespace(Self=types.SimpleNamespace(Path=str(tmp_path / "Desktop")))

    client.Dispatch = lambda _name: Shell()
    win32com = types.ModuleType("win32com")
    win32com.client = client
    monkeypatch.setitem(sys.modules, "pythoncom", pythoncom)
    monkeypatch.setitem(sys.modules, "win32com", win32com)
    monkeypatch.setitem(sys.modules, "win32com.client", client)

    selected = main_module._select_local_folder("选择保存目录")

    assert selected == (tmp_path / "Desktop").resolve()
    assert calls[0][3] == 0  # ssfDESKTOP includes Desktop and This PC.


def test_portable_build_keeps_data_beside_executable(monkeypatch, tmp_path):
    executable = tmp_path / "portable" / "CorporateGovernanceFileAssistant.exe"
    executable.parent.mkdir(parents=True)
    (executable.parent / "portable.flag").write_text("portable\n", encoding="utf-8")
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys.executable", str(executable))
    monkeypatch.setattr("sys._MEIPASS", str(tmp_path / "resources"), raising=False)
    monkeypatch.delenv("BOARD_DOC_DATA_DIR", raising=False)
    monkeypatch.delenv("BOARD_DOC_OUTPUT_DIR", raising=False)

    portable_settings = load_settings()

    assert portable_settings.data_dir == executable.parent / "data"
    assert portable_settings.output_root == executable.parent / "output"


def test_blank_install_and_company_crud():
    with TestClient(app) as client:
        token = client.get("/api/session").json()["token"]
        headers = {"X-Session-Token": token}
        assert client.get("/api/companies").json() == []
        response = client.post(
            "/api/companies",
            headers=headers,
            json={
                "full_name": "空白测试股份有限公司",
                "short_name": "空白测试",
                "stock_code": "",
                "exchange": "",
                "board_term": "第一届",
                "default_venue": "",
                "default_mode": "书面传签方式",
                "contact_name": "",
                "contact_phone": "",
                "notice_delivery_method": "电子邮件",
                "charter_name": "",
                "committees": [],
            },
        )
        assert response.status_code == 200
        company = response.json()
        assert company["full_name"] == "空白测试股份有限公司"

        # Drafts must save even when required generation fields are unfinished.
        draft = client.post(
            "/api/meetings",
            headers=headers,
            json={
                "company_id": company["id"],
                "company_snapshot": company,
                "people_snapshot": [],
                "board_term": "",
                "meeting_number": "",
                "held_at": "2026-08-01T10:00:00",
                "notice_at": "2026-07-28T09:00:00",
                "venue": "",
                "mode": "现场结合通讯方式",
                "attendance": [],
                "proposals": [],
            },
        )
        assert draft.status_code == 200
        validation = client.post(
            f"/api/meetings/{draft.json()['id']}/validate",
            headers=headers,
        ).json()
        assert validation["valid"] is False
        assert "非书面传签会议必须填写会议地点。" in validation["errors"]

        deleted = client.delete(
            f"/api/meetings/{draft.json()['id']}",
            headers=headers,
        )
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True
        assert client.get("/api/meetings").json() == []


def test_personnel_order_is_persisted():
    with TestClient(app) as client:
        token = client.get("/api/session").json()["token"]
        headers = {"X-Session-Token": token}
        company = client.post(
            "/api/companies",
            headers=headers,
            json={
                "full_name": "排序测试股份有限公司",
                "short_name": "排序测试",
                "stock_code": "000001",
                "exchange": "深圳证券交易所",
                "board_term": "第一届",
                "default_venue": "",
                "default_mode": "书面传签方式",
                "contact_name": "",
                "contact_phone": "",
                "notice_delivery_method": "电子邮件",
                "charter_name": "",
                "committees": [],
            },
        ).json()
        people = []
        for index, name in enumerate(("甲", "乙", "丙"), start=1):
            response = client.post(
                f"/api/companies/{company['id']}/people",
                headers=headers,
                json={
                    "name": name,
                    "roles": ["董事"],
                    "categories": ["director"],
                    "sort_order": index,
                },
            )
            assert response.status_code == 200
            people.append(response.json())

        response = client.put(
            f"/api/companies/{company['id']}/people-order",
            headers=headers,
            json={"person_ids": [people[2]["id"], people[0]["id"], people[1]["id"]]},
        )
        assert response.status_code == 200
        saved = sorted(
            client.get(f"/api/companies/{company['id']}/people").json(),
            key=lambda person: person["sort_order"],
        )
        assert [person["name"] for person in saved] == ["丙", "甲", "乙"]
