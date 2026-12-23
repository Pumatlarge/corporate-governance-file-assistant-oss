from __future__ import annotations

from pathlib import Path
import zipfile

from docx import Document
import pytest

from app.config import settings
from app.docx_engine import _active_directors, generate_package
from app.template_manifest import TEMPLATES, sha256, template_path


def sample_meeting() -> dict:
    people = []
    for index in range(1, 10):
        people.append(
            {
                "id": index,
                "name": f"董事{index}",
                "salutation": "先生",
                "roles": ["董事长"] if index == 1 else ["董事"],
                "categories": ["director"],
                "active": True,
                "sort_order": index,
                "is_chairperson": index == 1,
                "is_board_secretary": False,
                "source_url": "",
                "source_date": "",
                "source_kind": "manual",
                "confidence": "confirmed",
            }
        )
    people.append(
        {
            "id": 10,
            "name": "记录员",
            "salutation": "女士",
            "roles": ["董事会秘书"],
            "categories": ["secretary"],
            "active": True,
            "sort_order": 10,
            "is_chairperson": False,
            "is_board_secretary": True,
            "source_url": "",
            "source_date": "",
            "source_kind": "manual",
            "confidence": "confirmed",
        }
    )
    proposals = []
    for order, title in enumerate(("关于设立研发中心的议案", "关于年度预算的议案"), start=1):
        proposals.append(
            {
                "order": order,
                "title": title,
                "body_json": {
                    "type": "doc",
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [{"type": "text", "text": f"这是第{order}项议案的测试正文。"}],
                        }
                    ],
                },
                "vote": {"agree": 9, "oppose": 0, "abstain": 0, "recuse": 0},
                "recused_person_ids": [],
                "recused_person_names": [],
                "submit_to_shareholders": order == 2,
                "reviews": [],
                "decision_result": "通过",
            }
        )
    return {
        "company_id": 1,
        "company_snapshot": {
            "full_name": "示例新能源股份有限公司",
            "short_name": "示例能源",
            "stock_code": "600000",
            "exchange": "上海证券交易所",
            "board_term": "第一届",
            "default_venue": "上海市示例路1号",
            "default_mode": "现场结合通讯方式",
            "contact_name": "记录员",
            "contact_phone": "021-00000000",
            "notice_delivery_method": "电子邮件",
            "charter_name": "示例新能源股份有限公司章程",
            "committees": [],
        },
        "people_snapshot": people,
        "board_term": "第一届",
        "meeting_number": "第二次",
        "held_at": "2026-08-01T10:00:00",
        "notice_at": "2026-07-28T09:00:00",
        "venue": "上海市示例路1号",
        "mode": "现场结合通讯方式",
        "convener_name": "董事1",
        "host_name": "董事1",
        "recorder_name": "记录员",
        "contact_name": "记录员",
        "contact_phone": "021-00000000",
        "notice_delivery_method": "电子邮件",
        "custom_note": "",
        "attendance": [
            {
                "person_id": index,
                "person_name": f"董事{index}",
                "status": "onsite",
                "proxy_person_id": None,
                "proxy_person_name": "",
            }
            for index in range(1, 10)
        ],
        "proposals": proposals,
        "include_host_script": False,
    }


def test_generate_complete_package_without_touching_templates():
    before = {
        key: sha256(template_path(settings.template_dir, spec["filename"]))
        for key, spec in TEMPLATES.items()
        if key != "host_script"
    }
    result = generate_package(sample_meeting(), run_word_validation=False)
    output = Path(result["output_dir"])
    assert output.exists()
    assert Path(result["zip_path"]).exists()
    assert len(list(output.glob("*.docx"))) == 8
    text = "\n".join(paragraph.text for paragraph in Document(next(output.glob("01-*.docx"))).paragraphs)
    assert "示例新能源股份有限公司" in text
    assert "真实公司全称" not in text
    for generated_path in output.glob("*.docx"):
        with zipfile.ZipFile(generated_path) as archive:
            xml_text = "\n".join(
                archive.read(name).decode("utf-8", errors="ignore")
                for name in archive.namelist()
                if name.endswith(".xml")
            )
            core_properties = archive.read("docProps/core.xml").decode("utf-8", errors="ignore")
        assert "真实公司全称" not in xml_text
        assert "本段为模板占位内容" not in xml_text
        assert "真实公司简称" not in core_properties
    after = {
        key: sha256(template_path(settings.template_dir, spec["filename"]))
        for key, spec in TEMPLATES.items()
        if key != "host_script"
    }
    assert before == after

    for pattern in ("06-*.docx", "07-*.docx"):
        generated = Document(next(output.glob(pattern)))
        assert len(generated.tables) == 1
        assert "示例董事" not in "".join(generated.tables[0]._tbl.itertext())
        full_page_extents = [
            extent
            for extent in generated.element.body.xpath(".//w:drawing//wp:extent")
            if int(extent.get("cx", "0")) > 6_000_000
            and int(extent.get("cy", "0")) > 8_000_000
        ]
        assert not full_page_extents
        signature_table = next(
            table
            for table in generated.tables
            if all(
                f"董事{index}" in "".join(table._tbl.itertext())
                for index in range(1, 10)
            )
        )
        signed_cells = [
            cell
            for row in signature_table.rows
            for cell in row.cells
            if cell.text.strip()
        ]
        assert len(signed_cells) == 9
        assert all(cell._tc.xpath(".//w:pPr/w:pBdr/w:bottom") for cell in signed_cells)

    resolution = Document(next(output.glob("06-*.docx")))
    body_children = list(resolution.element.body.iterchildren())
    proposal_index = next(
        index for index, element in enumerate(body_children)
        if "审议通过" in "".join(element.itertext())
    )
    signature_table_index = next(
        index for index, element in enumerate(body_children)
        if element.tag.endswith("}tbl")
    )
    assert proposal_index < signature_table_index
    for marker in ("决议内容", "表决结果", "回避表决情况", "无需提交"):
        paragraph = next(item for item in resolution.paragraphs if marker in item.text)
        assert all(run.bold is not True for run in paragraph.runs)


def test_mother_proposal_children_are_individually_voted():
    meeting = sample_meeting()
    mother = meeting["proposals"][0]
    mother["vote"] = {"agree": 0, "oppose": 0, "abstain": 0, "recuse": 0}
    mother["director_votes"] = {}
    mother["children"] = [
        {
            "order": 1,
            "title": "关于子事项甲的议案",
            "vote": {"agree": 8, "oppose": 0, "abstain": 0, "recuse": 1},
            "director_votes": {
                **{str(index): "agree" for index in range(1, 9)},
                "9": "recuse",
            },
            "recused_person_ids": [9],
            "recused_person_names": ["董事9"],
            "decision_result": "通过",
        },
        {
            "order": 2,
            "title": "关于子事项乙的议案",
            "vote": {"agree": 9, "oppose": 0, "abstain": 0, "recuse": 0},
            "director_votes": {str(index): "agree" for index in range(1, 10)},
            "recused_person_ids": [],
            "recused_person_names": [],
            "decision_result": "通过",
        },
    ]
    meeting["proposals"][1]["children"] = []
    meeting["notice_at"] = "2026-07-28"

    result = generate_package(meeting, run_word_validation=False)
    output = Path(result["output_dir"])
    assert len(list(output.glob("03*.docx"))) == 2

    notice = Document(next(output.glob("01-*.docx")))
    notice_rows = [cell.text for row in notice.tables[0].rows for cell in row.cells]
    assert "1.00" in notice_rows
    assert "1.01" in notice_rows
    assert any("关于子事项甲的议案" in cell for cell in notice_rows)
    attachment_heading = next(
        paragraph for paragraph in notice.paragraphs
        if "附件二" in paragraph.text and "授权委托书" in paragraph.text
    )
    assert attachment_heading.paragraph_format.page_break_before is True

    ballot = Document(next(output.glob("05-*.docx")))
    ballot_rows = [cell.text for row in ballot.tables[0].rows for cell in row.cells]
    assert "1.00" in ballot_rows
    assert "1.01" in ballot_rows
    assert "1.02" in ballot_rows
    mother_row = next(row for row in ballot.tables[0].rows if row.cells[0].text == "1.00")
    assert mother_row.cells[2]._tc is mother_row.cells[-1]._tc
    assert "母议案不单独表决" in mother_row.cells[2].text

    proposal_doc = Document(next(output.glob("0301-*.docx")))
    proposal_text = "\n".join(paragraph.text for paragraph in proposal_doc.paragraphs)
    assert "议案1.00：" in proposal_text
    assert "1.01：关于子事项甲的议案；" in proposal_text
    assert "1.02：关于子事项乙的议案。" in proposal_text

    agenda = Document(next(output.glob("02-*.docx")))
    agenda_items = [
        paragraph.text
        for paragraph in agenda.paragraphs
        if "审议《" in paragraph.text
    ]
    assert agenda_items
    assert agenda_items[0].startswith("1.00.审议《")
    assert agenda_items[1].startswith("1.01.审议《")
    assert agenda_items[2].startswith("1.02.审议《")
    assert all(text.endswith("；") for text in agenda_items[:-1])
    assert agenda_items[-1].endswith("。")

    resolution = Document(next(output.glob("06-*.docx")))
    resolution_text = "\n".join(paragraph.text for paragraph in resolution.paragraphs)
    assert "本议案需逐项审议下列子议案并分别表决：" in resolution_text
    assert "1.01、审议通过《关于子事项甲的议案》" in resolution_text
    assert "同意 8 票" in resolution_text
    assert "董事9先生" in resolution_text

    assert not any(
        run.bold is True
        for paragraph in proposal_doc.paragraphs[2:]
        if "这是第1项议案的测试正文" in paragraph.text
        for run in paragraph.runs
    )


def test_generation_succeeds_without_starting_word_when_word_is_already_running(monkeypatch):
    monkeypatch.setattr("app.docx_engine.word_processes_running", lambda: True)
    result = generate_package(sample_meeting(), run_word_validation=True)

    assert Path(result["output_dir"]).exists()
    assert Path(result["zip_path"]).exists()
    assert "Normal.dotm" in result["manifest"]["word_qa_warning"]
    assert all(item.get("skipped") for item in result["manifest"]["word_qa"])


def test_word_qa_failure_does_not_discard_generated_files(monkeypatch):
    monkeypatch.setattr("app.docx_engine.word_processes_running", lambda: False)
    monkeypatch.setattr(
        "app.docx_engine.run_word_qa",
        lambda *_args, **_kwargs: {"ok": False, "error": "模拟 Word RPC 失败"},
    )
    result = generate_package(sample_meeting(), run_word_validation=True)

    assert Path(result["output_dir"]).exists()
    assert Path(result["zip_path"]).exists()
    assert "模拟 Word RPC 失败" in result["manifest"]["word_qa_warning"]
    assert result["manifest"]["word_qa"][0]["skipped"] is True


def test_signature_directors_follow_personnel_sort_order():
    meeting = sample_meeting()
    meeting["people_snapshot"][0]["sort_order"] = 3
    meeting["people_snapshot"][1]["sort_order"] = 1
    meeting["people_snapshot"][2]["sort_order"] = 2

    directors = _active_directors(meeting)

    assert [person["name"] for person in directors[:3]] == ["董事2", "董事3", "董事1"]


def test_generate_audit_committee_package_from_dedicated_templates():
    meeting = sample_meeting()
    meeting["meeting_type"] = "audit_committee"
    meeting["meeting_number"] = "第五次"
    meeting["host_name"] = "董事1"
    meeting["convener_name"] = "董事1"
    for person in meeting["people_snapshot"][:3]:
        person["committee_memberships"] = ["审计委员会"]
        person["committee_chairs"] = ["审计委员会"] if person["id"] == 1 else []
    meeting["attendance"] = meeting["attendance"][:3]
    for proposal in meeting["proposals"]:
        proposal["vote"] = {"agree": 3, "oppose": 0, "abstain": 0, "recuse": 0}
        proposal["director_votes"] = {str(index): "agree" for index in range(1, 4)}
        proposal["submit_to_board"] = True

    result = generate_package(meeting, run_word_validation=False)
    output = Path(result["output_dir"])
    generated = sorted(output.glob("*.docx"))

    assert len(generated) == 8
    assert all("董事会审计委员会第五次会议" in path.name for path in generated if not path.name.startswith("03"))
    assert result["manifest"]["meeting"] == "第一届董事会审计委员会第五次会议"
    assert result["manifest"]["templates"]["notice"]["filename"] == "01-会议通知.docx"

    notice = Document(next(output.glob("01-*.docx")))
    notice_text = "\n".join(paragraph.text for paragraph in notice.paragraphs)
    assert "示例新能源股份有限公司" in notice_text
    assert "第一届董事会审计委员会第五次会议" in notice_text

    proposal = Document(next(output.glob("0301-*.docx")))
    assert not proposal.tables
    proposal_text = "\n".join(paragraph.text for paragraph in proposal.paragraphs)
    assert "这是第1项议案的测试正文" in proposal_text
    assert "上海问电新能源科技有限公司" not in proposal_text
    assert "尚需提交公司董事会审议" in proposal_text
    assert "股东会审议" not in proposal_text

    attendance = Document(next(output.glob("04-*.docx")))
    attendance_text = "\n".join(cell.text for row in attendance.tables[0].rows for cell in row.cells)
    assert all(f"董事{index}" in attendance_text for index in range(1, 4))
    assert "董事4" not in attendance_text

    resolution = Document(next(output.glob("06-*.docx")))
    resolution_text = "\n".join(paragraph.text for paragraph in resolution.paragraphs)
    assert "应到委员3名，实到委员3名" in resolution_text
    assert "董事会审计委员会工作细则" in resolution_text
    assert "尚需提交公司董事会审议" in resolution_text
    assert len(resolution.tables) == 1
    assert "示例董事" not in "".join(resolution.tables[0]._tbl.itertext())
    assert all(
        run.bold is not True
        for paragraph in resolution.paragraphs
        if any(marker in paragraph.text for marker in ("决议内容", "表决结果", "回避表决情况", "提交公司董事会"))
        for run in paragraph.runs
    )

    minutes = Document(next(output.glob("07-*.docx")))
    minutes_text = "\n".join(paragraph.text for paragraph in minutes.paragraphs)
    assert "同意提交董事会审议" in minutes_text
    assert "董事会审计委员会会议结束" in minutes_text
    assert len(minutes.tables) == 1
    assert "示例董事" not in "".join(minutes.tables[0]._tbl.itertext())


def test_host_script_uses_custom_host_filename_and_full_proposal_flow():
    meeting = sample_meeting()
    meeting["include_host_script"] = True
    meeting["host_name"] = "自定义主持人"
    meeting["proposals"][0]["recused_person_ids"] = [2]
    meeting["proposals"][0]["recused_person_names"] = ["董事2"]
    meeting["proposals"][0]["vote"] = {"agree": 8, "oppose": 0, "abstain": 0, "recuse": 1}
    meeting["proposals"][0]["director_votes"] = {
        **{str(index): "agree" for index in range(1, 10)},
        "2": "recuse",
    }

    result = generate_package(meeting, run_word_validation=False)
    output = Path(result["output_dir"])
    host_path = next(output.glob("08-*.docx"))
    assert "自定义主持人" in host_path.name

    host_doc = Document(host_path)
    all_text = "\n".join(
        cell.text
        for table in host_doc.tables
        for row in table.rows
        for cell in row.cells
    )
    heading_text = "\n".join(paragraph.text for paragraph in host_doc.paragraphs)
    assert "主持人：自定义主持人" in heading_text
    assert "关于设立研发中心的议案" in all_text
    assert "这是第1项议案的测试正文" in all_text
    assert "关联董事董事2对本议案回避表决" in all_text
    assert "同意 8 票" in all_text
    assert "尚需提交公司股东会审议" in all_text
    assert "韦董事长" not in heading_text + all_text

@pytest.mark.parametrize(
    ("meeting_type", "membership", "body", "participant", "rule", "template_prefix"),
    [
        ("strategy_committee", "战略委员会", "董事会战略委员会", "委员", "董事会战略委员会工作细则", "01 第四届董事会战略委员会"),
        ("nomination_committee", "提名委员会", "董事会提名委员会", "委员", "董事会提名委员会工作细则", "01 第四届董事会提名委员会"),
        ("remuneration_committee", "薪酬与考核委员会", "董事会薪酬与考核委员会", "委员", "董事会薪酬与考核委员会工作细则", "01 第四届董事会薪酬与考核委员会"),
        ("independent_director_meeting", "独立董事专门会议", "董事会独立董事专门会议", "独立董事", "独立董事工作制度", "01 第四届董事会独立董事专门会议"),
    ],
)
def test_generate_other_special_meeting_packages(
    meeting_type: str,
    membership: str,
    body: str,
    participant: str,
    rule: str,
    template_prefix: str,
):
    meeting = sample_meeting()
    meeting["meeting_type"] = meeting_type
    meeting["meeting_number"] = "第三次"
    for person in meeting["people_snapshot"][:3]:
        person["committee_memberships"] = [membership]
        person["committee_chairs"] = [membership] if person["id"] == 1 else []
    meeting["attendance"] = meeting["attendance"][:3]
    for proposal in meeting["proposals"]:
        proposal["vote"] = {"agree": 3, "oppose": 0, "abstain": 0, "recuse": 0}
        proposal["director_votes"] = {str(index): "agree" for index in range(1, 4)}
        proposal["submit_to_board"] = True

    result = generate_package(meeting, run_word_validation=False)
    output = Path(result["output_dir"])
    generated = sorted(output.glob("*.docx"))

    assert len(generated) == 8
    assert result["manifest"]["meeting"] == f"第一届{body}第三次会议"
    assert result["manifest"]["templates"]["notice"]["filename"] == "01-会议通知.docx"

    agenda_text = "\n".join(paragraph.text for paragraph in Document(next(output.glob("02-*.docx"))).paragraphs)
    assert agenda_text.count("这是第") == 0
    assert "关于设立研发中心的议案" in agenda_text
    assert "关于年度预算的议案" in agenda_text

    proposal = Document(next(output.glob("0301-*.docx")))
    proposal_text = "\n".join(paragraph.text for paragraph in proposal.paragraphs)
    assert "这是第1项议案的测试正文" in proposal_text
    assert "本段为模板占位内容" not in proposal_text
    assert "尚需提交公司董事会审议" in proposal_text
    assert not proposal.tables

    resolution = Document(next(output.glob("06-*.docx")))
    resolution_text = "\n".join(paragraph.text for paragraph in resolution.paragraphs)
    assert f"应到{participant}3名，实到{participant}3名" in resolution_text
    assert rule in resolution_text
    assert "关于年度预算的议案" in resolution_text
    assert len(resolution.tables) == 1
    assert "示例董事" not in "".join(resolution.tables[0]._tbl.itertext())

    minutes = Document(next(output.glob("07-*.docx")))
    minutes_text = "\n".join(paragraph.text for paragraph in minutes.paragraphs)
    assert "同意提交董事会审议" in minutes_text
    assert f"本次{body}会议结束" in minutes_text
    assert len(minutes.tables) == 1
    assert "示例董事" not in "".join(minutes.tables[0]._tbl.itertext())
