from __future__ import annotations

from pathlib import Path
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from app import shareholder_meeting
from app.main import app
from docx import Document


def complete_project() -> dict:
    return {
        "id": 1,
        "data": {
            "company_full_name": "示例科技股份有限公司", "company_short_name": "示例科技", "stock_code": "688888",
            "meeting_name": "2025年年度股东会", "meeting_date": "2026-04-22", "meeting_time": "14:30",
            "venue": "示例会议室", "mode": "现场投票与网络投票相结合", "convener": "董事会",
            "host": "示例董事长", "recorder": "示例记录人", "board_secretary": "示例董秘",
            "directors": ["示例董事长", "示例董事二", "示例董事三"], "executives": ["示例高管"],
            "law_firm": "示例律师事务所", "lawyers": ["示例律师一", "示例律师二"],
            "legal_opinion": "本次会议召集、召开和表决程序合法有效。", "has_rejected_proposals": False,
            "attendance": {"shareholder_count": 10, "represented_shares": 6000, "total_share_ratio": 54.5455,
                           "voting_share_ratio": 60.0,
                           "total_shares": 11000, "non_voting_shares": 1000, "voting_shares": 10000},
            "proposals": [{
                "number": "1", "title": "关于年度报告的议案", "kind": "ordinary", "result": "通过",
                "vote": {"agree": 5900, "agree_ratio": 98.3333, "oppose": 100, "oppose_ratio": 1.6667,
                         "abstain": 0, "abstain_ratio": 0.0},
                "minority_vote": {}, "eligible_shares": 6000, "special_resolution": False,
                "recusal_required": False, "recusal_names": [], "recusal_entities": [], "discussion": "",
            }],
            "listen_items": ["独立董事年度述职报告"], "shareholder_questions": "与会股东无异议。",
            "counter_names": ["示例计票人"], "supervisor_names": ["示例监票人"],
        },
        "source_snapshot": {"warnings": []}, "acknowledged_warnings": [],
    }


def test_shareholder_validation_checks_votes_and_required_fields():
    project = complete_project()
    assert shareholder_meeting.validate_project(project)["valid"] is True
    project["data"]["proposals"][0]["vote"]["agree"] = 5800
    result = shareholder_meeting.validate_project(project)
    assert result["valid"] is False
    assert any("票数之和" in item for item in result["errors"])


def test_shareholder_documents_and_zip_are_generated(tmp_path, monkeypatch):
    project = complete_project()
    monkeypatch.setattr(shareholder_meeting.database, "current_output_root", lambda: tmp_path)
    result = shareholder_meeting.generate_package(project, run_word_validation=False)

    resolution = Path(result["files"]["resolution"])
    minutes = Path(result["files"]["minutes"])
    archive = Path(result["files"]["zip"])
    assert resolution.is_file() and minutes.is_file() and archive.is_file()
    assert "附件1：2025年年度股东会决议.docx" == resolution.name
    assert "附件2：2025年年度股东会会议记录.docx" == minutes.name
    with ZipFile(archive) as package:
        assert sorted(package.namelist()) == sorted([resolution.name, minutes.name])


def test_shareholder_documents_do_not_invent_missing_capital_values(tmp_path, monkeypatch):
    project = complete_project()
    project["data"]["attendance"].update(
        {"total_share_ratio": 0, "total_shares": 0, "non_voting_shares": 0, "voting_shares": 0}
    )
    monkeypatch.setattr(shareholder_meeting.database, "current_output_root", lambda: tmp_path)

    result = shareholder_meeting.generate_package(project, run_word_validation=False)
    for key in ("resolution", "minutes"):
        text = "\n".join(
            paragraph.text for paragraph in Document(result["files"][key]).paragraphs
        )
        assert "占公司总股本的0.0000%" not in text
        assert "占公司有表决权股份总数的0.0000%" not in text
        assert "公司总股本为0股" not in text


def test_shareholder_project_api_and_version_history():
    with TestClient(app) as client:
        token = client.get("/api/session").json()["token"]
        headers = {"X-Session-Token": token}
        company = client.post(
            "/api/companies", headers=headers,
            json={"full_name": "股东会接口测试股份有限公司", "short_name": "接口测试", "stock_code": "430001"},
        ).json()
        payload = {
            "company_id": company["id"], "title": "接口测试股东会", "source_exchange": "bse",
            "parser_version": "1", "source_snapshot": {}, "data": complete_project()["data"],
            "overrides": [], "acknowledged_warnings": [], "change_reason": "接口测试修改",
        }
        created = client.post("/api/shareholder-meetings", headers=headers, json=payload)
        assert created.status_code == 200
        project_id = created.json()["id"]
        payload["data"]["meeting_time"] = "15:00"
        saved = client.put(f"/api/shareholder-meetings/{project_id}", headers=headers, json=payload)
        assert saved.status_code == 200
        versions = client.get(f"/api/shareholder-meetings/{project_id}/versions").json()
        assert versions and versions[0]["reason"] == "保存草稿"
        assert len(versions) == 1
        version_to_delete = versions[0]["version"]
        deleted_version = client.delete(
            f"/api/shareholder-meetings/{project_id}/versions/{version_to_delete}", headers=headers
        )
        assert deleted_version.status_code == 200
        assert deleted_version.json() == {"deleted": True}
        assert all(
            item["version"] != version_to_delete
            for item in client.get(f"/api/shareholder-meetings/{project_id}/versions").json()
        )
        missing_version = client.delete(
            f"/api/shareholder-meetings/{project_id}/versions/{version_to_delete}", headers=headers
        )
        assert missing_version.status_code == 404
        validation = client.post(f"/api/shareholder-meetings/{project_id}/validate", headers=headers)
        assert validation.status_code == 200
        assert validation.json()["valid"] is True
        removed = client.delete(f"/api/shareholder-meetings/{project_id}", headers=headers)
        assert removed.json() == {"deleted": True}


@pytest.mark.parametrize(("stock_code", "expected_exchange"), [("000001", "szse"), ("430001", "bse")])
def test_shenzhen_and_beijing_narrative_docx_adapters(stock_code: str, expected_exchange: str):
    doc = Document()
    doc.add_paragraph(f"证券代码：{stock_code} 证券简称：示例公司")
    doc.add_paragraph("示例科技股份有限公司2025年年度股东会决议公告")
    doc.add_paragraph("现场会议召开时间：2026年5月20日10:00")
    doc.add_paragraph("现场会议召开地点：示例会议室")
    doc.add_paragraph("会议召开方式：现场投票与网络投票相结合")
    doc.add_paragraph("会议召集人：公司董事会")
    doc.add_paragraph("会议主持人：示例董事长")
    doc.add_paragraph("股东及股东代理人共10人，代表公司有表决权的股份总数1,000股，占公司有表决权股份总数的50.0000%。")
    doc.add_paragraph("1.审议通过《关于年度报告的议案》")
    doc.add_paragraph("表决结果：通过")
    doc.add_paragraph("同意900股，占90.0000%；反对50股，占5.0000%；弃权50股，占5.0000%。")
    stream = BytesIO()
    doc.save(stream)

    result = shareholder_meeting.parse_announcement("公告决议.docx", stream.getvalue())

    assert result["exchange"] == expected_exchange
    assert result["data"]["meeting_name"] == "2025年年度股东会"
    assert result["data"]["attendance"]["shareholder_count"] == 10
    assert result["data"]["attendance"]["voting_share_ratio"] == 50.0
    assert result["data"]["proposals"][0]["vote"]["agree"] == 900
