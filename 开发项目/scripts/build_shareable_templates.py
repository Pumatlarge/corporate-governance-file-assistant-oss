from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
TARGET_TEMPLATE_DIR = PROJECT_ROOT / "会议文件模板-脱敏版"
PRIVACY_SCRUB = Path(os.environ.get("PRIVACY_SCRUB_SCRIPT", "privacy_scrub.py"))

MEETING_TYPES = {
    "board": "董事会",
    "audit_committee": "审计委员会",
    "strategy_committee": "战略委员会",
    "nomination_committee": "提名委员会",
    "remuneration_committee": "薪酬与考核委员会",
    "independent_director_meeting": "独立董事专门会议",
}

COMMITTEE_NAMES = {
    "audit_committee": "审计委员会",
    "strategy_committee": "战略委员会",
    "nomination_committee": "提名委员会",
    "remuneration_committee": "薪酬与考核委员会",
    "independent_director_meeting": "独立董事专门会议",
}

TARGET_FILENAMES = {
    "notice": "01-会议通知.docx",
    "agenda": "02-会议议程.docx",
    "proposal": "03-议案模板.docx",
    "attendance": "04-签到册.docx",
    "ballot": "05-表决票.docx",
    "resolution": "06-会议决议.docx",
    "minutes": "07-会议记录.docx",
    "host_script": "08-主持人串词.docx",
}


def _person(index: int) -> dict:
    name = f"示例董事{index}"
    memberships = list(COMMITTEE_NAMES.values()) if index <= 3 else []
    return {
        "id": index,
        "name": name,
        "salutation": "先生" if index % 2 else "女士",
        "roles": ["董事长"] if index == 1 else ["董事"],
        "categories": ["director"],
        "active": True,
        "sort_order": index,
        "is_chairperson": index == 1,
        "is_board_secretary": False,
        "committee_memberships": memberships,
        "committee_chairs": memberships if index == 1 else [],
        "source_url": "",
        "source_date": "",
        "source_kind": "manual",
        "confidence": "confirmed",
    }


def _safe_meeting(meeting_type: str) -> dict:
    people = [_person(index) for index in range(1, 10)]
    people.append(
        {
            "id": 10,
            "name": "示例记录人",
            "salutation": "女士",
            "roles": ["董事会秘书"],
            "categories": ["secretary"],
            "active": True,
            "sort_order": 10,
            "is_chairperson": False,
            "is_board_secretary": True,
            "committee_memberships": [],
            "committee_chairs": [],
            "source_url": "",
            "source_date": "",
            "source_kind": "manual",
            "confidence": "confirmed",
        }
    )
    participants = people[:9] if meeting_type == "board" else people[:3]
    vote_count = len(participants)
    proposal = {
        "order": 1,
        "title": "关于示例事项的议案",
        "body_json": {
            "type": "doc",
            "content": [
                {
                    "type": "paragraph",
                    "content": [
                        {
                            "type": "text",
                            "text": "本段为模板占位内容，生成文件时将替换为用户填写的议案正文。",
                        }
                    ],
                }
            ],
        },
        "vote": {"agree": vote_count, "oppose": 0, "abstain": 0, "recuse": 0},
        "director_votes": {str(person["id"]): "agree" for person in participants},
        "recused_person_ids": [],
        "recused_person_names": [],
        "submit_to_shareholders": False,
        "submit_to_board": meeting_type != "board",
        "reviews": [],
        "decision_result": "通过",
    }
    company = {
        "full_name": "示例股份有限公司",
        "short_name": "示例公司",
        "stock_code": "000000",
        "exchange": "示例证券交易所",
        "board_term": "第一届",
        "default_venue": "示例会议室",
        "default_mode": "现场结合通讯方式",
        "contact_name": "示例记录人",
        "contact_phone": "000-00000000",
        "notice_delivery_method": "电子邮件",
        "charter_name": "示例股份有限公司章程",
        "committees": [],
    }
    return {
        "company_id": 1,
        "company_snapshot": company,
        "people_snapshot": people,
        "meeting_type": meeting_type,
        "board_term": "第一届",
        "meeting_number": "第一次",
        "held_at": "2026-01-08T10:00:00",
        "notice_at": "2026-01-05T09:00:00",
        "venue": "示例会议室",
        "mode": "现场结合通讯方式",
        "convener_name": "示例董事1",
        "host_name": "示例董事1",
        "recorder_name": "示例记录人",
        "contact_name": "示例记录人",
        "contact_phone": "000-00000000",
        "notice_delivery_method": "电子邮件",
        "custom_note": "",
        "attendance": [
            {
                "person_id": person["id"],
                "person_name": person["name"],
                "status": "onsite",
                "proxy_person_id": None,
                "proxy_person_name": "",
            }
            for person in participants
        ],
        "proposals": [proposal],
        "include_host_script": meeting_type == "board",
    }


def _document_key(path: Path) -> str | None:
    prefix = path.name[:2]
    return {
        "01": "notice",
        "02": "agenda",
        "03": "proposal",
        "04": "attendance",
        "05": "ballot",
        "06": "resolution",
        "07": "minutes",
        "08": "host_script",
    }.get(prefix)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def main() -> int:
    source_template_dir = TARGET_TEMPLATE_DIR
    if not source_template_dir.is_dir():
        raise SystemExit(f"模板目录不存在：{source_template_dir}")
    if not PRIVACY_SCRUB.is_file():
        raise SystemExit(f"隐私元数据清理工具不存在：{PRIVACY_SCRUB}")

    with tempfile.TemporaryDirectory(prefix="board-template-sanitize-") as temp_name:
        temp_root = Path(temp_name)
        os.environ["BOARD_DOC_TEMPLATE_DIR"] = str(source_template_dir)
        os.environ["BOARD_DOC_DATA_DIR"] = str(temp_root / "data")
        os.environ["BOARD_DOC_OUTPUT_DIR"] = str(temp_root / "generated")
        sys.path.insert(0, str(PROJECT_ROOT / "backend"))
        from app import database
        from app.docx_engine import generate_meeting_package

        database.initialize_database()

        hashes: dict[str, dict[str, str]] = {}
        for meeting_type in MEETING_TYPES:
            result = generate_meeting_package(
                copy.deepcopy(_safe_meeting(meeting_type)),
                run_word_validation=False,
            )
            generated_dir = Path(result["output_dir"])
            target_dir = TARGET_TEMPLATE_DIR / meeting_type
            target_dir.mkdir(parents=True, exist_ok=True)
            hashes[meeting_type] = {}
            for generated in sorted(generated_dir.glob("*.docx")):
                key = _document_key(generated)
                if key is None or (key == "host_script" and meeting_type != "board"):
                    continue
                target = target_dir / TARGET_FILENAMES[key]
                staged = temp_root / f"{meeting_type}-{key}.docx"
                subprocess.run(
                    [sys.executable, str(PRIVACY_SCRUB), str(generated), "--out", str(staged)],
                    check=True,
                )
                shutil.copy2(staged, target)
                hashes[meeting_type][key] = _sha256(target)

        manifest = TARGET_TEMPLATE_DIR / "template_hashes.json"
        manifest.write_text(
            json.dumps(hashes, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        readme = TARGET_TEMPLATE_DIR / "README-脱敏说明.txt"
        readme.write_text(
            "本目录仅包含程序实际使用的脱敏 DOCX 模板。\n"
            "公司、人名、地点、电话、议案内容均为明显的示例占位信息，个人元数据已清理。\n"
            "原始会议材料、签名、印章、已签署 PDF 和过程文件未复制到本目录，也不会打包进可分享版程序。\n",
            encoding="utf-8",
        )

    print(f"已生成脱敏模板：{TARGET_TEMPLATE_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
