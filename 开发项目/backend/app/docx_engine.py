from __future__ import annotations

import copy
import hashlib
import json
import posixpath
import re
import shutil
import tempfile
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt
from lxml import etree

from . import database
from .config import settings
from .meeting_bundle import materialize_all_meetings, meeting_type_label
from .template_manifest import TEMPLATES, sha256, template_path, templates_for, verify_templates
from .validation import validate_meeting
from .word_qa import run_word_qa, word_processes_running


SAMPLE_COMPANY = "示例股份有限公司"
SAMPLE_SHORT_NAME = "示例公司"
SAMPLE_CHAIR = "示例董事1"
SAMPLE_SECRETARY = "示例记录人"
AUDIT_COMMITTEE = "审计委员会"
SPECIAL_MEETING_CONFIG = {
    "audit_committee": {"body": "董事会审计委员会", "committee": "审计委员会", "rule": "董事会审计委员会工作细则", "sample_host": "示例董事1"},
    "strategy_committee": {"body": "董事会战略委员会", "committee": "战略委员会", "rule": "董事会战略委员会工作细则", "sample_host": "示例董事1"},
    "nomination_committee": {"body": "董事会提名委员会", "committee": "提名委员会", "rule": "董事会提名委员会工作细则", "sample_host": "示例董事1"},
    "remuneration_committee": {"body": "董事会薪酬与考核委员会", "committee": "薪酬与考核委员会", "rule": "董事会薪酬与考核委员会工作细则", "sample_host": "示例董事1"},
    "independent_director_meeting": {"body": "董事会独立董事专门会议", "committee": "独立董事专门会议", "rule": "独立董事工作制度", "sample_host": "示例董事1"},
}

DRAWING_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
OFFICE_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _normalize_term(value: str) -> str:
    value = value.strip()
    if value.startswith("第") and value.endswith("届"):
        return value
    return f"第{value}届"


def _normalize_meeting_number(value: str) -> str:
    value = value.strip()
    if value.startswith("第") and value.endswith("次"):
        return value
    return f"第{value}次"


def _cn_datetime(value: str | datetime, include_time: bool = True) -> str:
    dt = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    date_part = f"{dt.year}年{dt.month}月{dt.day}日"
    if not include_time:
        return date_part
    return f"{date_part}{dt.hour}时{dt.minute:02d}分"


def _safe_filename(value: str, limit: int = 100) -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    return value[:limit] or "未命名"


def _iter_table_paragraphs(table) -> Iterable:
    seen: set[int] = set()
    for row in table.rows:
        for cell in row.cells:
            identity = id(cell._tc)
            if identity in seen:
                continue
            seen.add(identity)
            yield from cell.paragraphs
            for nested in cell.tables:
                yield from _iter_table_paragraphs(nested)


def _all_paragraphs(doc: Document) -> Iterable:
    yield from doc.paragraphs
    for table in doc.tables:
        yield from _iter_table_paragraphs(table)
    for section in doc.sections:
        yield from section.header.paragraphs
        yield from section.footer.paragraphs
        for table in section.header.tables:
            yield from _iter_table_paragraphs(table)
        for table in section.footer.tables:
            yield from _iter_table_paragraphs(table)


def _replace_in_paragraph(paragraph, old: str, new: str) -> bool:
    if not old or old == new or old not in paragraph.text:
        return False
    runs = list(paragraph.runs)
    if not runs:
        paragraph.add_run(paragraph.text.replace(old, new))
        return True
    full = "".join(run.text for run in runs)
    positions: list[int] = []
    cursor = 0
    while (position := full.find(old, cursor)) >= 0:
        positions.append(position)
        cursor = position + len(old)
    for start in reversed(positions):
        end = start + len(old)
        run_cursor = 0
        start_index = 0
        start_offset = 0
        end_index = 0
        end_offset = 0
        for index, run in enumerate(runs):
            next_cursor = run_cursor + len(run.text)
            if run_cursor <= start < next_cursor or (start == next_cursor and index == len(runs) - 1):
                start_index = index
                start_offset = start - run_cursor
            if run_cursor < end <= next_cursor:
                end_index = index
                end_offset = end - run_cursor
                break
            run_cursor = next_cursor
        prefix = runs[start_index].text[:start_offset]
        suffix = runs[end_index].text[end_offset:]
        runs[start_index].text = prefix + new + suffix
        for index in range(start_index + 1, end_index + 1):
            runs[index].text = ""
    return True


def _replace_everywhere(doc: Document, replacements: dict[str, str]) -> None:
    for paragraph in _all_paragraphs(doc):
        for old, new in replacements.items():
            _replace_in_paragraph(paragraph, old, new)


def _set_paragraph(paragraph, text: str) -> None:
    if paragraph.runs:
        paragraph.runs[0].text = text
        for run in paragraph.runs[1:]:
            run.text = ""
    else:
        paragraph.add_run(text)


def _set_element_text(element, text: str) -> None:
    nodes = element.xpath(".//w:t")
    if nodes:
        nodes[0].text = text
        nodes[0].set(qn("xml:space"), "preserve")
        for node in nodes[1:]:
            node.text = ""
        return
    paragraph = element if element.tag == qn("w:p") else element.find(".//" + qn("w:p"))
    if paragraph is None:
        return
    run = OxmlElement("w:r")
    text_node = OxmlElement("w:t")
    text_node.set(qn("xml:space"), "preserve")
    text_node.text = text
    run.append(text_node)
    paragraph.append(run)


def _remove_bold_formatting(element) -> None:
    """Keep the template typography while making generated body text regular."""
    for run_properties in element.xpath(".//w:rPr"):
        for tag in (qn("w:b"), qn("w:bCs")):
            bold = run_properties.find(tag)
            if bold is not None:
                run_properties.remove(bold)


def _set_xml_cell_paragraphs(cell_element, texts: list[str]) -> None:
    """Replace a cloned table cell while retaining its paragraph/run styling."""
    paragraphs = cell_element.xpath("./w:p")
    if not paragraphs:
        paragraph = OxmlElement("w:p")
        cell_element.append(paragraph)
        paragraphs = [paragraph]
    while len(paragraphs) < len(texts):
        clone = copy.deepcopy(paragraphs[-1])
        cell_element.append(clone)
        paragraphs.append(clone)
    for paragraph, text in zip(paragraphs, texts):
        _set_element_text(paragraph, text)
    for paragraph in paragraphs[len(texts):]:
        cell_element.remove(paragraph)


def _set_cell_text(cell, text: str) -> None:
    paragraph = cell.paragraphs[0]
    _set_paragraph(paragraph, text)
    for extra in cell.paragraphs[1:]:
        _set_paragraph(extra, "")


def _set_update_fields(doc: Document) -> None:
    settings_element = doc.settings.element
    existing = settings_element.find(qn("w:updateFields"))
    if existing is None:
        existing = OxmlElement("w:updateFields")
        settings_element.append(existing)
    existing.set(qn("w:val"), "true")


def _body_blocks(body_json: dict[str, Any]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []

    def text_of(node: dict[str, Any]) -> str:
        if node.get("type") == "text":
            return str(node.get("text", ""))
        return "".join(text_of(child) for child in node.get("content") or [])

    def walk(node: dict[str, Any], list_prefix: str = "") -> None:
        kind = node.get("type")
        if kind in {"paragraph", "heading"}:
            text = text_of(node).strip()
            if text:
                blocks.append({"type": "paragraph", "text": list_prefix + text})
        elif kind in {"bulletList", "orderedList"}:
            ordered = kind == "orderedList"
            for index, child in enumerate(node.get("content") or [], start=1):
                prefix = f"{index}. " if ordered else "• "
                walk(child, prefix)
        elif kind == "listItem":
            content = node.get("content") or []
            if content:
                first_text = text_of(content[0]).strip()
                if first_text:
                    blocks.append({"type": "paragraph", "text": list_prefix + first_text})
                for child in content[1:]:
                    walk(child)
        elif kind == "table":
            rows: list[list[str]] = []
            for row in node.get("content") or []:
                rows.append([text_of(cell).strip() for cell in row.get("content") or []])
            if rows:
                blocks.append({"type": "table", "rows": rows})
        else:
            for child in node.get("content") or []:
                walk(child, list_prefix)

    walk(body_json or {})
    return blocks or [{"type": "paragraph", "text": "（议案正文待补充）"}]


def _body_plain_text(body_json: dict[str, Any]) -> list[str]:
    result = []
    for block in _body_blocks(body_json):
        if block["type"] == "table":
            result.extend("；".join(row) for row in block["rows"])
        else:
            result.append(block["text"])
    return result


def _review_sentence(proposal: dict[str, Any], *, with_children: bool = False) -> str:
    subject = "本议案及各子议案" if with_children else "本议案"
    pieces = []
    for review in proposal.get("reviews") or []:
        if review.get("custom_text"):
            pieces.append(review["custom_text"])
            continue
        body = review.get("body_name", "")
        term = review.get("meeting_term", "")
        number = review.get("meeting_number", "")
        result = review.get("result", "审议通过")
        prefix = f"{subject}已经公司{body}{term}{number}会议{result}" if body else ""
        if prefix:
            pieces.append(prefix)
    shareholder = (
        "尚需提交公司股东会审议。"
        if proposal.get("submit_to_shareholders")
        else "无需提交公司股东会审议。"
    )
    if pieces:
        return "，".join(piece.rstrip("。") for piece in pieces) + "，" + shareholder
    return f"{subject}{shareholder}"


def _submission_sentence(
    meeting: dict[str, Any],
    proposal: dict[str, Any],
    *,
    with_children: bool = False,
) -> str:
    if not _is_special_meeting(meeting):
        return _review_sentence(proposal, with_children=with_children)
    subject = "本议案及各子议案" if with_children else "本议案"
    action = "尚需提交公司董事会审议。" if proposal.get("submit_to_board") else "无需提交公司董事会审议。"
    return subject + action


def _proposal_items(proposals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flatten mother/child proposals for notices and agendas."""
    items: list[dict[str, Any]] = []
    for index, proposal in enumerate(proposals, start=1):
        order = int(proposal.get("order") or index)
        children = proposal.get("children") or []
        items.append(
            {
                "display_order": f"{order}.00" if children else str(order),
                "title": proposal.get("title", ""),
                "is_mother": bool(children),
            }
        )
        for child_index, child in enumerate(children, start=1):
            items.append(
                {
                    "display_order": f"{order}.{child_index:02d}",
                    "title": child.get("title", ""),
                    "is_mother": False,
                }
            )
    return items


def _voting_items(proposals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return only the rows that receive a vote.

    A mother proposal remains visible in the agenda, but once it has child
    proposals only the children are voted, matching the proposal 17 sample.
    """
    return [
        item
        for item in _proposal_items(proposals)
        if not item.get("is_mother")
    ]


def _global_replacements(meeting: dict[str, Any]) -> dict[str, str]:
    company = meeting["company_snapshot"]
    term = _normalize_term(meeting["board_term"])
    number = _normalize_meeting_number(meeting["meeting_number"])
    held_full = _cn_datetime(meeting["held_at"], True)
    held_date = _cn_datetime(meeting["held_at"], False)
    notice_date = _cn_datetime(meeting["notice_at"], False)
    replacements = {
        SAMPLE_COMPANY: company["full_name"],
        SAMPLE_SHORT_NAME: company.get("short_name") or company["full_name"],
        "第一届": term,
        "第一次": number,
        "2026年1月8日10时00分": held_full,
        "2026年1月8日上午10：00": f"{held_date}上午{datetime.fromisoformat(meeting['held_at']).strftime('%H：%M')}",
        "2026年1月8日": held_date,
        "2026年1月5日": notice_date,
        "示例会议室": meeting.get("venue") or "不适用",
        "现场结合通讯方式": meeting.get("mode", "现场结合通讯方式"),
        "书面传签方式召开": meeting.get("mode", "书面传签方式"),
        "书面传签方式": meeting.get("mode", "书面传签方式"),
        "000-00000000": meeting.get("contact_phone", ""),
        SAMPLE_CHAIR: meeting.get("host_name") or meeting.get("convener_name") or "",
        SAMPLE_SECRETARY: meeting.get("recorder_name") or meeting.get("contact_name") or "",
    }
    config = SPECIAL_MEETING_CONFIG.get(meeting.get("meeting_type", "board"))
    if config:
        replacements[config["sample_host"]] = meeting.get("host_name") or meeting.get("convener_name") or ""
        replacements[config["body"]] = _meeting_body(meeting)
        replacements[config["committee"]] = _committee_name(meeting)
    return replacements


def _meeting_body(meeting: dict[str, Any]) -> str:
    custom = str(meeting.get("meeting_label") or "").strip()
    if custom:
        return custom
    config = SPECIAL_MEETING_CONFIG.get(meeting.get("meeting_type", "board"))
    return config["body"] if config else "董事会"


def _is_special_meeting(meeting: dict[str, Any]) -> bool:
    return meeting.get("meeting_type", "board") in SPECIAL_MEETING_CONFIG


def _committee_name(meeting: dict[str, Any]) -> str:
    custom = str(meeting.get("committee_label") or "").strip()
    if custom:
        return custom
    config = SPECIAL_MEETING_CONFIG.get(meeting.get("meeting_type", "board"))
    return config["committee"] if config else ""


def _participant_label(meeting: dict[str, Any]) -> str:
    if meeting.get("meeting_type", "board") == "independent_director_meeting":
        return "独立董事"
    return "委员" if _is_special_meeting(meeting) else "董事"


def _active_directors(meeting: dict[str, Any]) -> list[dict[str, Any]]:
    directors = []
    for person in meeting.get("people_snapshot") or []:
        roles = person.get("roles") or []
        has_director_role = any(
            "董事" in role and "董事会秘书" not in role for role in roles
        )
        secretary_only = person.get("is_board_secretary") and not has_director_role
        if (
            person.get("active", True)
            and "director" in person.get("categories", [])
            and not secretary_only
        ):
            directors.append(person)
    return sorted(
        directors,
        key=lambda person: (int(person.get("sort_order") or 0), int(person.get("id") or 0)),
    )


def _active_voters(meeting: dict[str, Any]) -> list[dict[str, Any]]:
    if not _is_special_meeting(meeting):
        return _active_directors(meeting)
    committee = _committee_name(meeting)
    default_committee = SPECIAL_MEETING_CONFIG.get(meeting.get("meeting_type", "board"), {}).get("committee", "")
    accepted_committees = {name for name in (committee, default_committee) if name}
    members = [
        person
        for person in meeting.get("people_snapshot") or []
        if person.get("active", True)
        and accepted_committees.intersection(person.get("committee_memberships") or [])
    ]
    return sorted(
        members,
        key=lambda person: (int(person.get("sort_order") or 0), int(person.get("id") or 0)),
    )


def _secretary(meeting: dict[str, Any]) -> dict[str, Any] | None:
    for person in meeting.get("people_snapshot") or []:
        if person.get("is_board_secretary") or "secretary" in person.get("categories", []):
            return person
    return None


def _format_people_with_salutation(people: list[dict[str, Any]]) -> str:
    return "、".join(f"{p['name']}{p.get('salutation', '')}" for p in people)


def _adjust_proposal_table(table, proposals: list[dict[str, Any]], title_column: int) -> None:
    template_row = copy.deepcopy(table.rows[1]._tr)
    for row in list(table.rows[1:]):
        table._tbl.remove(row._tr)
    for index, proposal in enumerate(proposals, start=1):
        row_element = copy.deepcopy(template_row)
        table._tbl.append(row_element)
        row = table.rows[-1]
        _set_cell_text(row.cells[0], str(proposal.get("display_order") or index))
        _set_cell_text(row.cells[title_column], f"《{proposal['title']}》")


def _adjust_attendance_table(table, directors: list[dict[str, Any]], secretary: dict[str, Any] | None) -> None:
    template_row = copy.deepcopy(table.rows[4]._tr)
    for row in list(table.rows[4:13]):
        table._tbl.remove(row._tr)
    insertion_point = table.rows[4]._tr  # former row 13, after removals
    for person in directors:
        row_element = copy.deepcopy(template_row)
        _set_element_text(row_element, person["name"])
        insertion_point.addprevious(row_element)
    # Last row is the first attendee row in the reference.
    final_row = table.rows[-1]
    if secretary:
        _set_cell_text(final_row.cells[0], secretary["name"])
        _set_cell_text(final_row.cells[1], "董事会秘书")


def _adjust_audit_attendance_table(table, members: list[dict[str, Any]], secretary: dict[str, Any] | None) -> None:
    member_template = copy.deepcopy(table.rows[4]._tr)
    attendee_template = copy.deepcopy(table.rows[9]._tr)
    for row in list(table.rows[4:7]):
        table._tbl.remove(row._tr)
    attendee_header_index = next(
        index for index, row in enumerate(table.rows)
        if "列席人员签名" in re.sub(r"\s+", "", row.cells[0].text)
    )
    insertion_point = table.rows[attendee_header_index]._tr
    for person in members:
        row_element = copy.deepcopy(member_template)
        cells = row_element.xpath("./w:tc")
        if cells:
            _set_element_text(cells[0], person["name"])
        insertion_point.addprevious(row_element)
    attendee_header_index = next(
        index for index, row in enumerate(table.rows)
        if "列席人员签名" in re.sub(r"\s+", "", row.cells[0].text)
    )
    for row in list(table.rows[attendee_header_index + 2 :]):
        table._tbl.remove(row._tr)
    if secretary:
        row_element = copy.deepcopy(attendee_template)
        cells = row_element.xpath("./w:tc")
        if cells:
            _set_element_text(cells[0], secretary["name"])
        if len(cells) > 1:
            _set_element_text(cells[1], "董事会秘书")
        table._tbl.append(row_element)


def _replace_paragraph_range(doc: Document, start: int, end: int, blocks: list[tuple[Any, str]]) -> None:
    paragraphs = doc.paragraphs
    anchor = paragraphs[end + 1]._p
    for paragraph in paragraphs[start : end + 1]:
        paragraph._p.getparent().remove(paragraph._p)
    for template, text in blocks:
        element = copy.deepcopy(template)
        _set_element_text(element, text)
        anchor.addprevious(element)


def _set_signature_lines(doc: Document, names: list[str]) -> None:
    paragraphs = doc.paragraphs
    header_index = next(
        (
            index
            for index, paragraph in enumerate(paragraphs)
            if any(
                marker in paragraph.text
                for marker in (
                    "出席会议的董事（签名）",
                    "出席会议委员（签名）",
                    "出席会议的委员（签名）",
                    "出席会议的独立董事（签名）",
                    "出席会议独立董事（签名）",
                )
            )
        ),
        -1,
    )
    end_index = next(
        (
            index
            for index, paragraph in enumerate(paragraphs[header_index + 1 :], start=header_index + 1)
            if "签署时间" in paragraph.text
        ),
        len(paragraphs),
    )
    if header_index < 0 or end_index <= header_index:
        return

    header = paragraphs[header_index]
    signing_time = paragraphs[end_index]
    parent = header._p.getparent()
    current = header._p.getnext()
    while current is not None and current is not signing_time._p:
        following = current.getnext()
        parent.remove(current)
        current = following

    rows = max(1, (len(names) + 2) // 3)
    table = doc.add_table(rows=rows, cols=3)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    column_width = Inches(2.1)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        border = OxmlElement(f"w:{edge}")
        border.set(qn("w:val"), "nil")
        borders.append(border)
    table._tbl.tblPr.append(borders)

    for row_index, row in enumerate(table.rows):
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for column_index, cell in enumerate(row.cells):
            cell.width = column_width
            name_index = row_index * 3 + column_index
            cell.text = ""
            line = cell.paragraphs[0]
            line.alignment = WD_ALIGN_PARAGRAPH.CENTER
            line.paragraph_format.left_indent = Inches(0.18)
            line.paragraph_format.right_indent = Inches(0.18)
            line.paragraph_format.space_before = Pt(14 if row_index else 8)
            line.paragraph_format.space_after = Pt(2)
            if name_index >= len(names):
                continue
            line.add_run("\u00a0")
            p_borders = OxmlElement("w:pBdr")
            bottom = OxmlElement("w:bottom")
            bottom.set(qn("w:val"), "single")
            bottom.set(qn("w:sz"), "6")
            bottom.set(qn("w:space"), "1")
            bottom.set(qn("w:color"), "000000")
            p_borders.append(bottom)
            line._p.get_or_add_pPr().append(p_borders)

            name_paragraph = cell.add_paragraph()
            name_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            name_paragraph.paragraph_format.space_before = Pt(0)
            name_paragraph.paragraph_format.space_after = Pt(6)
            run = name_paragraph.add_run(names[name_index])
            run.font.name = "宋体"
            run.font.size = Pt(10.5)
            run._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "宋体")

    # add_table appends at the document end; move it into the signature page.
    header._p.addnext(table._tbl)


def _remove_sample_full_page_images(doc: Document) -> None:
    """Remove sample-company scanned signature/seal pages from 06/07."""
    for drawing in list(doc.element.body.xpath(".//w:drawing")):
        extents = drawing.xpath(".//wp:extent")
        if not extents:
            continue
        width = int(extents[0].get("cx", "0"))
        height = int(extents[0].get("cy", "0"))
        if width <= 6_000_000 or height <= 8_000_000:
            continue
        run = drawing.getparent()
        run.remove(drawing)
        if run.tag == qn("w:r") and not run.xpath(".//w:t | .//w:drawing | .//w:tab | .//w:br"):
            run.getparent().remove(run)


def _relationship_target(rels_path: str, target: str) -> str | None:
    if target.startswith("/") or "://" in target:
        return None
    marker = "/_rels/"
    if marker in rels_path:
        prefix, rel_filename = rels_path.rsplit(marker, 1)
        source_part = posixpath.join(prefix, rel_filename.removesuffix(".rels"))
    elif rels_path == "_rels/.rels":
        source_part = ""
    else:
        return None
    return posixpath.normpath(posixpath.join(posixpath.dirname(source_part), target))


def _prune_unreferenced_document_images(path: Path) -> None:
    """Remove orphan image relationships and media after deleting sample scans."""
    document_name = "word/document.xml"
    rels_name = "word/_rels/document.xml.rels"
    with zipfile.ZipFile(path, "r") as source:
        infos = source.infolist()
        entries = {item.filename: source.read(item.filename) for item in infos}

    document_root = etree.fromstring(entries[document_name])
    used_relationships = set(
        document_root.xpath(
            ".//a:blip/@r:embed",
            namespaces={"a": DRAWING_NS, "r": OFFICE_REL_NS},
        )
    )
    rels_root = etree.fromstring(entries[rels_name])
    candidate_media: set[str] = set()
    for relationship in list(rels_root):
        rel_id = relationship.get("Id", "")
        rel_type = relationship.get("Type", "")
        if rel_type.endswith("/image") and rel_id not in used_relationships:
            target = _relationship_target(rels_name, relationship.get("Target", ""))
            if target:
                candidate_media.add(target)
            rels_root.remove(relationship)
    if not candidate_media:
        return

    entries[rels_name] = etree.tostring(
        rels_root,
        xml_declaration=True,
        encoding="UTF-8",
        standalone=True,
    )
    still_referenced: set[str] = set()
    for rel_path, payload in entries.items():
        if not rel_path.endswith(".rels"):
            continue
        root = etree.fromstring(payload)
        for relationship in root:
            if relationship.get("TargetMode") == "External":
                continue
            target = _relationship_target(rel_path, relationship.get("Target", ""))
            if target:
                still_referenced.add(target)
    removable_media = candidate_media - still_referenced

    temp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with zipfile.ZipFile(temp_path, "w") as destination:
            for info in infos:
                if info.filename in removable_media:
                    continue
                destination.writestr(info, entries[info.filename])
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


def _apply_common(doc: Document, meeting: dict[str, Any]) -> None:
    _replace_everywhere(doc, _global_replacements(meeting))
    _set_update_fields(doc)
    company_name = meeting["company_snapshot"]["full_name"]
    term = _normalize_term(meeting["board_term"])
    number = _normalize_meeting_number(meeting["meeting_number"])
    properties = doc.core_properties
    body = _meeting_body(meeting)
    properties.title = f"{company_name}{term}{body}{number}会议文件"
    properties.subject = f"{body}会议文件"
    properties.author = company_name
    properties.last_modified_by = "公司治理文件助手"
    properties.keywords = ""
    properties.comments = ""
    properties.category = "公司治理"


def _build_notice(source: Path, target: Path, meeting: dict[str, Any]) -> None:
    shutil.copy2(source, target)
    doc = Document(target)
    _apply_common(doc, meeting)
    proposals = _proposal_items(meeting["proposals"])
    _adjust_proposal_table(doc.tables[0], proposals, 1)
    _adjust_proposal_table(doc.tables[1], proposals, 1)
    for row in doc.tables[0].rows[1:]:
        if not row.cells[1].text.startswith("审议"):
            _set_cell_text(row.cells[1], "审议" + row.cells[1].text)
    for paragraph in doc.paragraphs:
        compact = re.sub(r"\s+", "", paragraph.text)
        if "附件二" in compact and "授权委托书" in compact:
            paragraph.paragraph_format.page_break_before = True
            break
    doc.save(target)


def _build_agenda(source: Path, target: Path, meeting: dict[str, Any]) -> None:
    shutil.copy2(source, target)
    doc = Document(target)
    _apply_common(doc, meeting)
    paragraphs = doc.paragraphs
    heading_index = next(
        index for index, paragraph in enumerate(paragraphs)
        if "宣读会议审议事项" in re.sub(r"\s+", "", paragraph.text)
    )
    vote_index = next(
        index for index, paragraph in enumerate(paragraphs[heading_index + 1:], heading_index + 1)
        if "议案表决" in re.sub(r"\s+", "", paragraph.text)
    )
    content_start = heading_index + 1
    template = paragraphs[content_start]._p
    proposal_items = _proposal_items(meeting["proposals"])
    plain_template = copy.deepcopy(template)
    paragraph_properties = plain_template.find(qn("w:pPr"))
    if paragraph_properties is not None:
        numbering = paragraph_properties.find(qn("w:numPr"))
        if numbering is not None:
            paragraph_properties.remove(numbering)
    blocks = [
        (
            plain_template,
            (
                f"{item['display_order']}.审议《{item['title']}》"
                f"{'。' if index == len(proposal_items) - 1 else '；'}"
            ),
        )
        for index, item in enumerate(proposal_items)
    ]
    _replace_paragraph_range(doc, content_start, vote_index - 1, blocks)
    doc.save(target)


def _insert_body_before(doc: Document, anchor, blocks: list[dict[str, Any]], template_paragraph) -> None:
    for block in blocks:
        if block["type"] == "paragraph":
            element = copy.deepcopy(template_paragraph._p)
            _set_element_text(element, block["text"])
            _remove_bold_formatting(element)
            anchor.addprevious(element)
        elif block["type"] == "table":
            rows = block["rows"]
            width = max(len(row) for row in rows)
            table = doc.add_table(rows=len(rows), cols=width)
            table.style = "Table Grid"
            for row_index, row in enumerate(rows):
                for col_index in range(width):
                    value = row[col_index] if col_index < len(row) else ""
                    _set_cell_text(table.cell(row_index, col_index), value)
                    for paragraph in table.cell(row_index, col_index).paragraphs:
                        for run in paragraph.runs:
                            run.bold = False
                            run.font.size = Pt(12)
                            run.font.name = "宋体"
                            run._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "宋体")
            anchor.addprevious(table._tbl)


def _build_proposal(source: Path, target: Path, meeting: dict[str, Any], proposal: dict[str, Any]) -> None:
    shutil.copy2(source, target)
    doc = Document(target)
    _apply_common(doc, meeting)
    proposal_order = (
        f"{proposal['order']}.00"
        if proposal.get("children")
        else str(proposal["order"])
    )
    _set_paragraph(doc.paragraphs[0], f"议案{proposal_order}：")
    _set_paragraph(doc.paragraphs[1], proposal["title"])
    placeholder = next(
        (
            paragraph
            for paragraph in doc.paragraphs
            if "模板占位内容" in paragraph.text and "议案正文" in paragraph.text
        ),
        doc.paragraphs[2],
    )
    review_index, review = next(
        (index, paragraph)
        for index, paragraph in enumerate(doc.paragraphs)
        if "予以审议并表决" in paragraph.text
    )
    if _is_special_meeting(meeting):
        for paragraph in list(doc.paragraphs[3:review_index]):
            paragraph._p.getparent().remove(paragraph._p)
        for table in list(doc.tables):
            table._tbl.getparent().remove(table._tbl)
        for paragraph in list(doc.paragraphs):
            if re.sub(r"\s+", "", paragraph.text).startswith("附件："):
                paragraph._p.getparent().remove(paragraph._p)
    elif placeholder._p.getparent() is not None:
        placeholder._p.getparent().remove(placeholder._p)
    body_blocks = _body_blocks(proposal.get("body_json") or {})
    children = proposal.get("children") or []
    if children:
        parent_order = int(proposal.get("order") or 1)
        for child_index, child in enumerate(children, start=1):
            punctuation = "。" if child_index == len(children) else "；"
            body_blocks.append(
                {
                    "type": "paragraph",
                    "text": (
                        f"{parent_order}.{child_index:02d}："
                        f"{child.get('title', '')}{punctuation}"
                    ),
                }
            )
    _insert_body_before(doc, review._p, body_blocks, placeholder)
    if children:
        _set_paragraph(
            review,
            f"请各位{_participant_label(meeting)}逐项审议并分别表决，{_submission_sentence(meeting, proposal, with_children=True)}",
        )
    else:
        _set_paragraph(review, f"请各位{_participant_label(meeting)}予以审议并表决，{_submission_sentence(meeting, proposal)}")
    doc.save(target)


def _build_attendance(source: Path, target: Path, meeting: dict[str, Any]) -> None:
    shutil.copy2(source, target)
    doc = Document(target)
    _apply_common(doc, meeting)
    if _is_special_meeting(meeting):
        _adjust_audit_attendance_table(doc.tables[0], _active_voters(meeting), _secretary(meeting))
    else:
        _adjust_attendance_table(doc.tables[0], _active_directors(meeting), _secretary(meeting))
    doc.save(target)


def _build_ballot(source: Path, target: Path, meeting: dict[str, Any]) -> None:
    shutil.copy2(source, target)
    doc = Document(target)
    _apply_common(doc, meeting)
    reason_template = copy.deepcopy(doc.tables[0].rows[-1]._tr)
    proposal_items = _proposal_items(meeting["proposals"])
    _adjust_proposal_table(doc.tables[0], proposal_items, 1)
    for row_index, proposal_item in enumerate(proposal_items, start=1):
        if not proposal_item.get("is_mother"):
            continue
        row = doc.tables[0].rows[row_index]
        merged = row.cells[2].merge(row.cells[-1])
        _set_cell_text(merged, "母议案不单独表决")
    doc.tables[0]._tbl.append(reason_template)
    doc.save(target)


def _vote_sentence(proposal: dict[str, Any], *, minutes: bool = False) -> str:
    vote = proposal.get("vote") or {}
    agree = vote.get("agree", 0)
    oppose = vote.get("oppose", 0)
    abstain = vote.get("abstain", 0)
    recuse = vote.get("recuse", 0)
    if minutes:
        return (
            f"审议结果：会议以{agree}票同意、{oppose}票反对、{abstain}票弃权、"
            f"{recuse}票回避，{proposal.get('decision_result', '通过')}此议案。"
        )
    return f"表决结果：同意 {agree} 票、反对 {oppose} 票，弃权 {abstain} 票，回避 {recuse} 票。"


def _recusal_sentence(proposal: dict[str, Any]) -> str:
    names = proposal.get("recused_person_names") or []
    if not names:
        return "回避表决情况：无"
    return "回避表决情况：" + "、".join(f"{name}先生" for name in names) + "对本议案回避表决。"


def _resolution_intro(meeting: dict[str, Any]) -> str:
    company = meeting["company_snapshot"]
    term = _normalize_term(meeting["board_term"])
    number = _normalize_meeting_number(meeting["meeting_number"])
    directors = _active_voters(meeting)
    actual = sum(1 for item in meeting.get("attendance") or [] if item.get("status") != "absent")
    held = _cn_datetime(meeting["held_at"], False)
    notice = _cn_datetime(meeting["notice_at"], False)
    host = meeting.get("host_name") or meeting.get("convener_name")
    if _is_special_meeting(meeting):
        config = SPECIAL_MEETING_CONFIG[meeting["meeting_type"]]
        body = _meeting_body(meeting)
        committee = _committee_name(meeting)
        participant = _participant_label(meeting)
        convener_title = "召集人" if meeting["meeting_type"] == "independent_director_meeting" else f"{committee}召集人"
        return (
            f"根据《中华人民共和国公司法》及《{company.get('charter_name') or company['full_name'] + '章程'}》之规定，"
            f"{company['full_name']}（以下简称“公司”）{term}{body}{number}会议于{held}以{meeting['mode']}召开。"
            f"本次会议通知及相关文件已于{notice}以{meeting.get('notice_delivery_method', '电子邮件')}方式送达"
            f"全体{participant}。本次会议由公司{convener_title}{host}主持，"
            f"应到{participant}{len(directors)}名，实到{participant}{actual}名。会议的召集、召开符合有关法律法规、"
            f"《公司章程》及公司《{config['rule']}》的规定。经与会{participant}审议并表决，形成决议如下："
        )
    return (
        f"根据《中华人民共和国公司法》《中华人民共和国证券法》及《{company.get('charter_name') or company['full_name'] + '章程'}》之规定，"
        f"{company['full_name']}（以下简称“公司”）{term}董事会{number}会议于{held}以{meeting['mode']}召开。"
        f"本次会议通知及相关材料已于{notice}以{meeting.get('notice_delivery_method', '电子邮件')}方式送达{term}董事会全体董事。"
        f"本次会议由公司董事长{host}先生主持，会议应出席董事{len(directors)}人，实际到会董事{actual}人，"
        "经与会董事审议并表决，形成决议如下："
    )


def _build_resolution(source: Path, target: Path, meeting: dict[str, Any]) -> None:
    shutil.copy2(source, target)
    doc = Document(target)
    _apply_common(doc, meeting)
    paragraphs = doc.paragraphs
    intro_index = next(
        index for index, paragraph in enumerate(paragraphs)
        if "会议于" in re.sub(r"\s+", "", paragraph.text)
        and ("应到" in paragraph.text or "通知" in paragraph.text)
    )
    content_start = intro_index + 1
    marker_index = next(
        index for index, paragraph in enumerate(paragraphs[content_start:], content_start)
        if "以下无正文" in re.sub(r"\s+", "", paragraph.text)
    )
    content_end = marker_index - 1
    _set_paragraph(paragraphs[intro_index], _resolution_intro(meeting).replace("以以", "以"))
    content_paragraphs = paragraphs[content_start:content_end + 1]
    title_template = next(
        (paragraph._p for paragraph in content_paragraphs if "审议通过" in paragraph.text),
        content_paragraphs[0]._p,
    )
    body_template = next(
        (paragraph._p for paragraph in content_paragraphs if "决议内容" in paragraph.text),
        content_paragraphs[min(1, len(content_paragraphs) - 1)]._p,
    )
    vote_template = next(
        (paragraph._p for paragraph in content_paragraphs if "表决结果" in paragraph.text),
        body_template,
    )
    recusal_template = next(
        (paragraph._p for paragraph in content_paragraphs if "回避表决" in paragraph.text or "表决回避" in paragraph.text),
        body_template,
    )
    submission_template = next(
        (paragraph._p for paragraph in reversed(content_paragraphs) if "提交" in paragraph.text),
        body_template,
    )
    for template in (body_template, vote_template, recusal_template, submission_template):
        _remove_bold_formatting(template)
    templates = [title_template, body_template, vote_template, recusal_template, submission_template]
    blocks: list[tuple[Any, str]] = []
    for proposal in meeting["proposals"]:
        blocks.append((templates[0], f"审议通过《{proposal['title']}》"))
        body = _body_plain_text(proposal.get("body_json") or {})
        for index, text in enumerate(body):
            prefix = "决议内容：" if index == 0 else ""
            blocks.append((templates[1], prefix + text))
        children = proposal.get("children") or []
        if children:
            blocks.append((templates[1], "本议案需逐项审议下列子议案并分别表决："))
            parent_order = int(proposal.get("order") or 1)
            for child_index, child in enumerate(children, start=1):
                blocks.append(
                    (
                        templates[0],
                        f"{parent_order}.{child_index:02d}、"
                        f"审议通过《{child.get('title', '')}》",
                    )
                )
                blocks.append((templates[2], _vote_sentence(child)))
                blocks.append((templates[3], _recusal_sentence(child)))
            blocks.append(
                (templates[4], _submission_sentence(meeting, proposal, with_children=True))
            )
        else:
            blocks.append((templates[2], _vote_sentence(proposal)))
            blocks.append((templates[3], _recusal_sentence(proposal)))
            blocks.append((templates[4], _submission_sentence(meeting, proposal)))
    _replace_paragraph_range(doc, content_start, content_end, blocks)
    _set_signature_lines(doc, [person["name"] for person in _active_voters(meeting)])
    _remove_sample_full_page_images(doc)
    doc.save(target)
    _prune_unreferenced_document_images(target)


def _minutes_intro(meeting: dict[str, Any]) -> str:
    company = meeting["company_snapshot"]
    term = _normalize_term(meeting["board_term"])
    number = _normalize_meeting_number(meeting["meeting_number"])
    directors = _active_voters(meeting)
    actual = sum(1 for item in meeting.get("attendance") or [] if item.get("status") != "absent")
    host = meeting.get("host_name") or meeting.get("convener_name")
    if _is_special_meeting(meeting):
        config = SPECIAL_MEETING_CONFIG[meeting["meeting_type"]]
        body = _meeting_body(meeting)
        committee = _committee_name(meeting)
        participant = _participant_label(meeting)
        convener_title = "召集人" if meeting["meeting_type"] == "independent_director_meeting" else f"{committee}召集人"
        return (
            f"{company['full_name']}（以下简称“公司”）{term}{body}{number}会议应到{participant}{len(directors)}名，"
            f"实到{participant}{actual}名，符合《中华人民共和国公司法》和"
            f"《{company.get('charter_name') or company['full_name'] + '章程'}》、公司《{config['rule']}》的规定。"
            f"会议由{convener_title}{host}主持，与会{participant}依次讨论下列议案并进行表决。"
        )
    return (
        f"{company['full_name']}（以下简称“公司”）{term}董事会{number}会议应到董事{len(directors)}名，"
        f"实到董事{actual}名，根据《中华人民共和国公司法》《中华人民共和国证券法》和"
        f"《{company.get('charter_name') or company['full_name'] + '章程'}》之规定，"
        f"本次会议由董事长{host}先生主持，与会人员依次讨论下列议案，并进行表决。"
    )


def _build_minutes(source: Path, target: Path, meeting: dict[str, Any]) -> None:
    shutil.copy2(source, target)
    doc = Document(target)
    _apply_common(doc, meeting)
    paragraphs = doc.paragraphs
    directors = _active_voters(meeting)
    secretary = _secretary(meeting)
    attendees = _format_people_with_salutation(directors)
    if secretary and not _is_special_meeting(meeting):
        attendees += f"、{secretary['name']}{secretary.get('salutation', '')}（列席）"
    if _is_special_meeting(meeting):
        def heading_index(marker: str) -> int:
            return next(
                index for index, paragraph in enumerate(paragraphs)
                if marker in re.sub(r"\s+", "", paragraph.text)
            )

        time_index = heading_index("会议时间")
        venue_index = heading_index("会议地点")
        attendees_index = heading_index("出席人员")
        host_index = heading_index("会议召集人")
        recorder_index = heading_index("会议记录人")
        mode_index = heading_index("会议召开方式")
        review_heading_index = heading_index("会议审议内容")
        intro_index = review_heading_index + 1
        content_start = intro_index + 1
        marker_index = next(
            index for index, paragraph in enumerate(paragraphs[content_start:], content_start)
            if "以下无正文" in re.sub(r"\s+", "", paragraph.text)
        )
        content_end = marker_index - 1
        _set_paragraph(paragraphs[time_index], f"一、会议时间：{_cn_datetime(meeting['held_at'], True)}")
        _set_paragraph(paragraphs[venue_index], f"二、会议地点：{meeting.get('venue') or '不适用'}")
        _set_paragraph(paragraphs[attendees_index], f"三、出席人员：{attendees}")
        _set_paragraph(paragraphs[host_index], f"四、会议召集人、主持人：{meeting.get('host_name') or meeting.get('convener_name')}")
        _set_paragraph(paragraphs[recorder_index], f"五、会议记录人：{meeting.get('recorder_name') or meeting.get('contact_name')}")
        _set_paragraph(paragraphs[mode_index], f"六、会议召开方式：{meeting.get('mode', '')}")
        _set_paragraph(paragraphs[intro_index], _minutes_intro(meeting))
        content_paragraphs = paragraphs[content_start:content_end + 1]
        title_template = next(
            (paragraph._p for paragraph in content_paragraphs if "审议《" in paragraph.text),
            content_paragraphs[0]._p,
        )
        body_template = next(
            (paragraph._p for paragraph in content_paragraphs if paragraph.text.strip() and "审议《" not in paragraph.text),
            content_paragraphs[0]._p,
        )
        result_template = next(
            (paragraph._p for paragraph in content_paragraphs if "表决结果" in paragraph.text),
            body_template,
        )
        templates = [title_template, body_template, body_template, result_template, body_template]
    else:
        _set_paragraph(paragraphs[4], f"三、出席人员：{attendees}")
        _set_paragraph(paragraphs[9], _minutes_intro(meeting))
        content_start = 11
        marker_index = next(
            index for index, paragraph in enumerate(paragraphs[content_start:], content_start)
            if "以下无正文" in re.sub(r"\s+", "", paragraph.text)
        )
        content_end = marker_index - 1
        templates = [paragraphs[i]._p for i in range(11, 16)]
    blocks: list[tuple[Any, str]] = []
    for proposal in meeting["proposals"]:
        blocks.append((templates[0], f"审议《{proposal['title']}》"))
        children = proposal.get("children") or []
        recused = [] if children else (proposal.get("recused_person_names") or [])
        discussion = f"由主持人宣读该议案，请各位{_participant_label(meeting)}审议。"
        if recused:
            discussion += "关联董事回避讨论及表决。"
        blocks.append((templates[1], discussion))
        for text in _body_plain_text(proposal.get("body_json") or {}):
            blocks.append((templates[2], text))
        if children:
            blocks.append((templates[2], "本议案需逐项审议下列子议案并分别表决："))
            for child in children:
                blocks.append((templates[0], f"审议《{child.get('title', '')}》"))
                child_recused = child.get("recused_person_names") or []
                result = _vote_sentence(child, minutes=True)
                if child_recused:
                    result = (
                        result.rstrip("。")
                        + f"；关联董事{'、'.join(child_recused)}回避表决。"
                    )
                blocks.append((templates[3], result))
            blocks.append(
                (templates[4], _review_sentence(proposal, with_children=True))
            )
        else:
            result = _vote_sentence(proposal, minutes=True)
            if recused:
                result = result.rstrip("。") + f"；关联董事{'、'.join(recused)}回避表决。"
            blocks.append((templates[3], result))
            blocks.append((templates[4], _review_sentence(proposal)))
    if _is_special_meeting(meeting):
        special_blocks: list[tuple[Any, str]] = []
        title_template = templates[0]
        body_template = templates[2]
        result_template = templates[3]
        result_properties = result_template.find(qn("w:pPr"))
        if result_properties is None:
            result_properties = OxmlElement("w:pPr")
            result_template.insert(0, result_properties)
        if result_properties.find(qn("w:keepLines")) is None:
            result_properties.append(OxmlElement("w:keepLines"))
        participant = _participant_label(meeting)
        body = _meeting_body(meeting)
        special_blocks.append((body_template, f"主持人：本次会议应到{participant}"
                             f"{len(directors)}名，实到{participant}"
                             f"{sum(1 for item in meeting.get('attendance') or [] if item.get('status') != 'absent')}名，会议现在开始。"))
        special_blocks.append((body_template, "本次会议审议的议案如下："))
        for proposal in meeting["proposals"]:
            special_blocks.append((title_template, f"审议《{proposal['title']}》"))
            special_blocks.append((body_template, f"主持人：请各位{participant}审议议案《{proposal['title']}》。"))
            for text in _body_plain_text(proposal.get("body_json") or {}):
                special_blocks.append((body_template, text))
            vote = proposal.get("vote") or {}
            special_blocks.append((result_template, "主持人：表决结果为"
                                 f"同意{vote.get('agree', 0)}票、反对{vote.get('oppose', 0)}票、"
                                 f"弃权{vote.get('abstain', 0)}票、回避{vote.get('recuse', 0)}票。"))
            conclusion = "同意提交董事会审议" if proposal.get("submit_to_board", True) else "无需提交董事会审议"
            special_blocks.append((body_template, f"主持人：现在宣布《{proposal['title']}》获本次{body}审议通过，{conclusion}。"))
        special_blocks.append((body_template, "八、宣读会议决议"))
        special_blocks.append((body_template, f"主持人：本次议案已经审议通过，请各位{participant}签署相关会议文件。"))
        special_blocks.append((body_template, "九、闭会"))
        special_blocks.append((body_template, f"主持人：现在宣布本次{body}会议结束。"))
        _replace_paragraph_range(doc, content_start, content_end, special_blocks)
    else:
        _replace_paragraph_range(doc, content_start, content_end, blocks)
    _set_signature_lines(doc, [person["name"] for person in directors])
    _remove_sample_full_page_images(doc)
    doc.save(target)
    _prune_unreferenced_document_images(target)


def _build_host_script(source: Path, target: Path, meeting: dict[str, Any]) -> None:
    shutil.copy2(source, target)
    doc = Document(target)
    _apply_common(doc, meeting)
    table = doc.tables[0]
    if len(table.rows) < 6:
        raise RuntimeError("主持人串词模板结构不完整：至少需要开场、议程、议案、正文、表决和闭幕六行。")

    host = meeting.get("host_name") or meeting.get("convener_name") or "主持人"
    company = meeting["company_snapshot"]
    term = _normalize_term(meeting["board_term"])
    number = _normalize_meeting_number(meeting["meeting_number"])
    held = datetime.fromisoformat(meeting["held_at"])
    held_text = f"{held.year}年{held.month}月{held.day}日{held.strftime('%H：%M')}"
    directors = _active_directors(meeting)
    attendance = meeting.get("attendance") or []
    actual = sum(1 for item in attendance if item.get("status") != "absent")
    proposal_titles = [str(item.get("title") or "").strip() for item in meeting.get("proposals") or []]
    proposal_summary = "、".join(f"《{title}》" for title in proposal_titles if title)

    title_paragraphs = [paragraph for paragraph in doc.paragraphs if paragraph.text.strip()]
    if len(title_paragraphs) >= 3:
        _set_paragraph(title_paragraphs[0], company["full_name"])
        _set_paragraph(title_paragraphs[1], f"{term}董事会{number}会议主持人串词")
        _set_paragraph(title_paragraphs[2], f"主持人：{host}")

    opening_cells = table.rows[0]._tr.xpath("./w:tc")
    if len(opening_cells) >= 2:
        _set_xml_cell_paragraphs(opening_cells[0], ["主持人："])
        opening = [
            f"宣布会议开始。（会议时间：{held_text}开始）",
            (
                f"欢迎各位董事出席公司{term}董事会{number}会议。本次会议的召开符合"
                "《公司法》和《公司章程》的规定。"
                + (f"本次会议主要审议{proposal_summary}等事项。" if proposal_summary else "")
            ),
            f"本次董事会应到董事{len(directors)}名，实到董事{actual}名。",
        ]
        _set_xml_cell_paragraphs(opening_cells[1], opening)

    agenda_cells = table.rows[1]._tr.xpath("./w:tc")
    if len(agenda_cells) >= 2:
        _set_xml_cell_paragraphs(agenda_cells[0], ["主持人："])
        _set_xml_cell_paragraphs(agenda_cells[1], ["现在按照会议议程进行各项议案的审议。"])

    # Preserve the supplied template's three proposal row styles and closing row.
    template_title = copy.deepcopy(table.rows[2]._tr)
    template_body = copy.deepcopy(table.rows[3]._tr)
    template_vote = copy.deepcopy(table.rows[4]._tr)
    for row in list(table.rows[2:-1]):
        table._tbl.remove(row._tr)
    anchor = table.rows[-1]._tr

    items: list[tuple[str, dict[str, Any], bool]] = []
    for index, proposal in enumerate(meeting.get("proposals") or [], start=1):
        order = int(proposal.get("order") or index)
        children = proposal.get("children") or []
        if children:
            items.append((f"{order}.00", proposal, True))
            for child_index, child in enumerate(children, start=1):
                inherited = {
                    "submit_to_shareholders": proposal.get("submit_to_shareholders", False),
                    "reviews": proposal.get("reviews") or [],
                    **child,
                }
                items.append((f"{order}.{child_index:02d}", inherited, False))
        else:
            items.append((str(order), proposal, False))

    for display_order, proposal, is_mother in items:
        title = str(proposal.get("title") or "").strip()
        review_note = "（股东会审议）" if proposal.get("submit_to_shareholders") else "（董事会审议）"
        title_row = copy.deepcopy(template_title)
        cells = title_row.xpath("./w:tc")
        if len(cells) >= 2:
            _set_xml_cell_paragraphs(cells[0], ["主持人："])
            _set_xml_cell_paragraphs(cells[-1], [f"议案{display_order}是《{title}》{review_note}。"])
        anchor.addprevious(title_row)

        body_row = copy.deepcopy(template_body)
        cells = body_row.xpath("./w:tc")
        if len(cells) >= 2:
            _set_xml_cell_paragraphs(cells[0], [f"议案{display_order}"])
            confirmed_host_text = str(proposal.get("host_script_text") or "").strip()
            body_lines = (
                [line.strip() for line in confirmed_host_text.splitlines() if line.strip()]
                if confirmed_host_text
                else _body_plain_text(proposal.get("body_json") or {})
            )
            _set_xml_cell_paragraphs(cells[-1], body_lines)
        anchor.addprevious(body_row)

        vote_row = copy.deepcopy(template_vote)
        cells = vote_row.xpath("./w:tc")
        if len(cells) >= 2:
            _set_xml_cell_paragraphs(cells[0], ["主持人："])
            vote_lines: list[str]
            if is_mother:
                vote_lines = ["本项为母议案，不单独表决，请按各子议案逐项审议和表决。"]
            else:
                vote_lines = []
                recused = proposal.get("recused_person_names") or []
                if recused:
                    vote_lines.append(f"关联董事{'、'.join(recused)}对本议案回避表决，请非关联董事进行讨论、表决。")
                else:
                    vote_lines.append(f"请各位董事对议案{display_order}进行讨论、表决。")
                vote_lines.append(_vote_sentence(proposal))
                vote_lines.append(f"本议案表决结果为{proposal.get('decision_result', '通过')}。")
                vote_lines.append(_review_sentence(proposal))
            _set_xml_cell_paragraphs(cells[-1], vote_lines)
        anchor.addprevious(vote_row)

    closing_cells = table.rows[-1]._tr.xpath("./w:tc")
    if len(closing_cells) >= 2:
        _set_xml_cell_paragraphs(closing_cells[0], ["主持人："])
        _set_xml_cell_paragraphs(
            closing_cells[-1],
            ["本次会议闭幕，感谢各位出席本次会议。请各位董事会后及时签署相关文件。"],
        )
    doc.save(target)


def export_host_script(meeting: dict[str, Any]) -> Path:
    """Export only the board host script using the same template and naming rules."""
    if meeting.get("meeting_type", "board") != "board":
        meeting = next(
            (item for item in materialize_all_meetings(meeting) if item.get("meeting_type") == "board"),
            {},
        )
        if not meeting:
            raise ValueError("第一版主持词助手仅支持董事会会议")
    errors = verify_templates(settings.template_dir, True, "board")
    if errors:
        raise RuntimeError("；".join(errors))
    company = meeting["company_snapshot"]
    term = _normalize_term(meeting["board_term"])
    number = _normalize_meeting_number(meeting["meeting_number"])
    host_name = meeting.get("host_name") or meeting.get("convener_name") or "主持人"
    held_date = datetime.fromisoformat(meeting["held_at"]).strftime("%Y-%m-%d")
    folder = database.current_output_root() / _safe_filename(company.get("short_name") or company["full_name"]) / "主持词助手"
    folder.mkdir(parents=True, exist_ok=True)
    base = _safe_filename(f"{held_date}_{term}董事会{number}会议主持人串词-{host_name}")
    version = 1
    while (folder / f"{base}-v{version:03d}.docx").exists():
        version += 1
    target = folder / f"{base}-v{version:03d}.docx"
    spec = templates_for("board")["host_script"]
    source = template_path(settings.template_dir, spec["filename"], spec.get("folder", ""))
    _build_host_script(source, target, meeting)
    return target


def _hash_inventory(folder: Path) -> list[dict[str, Any]]:
    return [
        {"name": path.name, "bytes": path.stat().st_size, "sha256": sha256(path)}
        for path in sorted(folder.glob("*.docx"))
    ]


def generate_package(
    meeting: dict[str, Any],
    *,
    run_word_validation: bool = True,
    word_qa_skip_reason: str = "",
) -> dict[str, Any]:
    validation = validate_meeting(meeting)
    if not validation["valid"]:
        raise ValueError("；".join(validation["errors"]))
    meeting_type = meeting.get("meeting_type", "board")
    include_host_script = meeting.get("include_host_script", False) and meeting_type == "board"
    template_errors = verify_templates(
        settings.template_dir,
        include_host_script,
        meeting_type,
    )
    if template_errors:
        raise RuntimeError("；".join(template_errors))

    company = meeting["company_snapshot"]
    term = _normalize_term(meeting["board_term"])
    number = _normalize_meeting_number(meeting["meeting_number"])
    held_date = datetime.fromisoformat(meeting["held_at"]).strftime("%Y-%m-%d")
    body = _meeting_body(meeting)
    company_folder = database.current_output_root() / _safe_filename(company.get("short_name") or company["full_name"])
    meeting_folder = company_folder / _safe_filename(f"{held_date}_{term}{body}{number}会议")
    meeting_folder.mkdir(parents=True, exist_ok=True)
    existing = [
        int(match.group(1))
        for path in meeting_folder.glob("v[0-9][0-9][0-9]")
        if (match := re.fullmatch(r"v(\d{3})", path.name))
    ]
    version = max(existing, default=0) + 1
    version_name = f"v{version:03d}"
    final_dir = meeting_folder / version_name
    temp_dir = meeting_folder / f".tmp-{uuid.uuid4().hex}"
    temp_dir.mkdir(parents=True)
    qa_dir = temp_dir / ".qa"

    generated: list[Path] = []
    try:
        template_specs = templates_for(meeting_type)

        def src(key: str) -> Path:
            spec = template_specs[key]
            return template_path(settings.template_dir, spec["filename"], spec.get("folder", ""))

        notice = temp_dir / _safe_filename(f"01-{term}{body}{number}会议通知.docx")
        _build_notice(src("notice"), notice, meeting)
        generated.append(notice)
        agenda = temp_dir / _safe_filename(f"02-{term}{body}{number}会议议程.docx")
        _build_agenda(src("agenda"), agenda, meeting)
        generated.append(agenda)
        for index, proposal in enumerate(meeting["proposals"], start=1):
            proposal = {**proposal, "order": index}
            display_order = f"{index}.00" if proposal.get("children") else str(index)
            target = temp_dir / _safe_filename(
                f"03{index:02d}-议案{display_order}：{proposal['title']}.docx"
            )
            _build_proposal(src("proposal"), target, meeting, proposal)
            generated.append(target)
        attendance = temp_dir / _safe_filename(f"04-{term}{body}{number}会议签到册.docx")
        _build_attendance(src("attendance"), attendance, meeting)
        generated.append(attendance)
        ballot = temp_dir / _safe_filename(f"05-{term}{body}{number}会议表决票.docx")
        _build_ballot(src("ballot"), ballot, meeting)
        generated.append(ballot)
        resolution = temp_dir / _safe_filename(f"06-{term}{body}{number}会议决议.docx")
        _build_resolution(src("resolution"), resolution, meeting)
        generated.append(resolution)
        minutes = temp_dir / _safe_filename(f"07-{term}{body}{number}会议记录.docx")
        _build_minutes(src("minutes"), minutes, meeting)
        generated.append(minutes)
        if include_host_script:
            host_name = meeting.get("host_name") or meeting.get("convener_name") or "主持人"
            target = temp_dir / _safe_filename(
                f"08-{term}董事会{number}会议主持人串词-{host_name}.docx"
            )
            _build_host_script(src("host_script"), target, meeting)
            generated.append(target)

        qa_results = []
        qa_warning = ""
        if run_word_validation:
            for index, path in enumerate(generated):
                if word_processes_running():
                    qa_warning = (
                        "检测到 Microsoft Word 正在运行。为避免 Normal.dotm 冲突，"
                        "已跳过剩余文件的 Word/PDF 排版校验；DOCX 文件仍已完整生成。"
                    )
                    qa_results.extend(
                        {
                            "file": pending.name,
                            "ok": None,
                            "skipped": True,
                            "warning": qa_warning,
                        }
                        for pending in generated[index:]
                    )
                    break
                result = run_word_qa(path, qa_dir)
                if not result.get("ok"):
                    error_text = result.get("error", "")
                    qa_warning = (
                        f"{path.name} 的 Word/PDF 排版校验未完成：{error_text}。"
                        "校验进程已安全结束，DOCX 文件仍已完整生成，可关闭 Word 后在文件夹中人工复核。"
                    )
                    qa_results.append(
                        {
                            "file": path.name,
                            "ok": None,
                            "skipped": True,
                            "warning": qa_warning,
                        }
                    )
                    qa_results.extend(
                        {
                            "file": pending.name,
                            "ok": None,
                            "skipped": True,
                            "warning": "前一文件的 Word 校验未完成，已停止后续 Word 校验。",
                        }
                        for pending in generated[index + 1 :]
                    )
                    break
                result.pop("pdf_path", None)
                qa_results.append({"file": path.name, **result})
        else:
            qa_warning = word_qa_skip_reason
            qa_results = [
                {
                    "file": path.name,
                    "ok": None,
                    "skipped": True,
                    **({"warning": word_qa_skip_reason} if word_qa_skip_reason else {}),
                }
                for path in generated
            ]

        manifest = {
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "company": company["full_name"],
            "meeting": f"{term}{body}{number}会议",
            "version": version_name,
            "validation": validation,
            "templates": {
                key: {"filename": value["filename"], "sha256": value["sha256"]}
                for key, value in template_specs.items()
                if key != "host_script" or include_host_script
            },
            "files": _hash_inventory(temp_dir),
            "word_qa": qa_results,
            "word_qa_warning": qa_warning,
        }
        (temp_dir / "生成清单.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if qa_dir.exists():
            shutil.rmtree(qa_dir, ignore_errors=True)
        temp_dir.replace(final_dir)
        zip_path = meeting_folder / f"{version_name}.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(final_dir.iterdir()):
                if path.is_file():
                    archive.write(path, path.name)
        return {
            "output_dir": str(final_dir),
            "zip_path": str(zip_path),
            "version": version_name,
            "files": [path.name for path in generated],
            "manifest": manifest,
        }
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def generate_meeting_package(
    meeting: dict[str, Any], *, run_word_validation: bool = True
) -> dict[str, Any]:
    """Generate either one meeting package or a combined multi-body package."""
    meetings = materialize_all_meetings(meeting)
    if len(meetings) == 1:
        return generate_package(meetings[0], run_word_validation=run_word_validation)

    # A combined package can contain dozens of DOCX files. Starting a separate
    # Word COM process for every file makes an otherwise completed package look
    # stuck for many minutes and can be blocked by an invisible Word dialog.
    # Structural/template validation still runs for every document; reserve the
    # optional Word/PDF pass for the much smaller single-meeting workflow.
    combined_qa_warning = ""
    if run_word_validation:
        combined_qa_warning = (
            "组合会议文件较多，为避免逐份启动 Microsoft Word 导致长时间等待，"
            "已跳过自动 Word/PDF 排版校验；DOCX 均已完成结构与模板校验，请按需人工抽查。"
        )

    validation = validate_meeting(meeting)
    if not validation["valid"]:
        raise ValueError("；".join(validation["errors"]))

    company = meeting["company_snapshot"]
    held_date = datetime.fromisoformat(meeting["held_at"]).strftime("%Y-%m-%d")
    labels = [_meeting_body(item) for item in meetings]
    company_folder = database.current_output_root() / _safe_filename(
        company.get("short_name") or company["full_name"]
    )
    meeting_folder = company_folder / _safe_filename(
        f"{held_date}_{'+'.join(labels)}组合会议"
    )
    meeting_folder.mkdir(parents=True, exist_ok=True)
    existing = [
        int(match.group(1))
        for path in meeting_folder.glob("v[0-9][0-9][0-9]")
        if (match := re.fullmatch(r"v(\d{3})", path.name))
    ]
    version = max(existing, default=0) + 1
    version_name = f"v{version:03d}"
    final_dir = meeting_folder / version_name
    temp_dir = meeting_folder / f".tmp-{uuid.uuid4().hex}"
    temp_dir.mkdir(parents=True)
    generated_packages: list[dict[str, Any]] = []
    ephemeral_paths: list[tuple[Path, Path]] = []
    try:
        for single in meetings:
            result = generate_package(
                single,
                run_word_validation=False,
                word_qa_skip_reason=combined_qa_warning,
            )
            source_dir = Path(result["output_dir"])
            source_zip = Path(result["zip_path"])
            label = _meeting_body(single)
            target_name = _safe_filename(label)
            target_dir = temp_dir / target_name
            shutil.copytree(source_dir, target_dir)
            generated_packages.append(
                {
                    "meeting_type": single["meeting_type"],
                    "label": label,
                    "folder": target_name,
                    "files": result["files"],
                    "manifest": result["manifest"],
                }
            )
            ephemeral_paths.append((source_dir, source_zip))

        inventory = [
            {
                "name": path.relative_to(temp_dir).as_posix(),
                "bytes": path.stat().st_size,
                "sha256": sha256(path),
            }
            for path in sorted(temp_dir.rglob("*.docx"))
        ]
        manifest = {
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "company": company["full_name"],
            "meeting": " + ".join(labels),
            "version": version_name,
            "validation": validation,
            "packages": generated_packages,
            "files": inventory,
            "word_qa_warning": combined_qa_warning,
        }
        (temp_dir / "组合会议生成清单.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temp_dir.replace(final_dir)
        zip_path = meeting_folder / f"{version_name}.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(final_dir.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(final_dir))

        for source_dir, source_zip in ephemeral_paths:
            shutil.rmtree(source_dir, ignore_errors=True)
            source_zip.unlink(missing_ok=True)
        return {
            "output_dir": str(final_dir),
            "zip_path": str(zip_path),
            "version": version_name,
            "files": [item["name"] for item in inventory],
            "manifest": manifest,
            "packages": generated_packages,
        }
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
