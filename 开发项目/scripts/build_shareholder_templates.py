from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Cm, Pt


ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "会议文件模板-脱敏版" / "shareholder_meeting"


def build(path: Path, document_kind: str) -> None:
    doc = Document()
    section = doc.sections[0]
    section.page_width = Cm(21)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.54)
    section.bottom_margin = Cm(2.54)
    section.left_margin = Cm(2.8)
    section.right_margin = Cm(2.6)
    section.header_distance = Cm(1.5)
    section.footer_distance = Cm(1.5)
    normal = doc.styles["Normal"]
    normal.font.name = "宋体"
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
    normal.font.size = Pt(12)
    normal.paragraph_format.line_spacing = 1.5
    normal.paragraph_format.space_after = Pt(0)
    title = doc.styles["Title"]
    title.font.name = "宋体"
    title._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
    title.font.size = Pt(18)
    title.font.bold = True
    title.paragraph_format.space_after = Pt(4)
    paragraph = doc.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = paragraph.add_run(f"{{{{公司全称}}}}\n{{{{会议名称}}}}\n{document_kind}")
    run.font.name = "宋体"
    run._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
    run.font.size = Pt(18)
    run.bold = True
    doc.core_properties.title = f"股东会{document_kind}脱敏模板"
    doc.core_properties.subject = "公司治理文件助手安全模板"
    doc.core_properties.author = ""
    doc.core_properties.last_modified_by = ""
    doc.core_properties.comments = "模板仅包含样式和占位符，不包含真实公司或人员信息。"
    doc.save(path)


def main() -> None:
    TARGET.mkdir(parents=True, exist_ok=True)
    outputs = [
        (TARGET / "01-股东会决议.docx", "决  议"),
        (TARGET / "02-股东会会议记录.docx", "会议记录"),
    ]
    for path, kind in outputs:
        build(path, kind)
    hashes = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest().upper()
        for path, _ in outputs
    }
    (TARGET / "template_hashes.json").write_text(
        json.dumps(hashes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("\n".join(str(path) for path, _ in outputs))


if __name__ == "__main__":
    sys.exit(main())
