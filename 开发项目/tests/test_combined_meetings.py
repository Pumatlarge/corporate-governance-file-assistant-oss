from pathlib import Path
import copy
import zipfile

from docx import Document

from app.docx_engine import generate_meeting_package
from app import docx_engine
from app.main import _normalize_person
from app.providers import infer_committee_assignments, infer_director_kind, parse_committee_disclosure
from app.validation import validate_meeting
from app.meeting_bundle import materialize_meeting
from test_generation import sample_meeting


def combined_meeting() -> dict:
    meeting = sample_meeting()
    for person in meeting["people_snapshot"][:3]:
        person["committee_memberships"] = ["审计委员会"]
    meeting["people_snapshot"][1]["committee_chairs"] = ["审计委员会"]
    audit_attendance = meeting["attendance"][:3]
    meeting.update(
        {
            "meeting_type": "board",
            "meeting_types": ["board", "audit_committee"],
            "meeting_numbers": {"board": "第二次", "audit_committee": "第三次"},
            "convener_names": {"board": "董事1", "audit_committee": "董事2"},
            "host_names": {"board": "董事1", "audit_committee": "董事2"},
            "attendance_by_type": {
                "board": meeting["attendance"],
                "audit_committee": audit_attendance,
            },
        }
    )
    for proposal in meeting["proposals"]:
        proposal["meeting_votes"] = {
            "board": {
                "vote": {"agree": 9, "oppose": 0, "abstain": 0, "recuse": 0},
                "director_votes": {str(index): "agree" for index in range(1, 10)},
                "recused_person_ids": [],
                "recused_person_names": [],
                "decision_result": "通过",
            },
            "audit_committee": {
                "vote": {"agree": 3, "oppose": 0, "abstain": 0, "recuse": 0},
                "director_votes": {str(index): "agree" for index in range(1, 4)},
                "recused_person_ids": [],
                "recused_person_names": [],
                "decision_result": "通过",
            },
        }
    return meeting


def independent_combined_meeting() -> dict:
    meeting = combined_meeting()
    board_proposals = copy.deepcopy(meeting["proposals"])
    audit_proposal = copy.deepcopy(meeting["proposals"][1])
    audit_proposal["order"] = 1
    audit_proposal["vote"] = {"agree": 3, "oppose": 0, "abstain": 0, "recuse": 0}
    audit_proposal["director_votes"] = {str(index): "agree" for index in range(1, 4)}
    audit_proposal["recused_person_ids"] = []
    audit_proposal["recused_person_names"] = []
    audit_proposal.pop("meeting_votes", None)
    for proposal in board_proposals:
        proposal.pop("meeting_votes", None)
    meeting["proposals"] = board_proposals
    meeting["proposals_by_type"] = {
        "board": board_proposals,
        "audit_committee": [audit_proposal],
    }
    return meeting


def test_committee_roles_are_inferred_and_remain_explicit():
    memberships, chairs = infer_committee_assignments(
        ["独立董事", "审计委员会主任委员", "提名委员会委员"]
    )
    assert "审计委员会" in memberships
    assert "提名委员会" in memberships
    assert "独立董事专门会议" in memberships
    assert chairs == ["审计委员会"]


def test_non_independent_director_is_not_treated_as_independent():
    memberships, _ = infer_committee_assignments(["非独立董事"])
    assert "独立董事专门会议" not in memberships
    assert infer_director_kind(["非独立董事"], True) == "non_independent"
    assert infer_director_kind(["独立董事"], True) == "independent"


def test_legacy_director_kind_is_backfilled_from_roles():
    independent = _normalize_person(
        {"categories": ["director"], "roles": ["独立董事"], "director_kind": ""}
    )
    non_independent = _normalize_person(
        {"categories": ["director"], "roles": ["非独立董事"], "director_kind": ""}
    )
    assert independent["director_kind"] == "independent"
    assert non_independent["director_kind"] == "non_independent"


def test_official_committee_election_notice_is_parsed_by_clause():
    text = """
    1.选举范甲宁先生、示乙安先生、例丙和先生担任公司第四届董事会战略委员会委员，
    并由范甲宁先生担任公司第四届董事会战略委员会召集人。
    2.选举范丁宁女士、示戊安先生、例己和先生担任公司第四届董事会审计委员会委员，
    并由范丁宁女士担任公司第四届董事会审计委员会召集人。
    """
    names = ["范甲宁", "示乙安", "例丙和", "范丁宁", "示戊安", "例己和"]
    parsed = parse_committee_disclosure(text, names)
    assert parsed["战略委员会"] == {
        "members": ["范甲宁", "示乙安", "例丙和"],
        "chair": "范甲宁",
    }
    assert parsed["审计委员会"] == {
        "members": ["范丁宁", "示戊安", "例己和"],
        "chair": "范丁宁",
    }


def test_official_adjusted_committee_roster_is_parsed():
    text = """
    调整后，公司第五届董事会各专门委员会成员如下：
    一、战略委员会成员：齐新会（主任委员）、朱凌霄、夏军民；
    二、审计委员会成员：夏军民（主任委员）、许新强、丁鲲；
    """
    names = ["齐新会", "朱凌霄", "夏军民", "许新强", "丁鲲"]
    parsed = parse_committee_disclosure(text, names)
    assert parsed["战略委员会"]["chair"] == "齐新会"
    assert parsed["审计委员会"] == {
        "members": ["夏军民", "许新强", "丁鲲"],
        "chair": "夏军民",
    }


def test_official_numbered_committee_rosters_are_parsed():
    text = """
    董事会选举产生第五届董事会各专门委员会委员及主任委员，具体情况如下：
    1、战略委员会：丁建文先生（主任委员）、王先酉先生、周丰良先生；
    2、审计委员会：万平女士（主任委员）、张颖先生、丁婷女士；
    3、薪酬与考核委员会：王先酉先生（主任委员）、万平女士、林常青先生；
    4、提名委员会：张颖先生（主任委员）、王先酉先生、丁建文先生。
    """
    names = ["丁建文", "王先酉", "周丰良", "万平", "张颖", "丁婷", "林常青"]
    parsed = parse_committee_disclosure(text, names)
    assert parsed["审计委员会"] == {
        "members": ["万平", "张颖", "丁婷"],
        "chair": "万平",
    }
    assert parsed["战略委员会"]["chair"] == "丁建文"
    assert parsed["薪酬与考核委员会"]["chair"] == "王先酉"
    assert parsed["提名委员会"]["chair"] == "张颖"


def test_official_adjusted_people_below_heading_are_parsed():
    text = """
    调整后公司审计委员会人员如下：
    阳秋林（召集人、会计专业独立董事）、胡型（独立董事）、王翔（董事）；
    """
    parsed = parse_committee_disclosure(text, ["阳秋林", "胡型", "王翔"])
    assert parsed["审计委员会"] == {
        "members": ["阳秋林", "胡型", "王翔"],
        "chair": "阳秋林",
    }


def test_combined_meeting_validates_each_body():
    result = validate_meeting(combined_meeting())
    assert result["valid"] is True
    assert set(result["sessions"]) == {"board", "audit_committee"}
    assert result["sessions"]["board"]["actual_count"] == 9
    assert result["sessions"]["audit_committee"]["actual_count"] == 3


def test_independent_proposals_are_materialized_per_meeting():
    meeting = independent_combined_meeting()
    board = materialize_meeting(meeting, "board")
    audit = materialize_meeting(meeting, "audit_committee")

    assert [item["title"] for item in board["proposals"]] == [
        "关于设立研发中心的议案",
        "关于年度预算的议案",
    ]
    assert [item["title"] for item in audit["proposals"]] == ["关于年度预算的议案"]
    assert "proposals_by_type" not in board
    assert "proposals_by_type" not in audit


def test_missing_key_in_independent_map_does_not_fall_back_to_board_proposals():
    meeting = independent_combined_meeting()
    meeting["proposals_by_type"].pop("audit_committee")
    audit = materialize_meeting(meeting, "audit_committee")
    assert audit["proposals"] == []


def test_independent_combined_meeting_validates_each_proposal_list():
    result = validate_meeting(independent_combined_meeting())
    assert result["valid"] is True
    assert set(result["sessions"]) == {"board", "audit_committee"}


def test_combined_meeting_generates_one_zip_with_subfolders():
    result = generate_meeting_package(combined_meeting(), run_word_validation=False)
    output = Path(result["output_dir"])
    assert output.exists()
    assert len(result["packages"]) == 2
    assert len(list(output.glob("*/*.docx"))) == 16
    with zipfile.ZipFile(result["zip_path"]) as archive:
        names = archive.namelist()
    assert any(name.startswith("董事会/") for name in names)
    assert any(name.startswith("董事会审计委员会/") for name in names)
    for meeting_dir in output.iterdir():
        if not meeting_dir.is_dir():
            continue
        for pattern in ("06-*.docx", "07-*.docx"):
            generated = Document(next(meeting_dir.glob(pattern)))
            assert len(generated.tables) == 1
            assert "示例董事" not in "".join(generated.tables[0]._tbl.itertext())


def test_independent_proposal_counts_control_each_generated_package():
    result = generate_meeting_package(independent_combined_meeting(), run_word_validation=False)
    output = Path(result["output_dir"])
    assert len(list(output.glob("董事会/03*.docx"))) == 2
    assert len(list(output.glob("董事会审计委员会/03*.docx"))) == 1
    assert len(list(output.glob("*/*.docx"))) == 15


def test_custom_meeting_and_committee_names_are_preserved():
    meeting = combined_meeting()
    meeting["meeting_labels"] = {"audit_committee": "可持续发展委员会"}
    meeting["committee_labels"] = {"audit_committee": "可持续发展委员会"}
    for person in meeting["people_snapshot"][:3]:
        person["committee_memberships"].append("可持续发展委员会")
    result = generate_meeting_package(meeting, run_word_validation=False)
    assert any(package["label"] == "可持续发展委员会" for package in result["packages"])
    assert (Path(result["output_dir"]) / "可持续发展委员会").is_dir()


def test_selected_meeting_can_be_recorded_as_other_review():
    meeting = combined_meeting()
    meeting["proposals"][0]["reviews"] = [
        {
            "body_name": "审计委员会",
            "meeting_type": "audit_committee",
            "meeting_term": "第四届",
            "meeting_number": "第三次",
            "result": "审议通过",
            "custom_text": "",
        }
    ]
    result = validate_meeting(meeting)
    assert result["valid"] is True


def test_combined_meeting_skips_slow_word_qa(monkeypatch):
    def unexpected_word_qa(*_args, **_kwargs):
        raise AssertionError("组合会议不应逐份启动 Word")

    monkeypatch.setattr(docx_engine, "run_word_qa", unexpected_word_qa)
    result = generate_meeting_package(combined_meeting(), run_word_validation=True)
    warning = result["manifest"]["word_qa_warning"]
    assert "跳过自动 Word/PDF 排版校验" in warning
    assert all(
        package["manifest"]["word_qa_warning"] == warning
        for package in result["packages"]
    )
