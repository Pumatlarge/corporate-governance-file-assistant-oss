from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from lxml import etree

from . import database
from .config import settings
from .security import protect_bytes, protect_text, unprotect_text
from .word_qa import run_word_qa, word_processes_running


MAX_SOURCE_BYTES = 25 * 1024 * 1024
RATIO_TOLERANCE = 0.0002
SOURCE_ROOT = settings.data_dir / "shareholder-sources"
TEMPLATE_ROOT = settings.template_dir / "shareholder_meeting"
PARSER_VERSION = "2"
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
PKG_NS = "http://schemas.microsoft.com/office/2006/xmlPackage"
NS = {"w": W_NS, "pkg": PKG_NS}


def _safe_filename(value: str, limit: int = 110) -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    return value[:limit] or "未命名"


def _number(value: Any) -> int:
    text = re.sub(r"[^0-9-]", "", str(value or ""))
    return int(text) if text not in {"", "-"} else 0


def _decimal(value: Any) -> float:
    text = re.sub(r"[^0-9.\-]", "", str(value or ""))
    try:
        return float(text)
    except ValueError:
        return 0.0


def _node_text(node: etree._Element) -> str:
    return "".join(node.xpath(".//w:t/text()", namespaces=NS)).strip()


def _document_blocks(document: etree._Element) -> list[dict[str, Any]]:
    body = document.find(f".//{{{W_NS}}}body")
    if body is None:
        return []
    blocks: list[dict[str, Any]] = []
    for child in body:
        if child.tag == f"{{{W_NS}}}p":
            text = _node_text(child)
            if text:
                blocks.append({"type": "paragraph", "text": text})
        elif child.tag == f"{{{W_NS}}}tbl":
            rows: list[list[str]] = []
            for tr in child.xpath("./w:tr", namespaces=NS):
                rows.append([_node_text(tc) for tc in tr.xpath("./w:tc", namespaces=NS)])
            blocks.append({"type": "table", "rows": rows})
    return blocks


def _flat_opc_blocks(content: bytes) -> list[dict[str, Any]]:
    root = etree.fromstring(content)
    found = root.xpath(
        ".//pkg:part[@pkg:name='/word/document.xml']/pkg:xmlData/w:document",
        namespaces=NS,
    )
    if not found:
        raise ValueError("Flat OPC 文件缺少 /word/document.xml")
    return _document_blocks(found[0])


def _docx_blocks(content: bytes) -> list[dict[str, Any]]:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        document = etree.fromstring(archive.read("word/document.xml"))
    return _document_blocks(document)


def _legacy_doc_to_docx(content: bytes) -> bytes:
    if sys.platform != "win32":
        raise ValueError("真正的旧版 DOC 仅能在安装 Microsoft Word 的 Windows 环境转换")
    with tempfile.TemporaryDirectory(prefix="shareholder-doc-convert-") as temp_name:
        temp = Path(temp_name)
        source = temp / "source.doc"
        target = temp / "converted.docx"
        source.write_bytes(content)
        command = [sys.executable, "-m", "app.legacy_doc_worker", str(source), str(target)]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired as exc:
            raise ValueError("旧版 DOC 转换超过 60 秒，已安全终止；请在 Word 中另存为 DOCX 后重试") from exc
        if result.returncode != 0 or not target.exists():
            detail = (result.stderr or result.stdout or "转换失败").strip()
            raise ValueError(f"旧版 DOC 无法转换：{detail[-300:]}")
        return target.read_bytes()


def extract_source(filename: str, content: bytes) -> tuple[str, list[dict[str, Any]]]:
    if len(content) > MAX_SOURCE_BYTES:
        raise ValueError("公告文件不能超过 25MB")
    suffix = Path(filename).suffix.lower()
    if suffix not in {".doc", ".docx"}:
        raise ValueError("仅支持 DOC、DOCX 公告文件")
    stripped = content.lstrip()
    if stripped.startswith(b"<?xml") or b"schemas.microsoft.com/office/2006/xmlPackage" in content[:4096]:
        return "flat_opc", _flat_opc_blocks(content)
    if content.startswith(b"PK"):
        return "docx", _docx_blocks(content)
    if content.startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
        return "legacy_doc", _docx_blocks(_legacy_doc_to_docx(content))
    raise ValueError("无法识别公告文件格式；请确认文件可由 Microsoft Word 正常打开")


def _plain_text(blocks: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for block in blocks:
        if block["type"] == "paragraph":
            lines.append(block["text"])
        else:
            lines.extend("\t".join(row) for row in block["rows"] if any(row))
    return "\n".join(lines)


def _exchange(text: str, stock_code: str) -> str:
    if "上海证券交易所" in text or stock_code.startswith("6"):
        return "sse"
    if "深圳证券交易所" in text or stock_code.startswith(("0", "3")):
        return "szse"
    if "北京证券交易所" in text or stock_code.startswith(("4", "8", "9")):
        return "bse"
    return "unknown"


def _first_match(patterns: list[str], text: str) -> str:
    for pattern in patterns:
        found = re.search(pattern, text, re.S)
        if found:
            return found.group(1).strip()
    return ""


def _proposal_number_title(text: str) -> tuple[str, str] | None:
    normalized = re.sub(r"\s+", "", text)
    # 公告标题既可能写成“1.关于……的议案”，也常写成
    # “1.审议通过《关于……的议案》”。书名号不应妨碍识别议案边界。
    match = re.match(r"^(\d+(?:\.\d+)?)[、.．]?(?:审议通过)?(.+议案》?)$", normalized)
    if not match:
        return None
    return match.group(1), match.group(2)


def _explicit_result(value: str) -> str:
    """Return only a concrete exchange result, never a template choice."""
    normalized = re.sub(r"\s+", "", value or "").strip("[]【】")
    if not normalized or ("通过" in normalized and "不通过" in normalized):
        return ""
    if "不通过" in normalized or "未通过" in normalized or "否决" in normalized:
        return "不通过"
    if "通过" in normalized:
        return "通过"
    if "当选" in normalized and "未当选" not in normalized:
        return "当选"
    if "未当选" in normalized:
        return "未当选"
    return ""


def _vote_result(vote: dict[str, Any], special_resolution: bool = False) -> str:
    total = sum(_number(vote.get(key)) for key in ("agree", "oppose", "abstain"))
    if total <= 0:
        return ""
    threshold = 2 / 3 if special_resolution else 1 / 2
    return "通过" if _number(vote.get("agree")) / total > threshold else "不通过"


def _actionable_placeholders(text: str) -> list[str]:
    """Exclude SSE format-guide markers that do not represent meeting facts."""
    candidates = re.findall(r"\[[^\]\n]{1,120}\]|【[^】\n]{1,120}】", text)
    result: list[str] = []
    for candidate in candidates:
        inner = candidate[1:-1].strip()
        compact = re.sub(r"\s+", "", inner)
        if (
            re.fullmatch(r"X+", compact, re.I)
            or "通过/不通过" in compact
            or "有/无" in compact
            or compact.startswith("注：")
            or compact.startswith("注:")
        ):
            continue
        result.append(candidate)
    return sorted(set(result))


def _vote_from_rows(rows: list[list[str]]) -> dict[str, Any] | None:
    for row in rows:
        if len(row) >= 7 and (row[0] in {"普通股", "A股"} or row[0].startswith("普通股")):
            return {
                "agree": _number(row[1]), "agree_ratio": _decimal(row[2]),
                "oppose": _number(row[3]), "oppose_ratio": _decimal(row[4]),
                "abstain": _number(row[5]), "abstain_ratio": _decimal(row[6]),
            }
    return None


def _parse_minor_table(rows: list[list[str]]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if len(row) >= 8 and re.fullmatch(r"\d+(?:\.\d+)?", row[0].strip()):
            result[row[0].strip()] = {
                "agree": _number(row[2]), "agree_ratio": _decimal(row[3]),
                "oppose": _number(row[4]), "oppose_ratio": _decimal(row[5]),
                "abstain": _number(row[6]), "abstain_ratio": _decimal(row[7]),
            }
    return result


def parse_announcement(filename: str, content: bytes) -> dict[str, Any]:
    kind, blocks = extract_source(filename, content)
    text = _plain_text(blocks)
    compact = re.sub(r"[ \t]+", "", text)
    stock_code = _first_match([r"证券代码[:：]\s*(\d{6})", r"股票代码[:：]\s*(\d{6})"], text)
    source_exchange = _exchange(text, stock_code)
    company_name = _first_match(
        [r"([\u4e00-\u9fffA-Za-z0-9（）()]+股份有限公司)(?=\d{4}年|第\d|\s*\n)",
         r"([\u4e00-\u9fffA-Za-z0-9（）()]+有限责任公司)(?=\d{4}年|第\d|\s*\n)"],
        text,
    )
    short_name = _first_match([r"证券简称[:：]\s*([^\s\n]+)", r"股票简称[:：]\s*([^\s\n]+)"], text)
    meeting_name = ""
    for block in blocks:
        if block["type"] != "paragraph":
            continue
        value = block["text"].strip()
        if "股东" in value and re.search(r"股东(?:大)?会$", value):
            meeting_name = value.replace(company_name, "").strip()
            if meeting_name:
                break
    if not meeting_name:
        meeting_name = _first_match(
            [rf"{re.escape(company_name)}([^\n]{{2,80}}?股东(?:大)?会)(?:决议)?公告", r"([^\n]{2,80}?股东(?:大)?会)(?:决议)?公告"],
            text,
        )
    meeting_date = _first_match(
        [r"股东(?:大)?会召开的时间[:：]\s*(\d{4}年\d{1,2}月\d{1,2}日)",
         r"现场会议召开时间[:：]\s*(\d{4}年\d{1,2}月\d{1,2}日)"],
        compact,
    )
    venue = _first_match(
        [r"股东(?:大)?会召开的地点[:：]\s*([^\n]+)", r"现场会议召开地点[:：]\s*([^\n]+)"],
        text,
    )
    mode = _first_match([r"会议召开方式[:：]\s*([^\n。]+)", r"召开方式[:：]\s*([^\n。]+)"], text)
    convener = _first_match([r"会议召集人[:：]\s*([^\n。]+)", r"召集人[:：]\s*([^\n。]+)"], text)
    host = _first_match([r"会议主持人[:：]\s*([^\n。]+)", r"主持人[:：]\s*([^\n。]+)"], text)
    attendance = {"shareholder_count": 0, "represented_shares": 0, "total_share_ratio": 0.0,
                  "voting_share_ratio": 0.0, "total_shares": 0, "non_voting_shares": 0, "voting_shares": 0}
    for block in blocks:
        if block["type"] != "table":
            continue
        for row in block["rows"]:
            if len(row) < 2:
                continue
            label, value = re.sub(r"\s+", "", row[0]), row[1]
            if "出席会议的股东和代理人人数" in label:
                attendance["shareholder_count"] = _number(value)
            elif "出席会议的股东所持有的表决权数量" in label and "比例" not in label:
                attendance["represented_shares"] = _number(value)
            elif "出席会议的股东所持有表决权数量占公司表决权数量的比例" in label:
                attendance["voting_share_ratio"] = _decimal(value)
    narrative_attendance = re.search(
        r"(?:股东及股东(?:授权)?代理人|股东和代理人)(?:共计|共)?\s*(\d+)\s*[名人].{0,30}?代表(?:公司有表决权的)?股份(?:总数)?\s*([\d,]+)\s*股.{0,40}?([\d.]+)\s*[％%]",
        compact,
    )
    if narrative_attendance:
        attendance["shareholder_count"] = attendance["shareholder_count"] or _number(narrative_attendance.group(1))
        attendance["represented_shares"] = attendance["represented_shares"] or _number(narrative_attendance.group(2))
        attendance["voting_share_ratio"] = attendance["voting_share_ratio"] or _decimal(narrative_attendance.group(3))

    proposals: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    minority: dict[str, dict[str, Any]] = {}
    for block in blocks:
        if block["type"] == "paragraph":
            value = block["text"].strip()
            proposal = _proposal_number_title(value)
            if proposal:
                number, title = proposal
                current = {
                    "number": number, "title": title, "kind": "ordinary", "result": "",
                    "vote": {}, "minority_vote": {}, "special_resolution": False,
                    "recusal_required": False, "recusal_names": [], "recusal_entities": [],
                    "discussion": "", "source_text": value,
                    "_result_explicit": False,
                }
                if "审议通过" in value:
                    current["result"] = "通过"
                    current["_result_explicit"] = True
            elif current and ("审议结果" in value or "表决结果" in value):
                result_text = value.split("：", 1)[-1].split(":", 1)[-1]
                explicit = _explicit_result(result_text)
                if explicit:
                    current["result"] = explicit
                    current["_result_explicit"] = True
            elif current and "同意" in value and "反对" in value and "弃权" in value:
                narrative_vote = re.search(
                    r"同意[^\d]*([\d,]+)股[^\d]*([\d.]+)%.*?反对[^\d]*([\d,]+)股[^\d]*([\d.]+)%.*?弃权[^\d]*([\d,]+)股[^\d]*([\d.]+)%",
                    value,
                )
                if narrative_vote:
                    vote = {
                        "agree": _number(narrative_vote.group(1)), "agree_ratio": _decimal(narrative_vote.group(2)),
                        "oppose": _number(narrative_vote.group(3)), "oppose_ratio": _decimal(narrative_vote.group(4)),
                        "abstain": _number(narrative_vote.group(5)), "abstain_ratio": _decimal(narrative_vote.group(6)),
                    }
                    current["vote"] = vote
                    current["eligible_shares"] = vote["agree"] + vote["oppose"] + vote["abstain"]
                    current["result"] = current["result"] or _vote_result(vote)
                    proposals.append(current)
                    current = None
        else:
            rows = block["rows"]
            if rows and "议案序号" in "".join(rows[0]) and "议案名称" in "".join(rows[0]):
                if "是否当选" in "".join(rows[0]):
                    for row in rows[1:]:
                        if len(row) >= 5 and row[0].strip():
                            proposals.append({
                                "number": row[0].strip(), "title": row[1].strip(), "kind": "cumulative",
                                "result": row[4].strip(), "elected_votes": _number(row[2]),
                                "elected_ratio": _decimal(row[3]), "vote": {}, "minority_vote": {},
                                "special_resolution": False, "recusal_required": False,
                                "recusal_names": [], "recusal_entities": [], "discussion": "",
                            })
                else:
                    minority.update(_parse_minor_table(rows))
                continue
            vote = _vote_from_rows(rows)
            if current and vote:
                current["vote"] = vote
                current["eligible_shares"] = vote["agree"] + vote["oppose"] + vote["abstain"]
                current["result"] = current["result"] or _vote_result(vote)
                proposals.append(current)
                current = None

    by_number = {item["number"]: item for item in proposals}
    for number, vote in minority.items():
        if number in by_number:
            by_number[number]["minority_vote"] = vote

    special_text = _first_match([r"特别决议议案[:：]\s*([^\n。]+)"], text)
    for number in re.findall(r"\d+(?:\.\d+)?", special_text):
        if number in by_number:
            by_number[number]["special_resolution"] = True
            if not by_number[number].get("_result_explicit"):
                by_number[number]["result"] = _vote_result(by_number[number].get("vote") or {}, True)
    for proposal in proposals:
        proposal.pop("_result_explicit", None)

    lawyer_firm = _first_match([r"律师事务所[:：]\s*([^\n]+)"], text)
    lawyer_names_text = _first_match([r"\n律师[:：]\s*([^\n]+)"], text)
    lawyer_names = [name.strip() for name in re.split(r"[、,，]", lawyer_names_text) if name.strip()]
    legal_opinion = _first_match([r"律师见证结论意见[:：]\s*(.+?)(?=\n(?:特此公告|[\u4e00-\u9fff]+股份有限公司|报备文件)|$)"], text)

    warnings: list[dict[str, str]] = []
    placeholders = _actionable_placeholders(text)
    for index, placeholder in enumerate(placeholders, start=1):
        warnings.append({"id": f"placeholder-{index}", "severity": "warning", "message": f"源公告仍含占位内容：{placeholder}"})
    if not proposals:
        warnings.append({"id": "no-proposals", "severity": "warning", "message": "未自动识别到有效议案，请手工添加或映射。"})
    for proposal in proposals:
        if proposal.get("vote") and attendance["represented_shares"] and proposal["eligible_shares"] != attendance["represented_shares"]:
            proposal["recusal_required"] = True

    resolved_results = [str(item.get("result") or "") for item in proposals]
    has_rejected = None
    if resolved_results and all(resolved_results):
        has_rejected = any(result in {"不通过", "未通过", "否决", "未当选"} for result in resolved_results)

    date_iso = ""
    if meeting_date:
        match = re.match(r"(\d{4})年(\d{1,2})月(\d{1,2})日", meeting_date)
        if match:
            date_iso = f"{int(match.group(1)):04d}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"
    data = {
        "company_full_name": company_name, "company_short_name": short_name,
        "stock_code": stock_code, "meeting_name": meeting_name, "meeting_date": date_iso,
        "meeting_time": "", "venue": venue, "mode": mode,
        "convener": convener or "董事会", "host": host, "recorder": "",
        "attendance": attendance, "directors": [], "executives": [],
        "board_secretary": "", "law_firm": "" if "[" in lawyer_firm else lawyer_firm,
        "lawyers": [] if any("[" in name for name in lawyer_names) else lawyer_names,
        "legal_opinion": legal_opinion, "has_rejected_proposals": has_rejected,
        "proposals": proposals, "listen_items": [], "shareholder_questions": "经会议主持人询问，与会股东无异议。",
        "counter_names": [], "supervisor_names": [], "source_placeholders": placeholders,
    }
    return {
        "kind": kind, "exchange": source_exchange, "parser_version": PARSER_VERSION,
        "data": data, "warnings": warnings, "preview_text": text[:120000],
        "source_sha256": hashlib.sha256(content).hexdigest(),
    }


def default_project(company: dict[str, Any]) -> dict[str, Any]:
    people = company.get("people") or []
    directors = [p["name"] for p in people if p.get("active", True) and "director" in (p.get("categories") or [])]
    executives = [p["name"] for p in people if p.get("active", True) and "executive" in (p.get("categories") or [])]
    chair = next((p["name"] for p in people if p.get("is_chairperson")), "")
    secretary = next((p["name"] for p in people if p.get("is_board_secretary")), "")
    return {
        "company_id": company["id"], "title": "新建股东会文件", "source_exchange": "unknown",
        "parser_version": PARSER_VERSION, "source_snapshot": {}, "overrides": [], "acknowledged_warnings": [],
        "change_reason": "用户核对修正",
        "data": {
            "company_full_name": company.get("full_name", ""), "company_short_name": company.get("short_name", ""),
            "stock_code": company.get("stock_code", ""), "meeting_name": "", "meeting_date": "", "meeting_time": "",
            "venue": company.get("default_venue", ""), "mode": company.get("default_mode", ""), "convener": "董事会",
            "host": chair, "recorder": secretary, "board_secretary": secretary, "directors": directors,
            "executives": executives, "law_firm": "", "lawyers": [], "legal_opinion": "",
            "has_rejected_proposals": None,
            "attendance": {"shareholder_count": 0, "represented_shares": 0, "total_share_ratio": 0,
                           "voting_share_ratio": 0,
                           "total_shares": 0, "non_voting_shares": 0, "voting_shares": 0},
            "proposals": [], "listen_items": [], "shareholder_questions": "经会议主持人询问，与会股东无异议。",
            "counter_names": [], "supervisor_names": [], "source_placeholders": [],
        },
    }


def validate_project(project: dict[str, Any]) -> dict[str, Any]:
    data = project.get("data") or {}
    errors: list[str] = []
    warnings: list[str] = []
    required = {
        "company_full_name": "公司全称", "meeting_name": "会议名称", "meeting_date": "会议日期",
        "meeting_time": "会议时间", "venue": "会议地点", "mode": "召开方式", "convener": "召集人",
        "host": "主持人", "recorder": "会议记录人", "board_secretary": "董事会秘书",
        "law_firm": "律师事务所", "legal_opinion": "律师见证结论意见",
    }
    for key, label in required.items():
        if not str(data.get(key) or "").strip():
            errors.append(f"请填写{label}。")
    if not data.get("directors"):
        errors.append("请填写出席董事名单。")
    if not data.get("lawyers"):
        errors.append("请填写见证律师。")
    attendance = data.get("attendance") or {}
    for key, label in (("shareholder_count", "出席股东人数"), ("represented_shares", "代表股份数")):
        if _number(attendance.get(key)) <= 0:
            errors.append(f"{label}必须大于零。")
    voting_shares = _number(attendance.get("voting_shares"))
    total_shares = _number(attendance.get("total_shares"))
    non_voting = _number(attendance.get("non_voting_shares"))
    if total_shares and voting_shares and total_shares - non_voting != voting_shares:
        errors.append("总股本减无表决权股份与有表决权股份不一致。")
    represented = _number(attendance.get("represented_shares"))
    if total_shares and represented:
        expected = represented * 100 / total_shares
        if abs(expected - _decimal(attendance.get("total_share_ratio"))) > RATIO_TOLERANCE:
            errors.append("出席股份占总股本比例与票数反算结果不一致。")
    if voting_shares and represented:
        expected = represented * 100 / voting_shares
        if abs(expected - _decimal(attendance.get("voting_share_ratio"))) > RATIO_TOLERANCE:
            errors.append("出席股份占有表决权股份比例与票数反算结果不一致。")
    if not data.get("proposals") and not data.get("listen_items"):
        errors.append("请至少添加一项表决议案或听取事项。")
    for proposal in data.get("proposals") or []:
        label = f"议案 {proposal.get('number') or '?'}"
        if not str(proposal.get("title") or "").strip():
            errors.append(f"{label}缺少名称。")
        if not str(proposal.get("result") or "").strip():
            errors.append(f"{label}尚未确认审议结果。")
        if proposal.get("kind") == "cumulative":
            if _number(proposal.get("elected_votes")) <= 0:
                errors.append(f"{label}缺少累积投票得票数。")
            continue
        vote = proposal.get("vote") or {}
        total = sum(_number(vote.get(key)) for key in ("agree", "oppose", "abstain"))
        if total <= 0:
            errors.append(f"{label}缺少有效表决票数。")
        eligible = _number(proposal.get("eligible_shares"))
        if eligible and total != eligible:
            errors.append(f"{label}同意、反对、弃权票数之和与有效表决权数不一致。")
        ratio_sum = sum(_decimal(vote.get(key)) for key in ("agree_ratio", "oppose_ratio", "abstain_ratio"))
        if abs(ratio_sum - 100) > 0.02:
            errors.append(f"{label}三项表决比例合计不是100%。")
        for name, count_key, ratio_key in (("同意", "agree", "agree_ratio"), ("反对", "oppose", "oppose_ratio"), ("弃权", "abstain", "abstain_ratio")):
            if total:
                expected = _number(vote.get(count_key)) * 100 / total
                if abs(expected - _decimal(vote.get(ratio_key))) > RATIO_TOLERANCE:
                    warnings.append(f"{label}{name}比例与票数反算结果不同，请确认交易所原值。")
        if proposal.get("recusal_required") and not (proposal.get("recusal_names") or proposal.get("recusal_entities")):
            difference = max(0, represented - (eligible or total))
            suffix = f"（差额{difference:,}股）" if difference else ""
            errors.append(f"{label}存在回避表决差额{suffix}，请填写回避人员或关联股东。")
        minority = proposal.get("minority_vote") or {}
        if minority:
            minority_total = sum(_number(minority.get(key)) for key in ("agree", "oppose", "abstain"))
            minority_ratio = sum(_decimal(minority.get(key)) for key in ("agree_ratio", "oppose_ratio", "abstain_ratio"))
            if minority_total <= 0 or abs(minority_ratio - 100) > 0.02:
                errors.append(f"{label}中小投资者表决数据不完整。")
    if data.get("has_rejected_proposals") is None:
        errors.append("请确认本次会议是否存在被否决议案。")
    source_warnings = (project.get("source_snapshot") or {}).get("warnings") or []
    acknowledged = set(project.get("acknowledged_warnings") or [])
    for issue in source_warnings:
        if issue.get("id") not in acknowledged:
            warnings.append(issue.get("message", "源公告存在待确认事项。"))
    return {"valid": not errors, "errors": errors, "warnings": warnings}


def _snapshot(project_id: int, payload: dict[str, Any], reason: str) -> dict[str, Any]:
    with database.connection() as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(version),0) FROM shareholder_versions WHERE shareholder_meeting_id=?",
            (project_id,),
        ).fetchone()
        version = int(row[0]) + 1
        cursor = conn.execute(
            "INSERT INTO shareholder_versions(shareholder_meeting_id,version,reason,payload_blob,created_at) VALUES(?,?,?,?,?)",
            (project_id, version, reason, protect_text(json.dumps(payload, ensure_ascii=False)), database.utc_now()),
        )
        version_id = int(cursor.lastrowid)
    return {"id": version_id, "shareholder_meeting_id": project_id, "version": version, "reason": reason}


def list_versions(project_id: int) -> list[dict[str, Any]]:
    with database.connection() as conn:
        rows = conn.execute(
            "SELECT id,shareholder_meeting_id,version,reason,created_at FROM shareholder_versions WHERE shareholder_meeting_id=? ORDER BY version DESC",
            (project_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def delete_version(project_id: int, version: int) -> bool:
    if not database.get_record("shareholder_meetings", project_id):
        raise KeyError("股东会项目不存在")
    with database.connection() as conn:
        cursor = conn.execute(
            "DELETE FROM shareholder_versions WHERE shareholder_meeting_id=? AND version=?",
            (project_id, version),
        )
        return cursor.rowcount > 0


def restore_version(project_id: int, version: int, reason: str) -> dict[str, Any]:
    current = database.get_record("shareholder_meetings", project_id)
    if not current:
        raise KeyError("股东会项目不存在")
    with database.connection() as conn:
        row = conn.execute(
            "SELECT payload_blob FROM shareholder_versions WHERE shareholder_meeting_id=? AND version=?",
            (project_id, version),
        ).fetchone()
    if not row:
        raise KeyError("历史版本不存在")
    _snapshot(project_id, _project_payload(current), f"恢复版本{version}前自动备份")
    payload = json.loads(unprotect_text(bytes(row["payload_blob"])))
    restored = database.update_record("shareholder_meetings", project_id, payload, status="draft")
    return restored or {}


def _project_payload(row: dict[str, Any]) -> dict[str, Any]:
    return {key: deepcopy(value) for key, value in row.items() if key not in {"id", "company_id", "status", "created_at", "updated_at"}}


def save_source(project_id: int, filename: str, content_type: str, content: bytes) -> dict[str, Any]:
    project = database.get_record("shareholder_meetings", project_id)
    if not project:
        raise KeyError("股东会项目不存在")
    parsed = parse_announcement(filename, content)
    SOURCE_ROOT.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}.bin"
    (SOURCE_ROOT / stored_name).write_bytes(protect_bytes(content))
    metadata = {
        "filename": Path(filename).name, "content_type": content_type, "byte_size": len(content),
        "sha256": parsed["source_sha256"], "kind": parsed["kind"], "exchange": parsed["exchange"],
    }
    now = database.utc_now()
    with database.connection() as conn:
        cursor = conn.execute(
            "INSERT INTO shareholder_sources(shareholder_meeting_id,payload_blob,encrypted_path,created_at,updated_at) VALUES(?,?,?,?,?)",
            (project_id, protect_text(json.dumps(metadata, ensure_ascii=False)), stored_name, now, now),
        )
        source_id = int(cursor.lastrowid)
    payload = _project_payload(project)
    original_data = deepcopy(payload.get("data") or {})
    parsed_data = parsed["data"]
    for key in ("company_full_name", "company_short_name", "stock_code", "meeting_name", "meeting_date", "meeting_time", "venue", "mode", "convener", "host", "law_firm", "lawyers", "legal_opinion", "has_rejected_proposals", "proposals"):
        if parsed_data.get(key) not in (None, "", [], {}):
            original_data[key] = parsed_data[key]
    original_data["attendance"] = parsed_data["attendance"]
    original_data["source_placeholders"] = parsed_data.get("source_placeholders") or []
    payload.update({
        "title": parsed_data.get("meeting_name") or payload.get("title") or Path(filename).stem,
        "source_exchange": parsed["exchange"], "parser_version": PARSER_VERSION,
        "source_snapshot": {key: value for key, value in parsed.items() if key not in {"data", "preview_text"}},
        "data": original_data, "acknowledged_warnings": [],
    })
    payload["source_snapshot"]["warnings"] = parsed["warnings"]
    payload["source_snapshot"]["preview_text"] = parsed["preview_text"]
    payload["source_snapshot"]["parsed_data"] = deepcopy(parsed_data)
    saved = database.update_record("shareholder_meetings", project_id, payload, status="draft") or {}
    _snapshot(project_id, payload, f"导入公告：{Path(filename).name}")
    return {"source": {"id": source_id, "shareholder_meeting_id": project_id, **metadata}, "project": saved}


def audit_overrides(payload: dict[str, Any]) -> dict[str, Any]:
    source = (payload.get("source_snapshot") or {}).get("parsed_data") or {}
    current = payload.get("data") or {}
    reason = str(payload.get("change_reason") or "用户核对修正").strip()
    existing = list(payload.get("overrides") or [])
    indexed = {(item.get("path"), json.dumps(item.get("new_value"), ensure_ascii=False, sort_keys=True)) for item in existing}

    def walk(original: Any, updated: Any, path: str) -> None:
        if isinstance(original, dict) and isinstance(updated, dict):
            for key, value in original.items():
                walk(value, updated.get(key), f"{path}.{key}" if path else key)
            return
        if original in (None, "", [], {}) or original == updated:
            return
        marker = (path, json.dumps(updated, ensure_ascii=False, sort_keys=True))
        if marker in indexed:
            return
        existing.append({
            "path": path, "source_value": original, "new_value": updated,
            "reason": reason, "changed_at": database.utc_now(),
        })
        indexed.add(marker)

    walk(source, current, "data")
    payload["overrides"] = existing
    return payload


def list_sources(project_id: int) -> list[dict[str, Any]]:
    with database.connection() as conn:
        rows = conn.execute(
            "SELECT id,shareholder_meeting_id,payload_blob,created_at FROM shareholder_sources WHERE shareholder_meeting_id=? ORDER BY id DESC",
            (project_id,),
        ).fetchall()
    result = []
    for row in rows:
        result.append({"id": row["id"], "shareholder_meeting_id": row["shareholder_meeting_id"],
                       "created_at": row["created_at"], **json.loads(unprotect_text(bytes(row["payload_blob"])))})
    return result


def delete_project_files(project_id: int) -> None:
    with database.connection() as conn:
        rows = conn.execute("SELECT encrypted_path FROM shareholder_sources WHERE shareholder_meeting_id=?", (project_id,)).fetchall()
    for row in rows:
        (SOURCE_ROOT / row["encrypted_path"]).unlink(missing_ok=True)


def _clear_body(doc: Document) -> None:
    body = doc._element.body
    for child in list(body):
        if child.tag != qn("w:sectPr"):
            body.remove(child)


def _set_repeat_table_header(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    header = OxmlElement("w:tblHeader")
    header.set(qn("w:val"), "true")
    tr_pr.append(header)


def _set_cell_margins(cell, top: int = 90, start: int = 90, bottom: int = 90, end: int = 90) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for name, value in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = tc_mar.find(qn(f"w:{name}"))
        if node is None:
            node = OxmlElement(f"w:{name}")
            tc_mar.append(node)
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")


def _style_run(run, size: float = 12, bold: bool = False) -> None:
    run.font.name = "宋体"
    run._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
    run.font.size = Pt(size)
    run.bold = bold


def _add_paragraph(doc: Document, text: str = "", *, bold: bool = False, center: bool = False,
                   size: float = 12, first_indent: bool = True, before: float = 0, after: float = 0,
                   keep_next: bool = False):
    paragraph = doc.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER if center else WD_ALIGN_PARAGRAPH.JUSTIFY
    paragraph.paragraph_format.space_before = Pt(before)
    paragraph.paragraph_format.space_after = Pt(after)
    paragraph.paragraph_format.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
    if first_indent and not center:
        paragraph.paragraph_format.first_line_indent = Cm(0.74)
    paragraph.paragraph_format.keep_with_next = keep_next
    _style_run(paragraph.add_run(text), size, bold)
    return paragraph


def _add_title(doc: Document, company: str, meeting: str, kind: str) -> None:
    _add_paragraph(doc, company, bold=True, center=True, size=18, first_indent=False, after=4)
    _add_paragraph(doc, meeting, bold=True, center=True, size=18, first_indent=False, after=4)
    _add_paragraph(doc, kind, bold=True, center=True, size=22, first_indent=False, after=18)


def _format_int(value: Any) -> str:
    return f"{_number(value):,}"


def _vote_sentence(vote: dict[str, Any]) -> str:
    return (
        f"同意{_format_int(vote.get('agree'))}股，占出席会议有效表决权股份总数的{_decimal(vote.get('agree_ratio')):.4f}%；"
        f"反对{_format_int(vote.get('oppose'))}股，占{_decimal(vote.get('oppose_ratio')):.4f}%；"
        f"弃权{_format_int(vote.get('abstain'))}股，占{_decimal(vote.get('abstain_ratio')):.4f}%。"
    )


def _add_vote_table(doc: Document, proposal: dict[str, Any]) -> None:
    vote = proposal.get("vote") or {}
    table = doc.add_table(rows=2, cols=7)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    widths = [Cm(2.2), Cm(2.5), Cm(1.8), Cm(2.5), Cm(1.8), Cm(2.5), Cm(1.8)]
    headers = ["表决类型", "同意票数", "比例(%)", "反对票数", "比例(%)", "弃权票数", "比例(%)"]
    values = ["普通股", _format_int(vote.get("agree")), f"{_decimal(vote.get('agree_ratio')):.4f}",
              _format_int(vote.get("oppose")), f"{_decimal(vote.get('oppose_ratio')):.4f}",
              _format_int(vote.get("abstain")), f"{_decimal(vote.get('abstain_ratio')):.4f}"]
    _set_repeat_table_header(table.rows[0])
    for row, texts in zip(table.rows, (headers, values)):
        for index, (cell, value) in enumerate(zip(row.cells, texts)):
            cell.width = widths[index]
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            _set_cell_margins(cell)
            cell.text = ""
            paragraph = cell.paragraphs[0]
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            _style_run(paragraph.add_run(value), 9.5, row is table.rows[0])
    doc.add_paragraph().paragraph_format.space_after = Pt(0)


def _signature_grid(doc: Document, title: str, names: list[str], date_text: str) -> None:
    doc.add_page_break()
    _add_paragraph(doc, f"（本页无正文，为{title}之签字页）", first_indent=False, size=10, after=18)
    _add_paragraph(doc, "出席董事：", bold=True, first_indent=False, keep_next=True)
    columns = 3
    rows = max(1, (len(names) + columns - 1) // columns)
    table = doc.add_table(rows=rows, cols=columns)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for index in range(rows * columns):
        cell = table.cell(index // columns, index % columns)
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        cell.text = ""
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(18)
        p.paragraph_format.space_after = Pt(18)
        if index < len(names):
            _style_run(p.add_run(f"____________\n{names[index]}"), 12)
    _add_paragraph(doc, f"日期：{date_text}", first_indent=False, center=True, before=18)


def _signer_page(doc: Document, title: str, host: str, recorder: str, date_text: str) -> None:
    doc.add_page_break()
    _add_paragraph(doc, f"（本页无正文，为{title}之签字页）", first_indent=False, size=10, after=24)
    _add_paragraph(doc, f"会议主持人：\n\n____________\n{host}", first_indent=False, center=True, before=18, after=30)
    _add_paragraph(doc, f"会议记录人：\n\n____________\n{recorder}", first_indent=False, center=True, before=18, after=30)
    _add_paragraph(doc, f"日期：{date_text}", first_indent=False, center=True)


def _seal_page(doc: Document, title: str, company: str, date_text: str) -> None:
    doc.add_page_break()
    _add_paragraph(doc, f"（本页无正文，为{title}之盖章页）", first_indent=False, size=10, after=80)
    _add_paragraph(doc, f"{company}\n\n董事会盖章处\n\n\n\n{date_text}", first_indent=False, center=True, size=12)


def _load_template(filename: str) -> Document:
    path = TEMPLATE_ROOT / filename
    if not path.exists():
        raise FileNotFoundError(f"缺少股东会脱敏模板：{path}")
    doc = Document(path)
    _clear_body(doc)
    return doc


def _attendance_summary(attendance: dict[str, Any], *, include_capital: bool = False) -> str:
    shareholder_count = _number(attendance.get("shareholder_count"))
    represented_shares = _number(attendance.get("represented_shares"))
    total_share_ratio = _decimal(attendance.get("total_share_ratio"))
    voting_share_ratio = _decimal(attendance.get("voting_share_ratio"))
    voting_shares = _number(attendance.get("voting_shares"))
    total_shares = _number(attendance.get("total_shares"))
    non_voting_shares = _number(attendance.get("non_voting_shares"))

    parts = [
        f"出席本次股东会的股东及股东代理人共{shareholder_count}人",
        f"代表有表决权股份{_format_int(represented_shares)}股",
    ]
    if total_share_ratio > 0:
        parts.append(f"占公司总股本的{total_share_ratio:.4f}%")
    if voting_share_ratio > 0:
        if voting_shares > 0:
            parts.append(
                f"占公司有表决权股份总数{_format_int(voting_shares)}股的{voting_share_ratio:.4f}%"
            )
        else:
            parts.append(f"占公司有表决权股份总数的{voting_share_ratio:.4f}%")

    summary = "，".join(parts) + "。"
    if include_capital and total_shares > 0:
        summary += f"公司总股本为{_format_int(total_shares)}股"
        if non_voting_shares > 0:
            summary += f"，其中无表决权股份{_format_int(non_voting_shares)}股"
        summary += "。"
    return summary


def build_resolution(project: dict[str, Any], target: Path) -> None:
    data = project["data"]
    doc = _load_template("01-股东会决议.docx")
    meeting = data["meeting_name"]
    company = data["company_full_name"]
    date_text = _cn_date(data["meeting_date"])
    _add_title(doc, company, meeting, "决  议")
    attendance = data.get("attendance") or {}
    intro = (
        f"{company}{meeting}于{date_text}{data['meeting_time']}在{data['venue']}以{data['mode']}召开。"
        f"本次会议由公司{data['convener']}召集，{data['host']}主持。{_attendance_summary(attendance)}"
    )
    _add_paragraph(doc, intro)
    _add_paragraph(doc, "会议经逐项审议并表决，形成如下决议：", keep_next=True)
    for proposal in data.get("proposals") or []:
        _add_paragraph(doc, f"{proposal['number']}、{proposal['title']}", bold=True, first_indent=False, keep_next=True, before=6)
        if proposal.get("kind") == "cumulative":
            _add_paragraph(doc, f"表决结果：得票{_format_int(proposal.get('elected_votes'))}票，占出席会议有效表决权的{_decimal(proposal.get('elected_ratio')):.4f}%，{proposal.get('result')}。")
        else:
            _add_paragraph(doc, f"审议结果：{proposal.get('result')}。")
            _add_paragraph(doc, "表决情况：" + _vote_sentence(proposal.get("vote") or {}))
        recusal = [*(proposal.get("recusal_names") or []), *(proposal.get("recusal_entities") or [])]
        if recusal:
            _add_paragraph(doc, f"回避表决情况：{'、'.join(recusal)}回避表决。")
        if proposal.get("minority_vote"):
            _add_paragraph(doc, "中小投资者表决情况：" + _vote_sentence(proposal["minority_vote"]))
        if proposal.get("special_resolution"):
            _add_paragraph(doc, "本议案为特别决议事项，已获得出席会议股东所持有效表决权股份总数的三分之二以上通过。")
    if data.get("listen_items"):
        _add_paragraph(doc, "会议还听取了以下事项：", bold=True, first_indent=False, before=8)
        for index, item in enumerate(data["listen_items"], start=1):
            _add_paragraph(doc, f"{index}、{item}", first_indent=False)
    _signature_grid(doc, f"{company}{meeting}决议", data.get("directors") or [], date_text)
    _signer_page(doc, f"{company}{meeting}决议", data["host"], data["board_secretary"], date_text)
    _seal_page(doc, f"{company}{meeting}决议", company, date_text)
    doc.save(target)


def build_minutes(project: dict[str, Any], target: Path) -> None:
    data = project["data"]
    doc = _load_template("02-股东会会议记录.docx")
    meeting = data["meeting_name"]
    company = data["company_full_name"]
    date_text = _cn_date(data["meeting_date"])
    _add_title(doc, company, meeting, "会议记录")
    _add_paragraph(doc, "一、会议召开和出席情况", bold=True, first_indent=False, keep_next=True)
    info = [
        ("会议时间", f"{date_text}{data['meeting_time']}"), ("会议地点", data["venue"]),
        ("召开方式", data["mode"]), ("召集人", data["convener"]), ("主持人", data["host"]),
        ("记录人", data["recorder"]), ("董事会秘书", data["board_secretary"]),
    ]
    table = doc.add_table(rows=len(info), cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for row, (label, value) in zip(table.rows, info):
        for cell in row.cells:
            _set_cell_margins(cell)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        row.cells[0].text = label
        row.cells[1].text = value
        for run in row.cells[0].paragraphs[0].runs:
            _style_run(run, 10.5, True)
        for run in row.cells[1].paragraphs[0].runs:
            _style_run(run, 10.5)
    attendance = data.get("attendance") or {}
    _add_paragraph(doc, _attendance_summary(attendance, include_capital=True))
    _add_paragraph(doc, f"出席董事：{'、'.join(data.get('directors') or [])}。")
    if data.get("executives"):
        _add_paragraph(doc, f"列席高级管理人员：{'、'.join(data['executives'])}。")
    _add_paragraph(doc, "二、议案审议及表决情况", bold=True, first_indent=False, keep_next=True, before=8)
    for proposal in data.get("proposals") or []:
        _add_paragraph(doc, f"{proposal['number']}、{proposal['title']}", bold=True, first_indent=False, keep_next=True, before=6)
        if proposal.get("discussion"):
            _add_paragraph(doc, proposal["discussion"])
        if proposal.get("kind") == "cumulative":
            _add_paragraph(doc, f"得票数：{_format_int(proposal.get('elected_votes'))}；得票比例：{_decimal(proposal.get('elected_ratio')):.4f}%；结果：{proposal.get('result')}。")
        else:
            _add_paragraph(doc, f"审议结果：{proposal.get('result')}。", keep_next=True)
            _add_vote_table(doc, proposal)
        recusal = [*(proposal.get("recusal_names") or []), *(proposal.get("recusal_entities") or [])]
        if recusal:
            _add_paragraph(doc, f"关联回避情况：{'、'.join(recusal)}回避表决。")
        if proposal.get("minority_vote"):
            _add_paragraph(doc, "中小投资者表决情况：" + _vote_sentence(proposal["minority_vote"]))
    if data.get("listen_items"):
        _add_paragraph(doc, "会议听取事项", bold=True, first_indent=False, before=8)
        for item in data["listen_items"]:
            _add_paragraph(doc, f"听取《{item.strip('《》')}》。")
    _add_paragraph(doc, "三、股东质询意见或建议以及相应答复", bold=True, first_indent=False, keep_next=True, before=8)
    _add_paragraph(doc, data.get("shareholder_questions") or "经会议主持人询问，与会股东无异议。")
    _add_paragraph(doc, "四、律师见证情况", bold=True, first_indent=False, keep_next=True, before=8)
    _add_paragraph(doc, f"本次股东会由{data['law_firm']}的{'、'.join(data['lawyers'])}律师见证。")
    if data.get("counter_names") or data.get("supervisor_names"):
        _add_paragraph(doc, f"计票人、监票人：{'、'.join([*(data.get('counter_names') or []), *(data.get('supervisor_names') or [])])}。")
    _add_paragraph(doc, f"律师见证结论意见：{data['legal_opinion']}")
    _signature_grid(doc, f"{company}{meeting}会议记录", data.get("directors") or [], date_text)
    _signer_page(doc, f"{company}{meeting}会议记录", data["host"], data["recorder"], date_text)
    _seal_page(doc, f"{company}{meeting}会议记录", company, date_text)
    doc.save(target)


def _cn_date(value: str) -> str:
    dt = datetime.strptime(value, "%Y-%m-%d")
    return f"{dt.year}年{dt.month}月{dt.day}日"


def generate_package(project: dict[str, Any], *, run_word_validation: bool = True) -> dict[str, Any]:
    validation = validate_project(project)
    if not validation["valid"]:
        raise ValueError("；".join(validation["errors"]))
    output_root = database.current_output_root()
    safe_company = _safe_filename(project["data"].get("company_short_name") or project["data"]["company_full_name"])
    safe_meeting = _safe_filename(project["data"]["meeting_name"])
    base = output_root / "股东会文件" / f"{project['id']}-{safe_company}-{safe_meeting}"
    existing = sorted(base.glob("v*")) if base.exists() else []
    version = f"v{len(existing) + 1:03d}"
    output_dir = base / version
    output_dir.mkdir(parents=True, exist_ok=False)
    resolution = output_dir / f"附件1：{safe_meeting}决议.docx"
    minutes = output_dir / f"附件2：{safe_meeting}会议记录.docx"
    build_resolution(project, resolution)
    build_minutes(project, minutes)
    qa: dict[str, Any] = {}
    if run_word_validation:
        if word_processes_running():
            qa["warning"] = "检测到 Microsoft Word 正在使用，已跳过自动 PDF 排版检查。"
        else:
            for key, path in (("resolution", resolution), ("minutes", minutes)):
                try:
                    qa[key] = run_word_qa(path, output_dir / ".word-qa" / key)
                except Exception as exc:
                    qa[key] = {"warning": str(exc)}
    zip_path = output_dir.parent / f"{safe_company}-{safe_meeting}-决议与记录-{version}.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(resolution, resolution.name)
        archive.write(minutes, minutes.name)
    return {
        "output_dir": str(output_dir), "zip_path": str(zip_path), "version": version,
        "files": {"resolution": str(resolution), "minutes": str(minutes), "zip": str(zip_path)},
        "qa": qa,
    }
