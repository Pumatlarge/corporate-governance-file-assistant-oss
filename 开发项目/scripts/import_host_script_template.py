from __future__ import annotations

import argparse
import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TARGET = PROJECT_ROOT / "会议文件模板-脱敏版" / "board" / "08-主持人串词.docx"
DOCUMENT_RUNTIME_ROOT = (
    Path.home() / ".codex" / "plugins" / "cache" / "openai-primary-runtime" / "documents"
)


def privacy_scrub_script() -> Path | None:
    candidates = sorted(
        DOCUMENT_RUNTIME_ROOT.glob("*/skills/documents/scripts/privacy_scrub.py"),
        reverse=True,
    )
    return candidates[0] if candidates else None


def set_paragraph(paragraph, text: str) -> None:
    if paragraph.runs:
        paragraph.runs[0].text = text
        for run in paragraph.runs[1:]:
            run.text = ""
    else:
        paragraph.add_run(text)


def set_cell_paragraphs(cell, texts: list[str]) -> None:
    paragraphs = list(cell.paragraphs)
    if not paragraphs:
        paragraph = OxmlElement("w:p")
        cell._tc.append(paragraph)
        paragraphs = list(cell.paragraphs)
    while len(paragraphs) < len(texts):
        clone = copy.deepcopy(paragraphs[-1]._p)
        cell._tc.append(clone)
        paragraphs = list(cell.paragraphs)
    for paragraph, text in zip(paragraphs, texts):
        set_paragraph(paragraph, text)
    for paragraph in paragraphs[len(texts):]:
        cell._tc.remove(paragraph._p)


def build_sanitized_template(source: Path, target: Path) -> None:
    doc = Document(source)
    visible = [paragraph for paragraph in doc.paragraphs if paragraph.text.strip()]
    if len(visible) < 3 or not doc.tables or len(doc.tables[0].rows) < 6:
        raise ValueError("源文件不是受支持的主持人串词模板结构。")

    set_paragraph(visible[0], "示例股份有限公司")
    set_paragraph(visible[1], "第一届董事会第一次会议主持人串稿")
    set_paragraph(visible[2], "主持人：示例董事1")

    table = doc.tables[0]
    keep_rows = [
        copy.deepcopy(table.rows[0]._tr),
        copy.deepcopy(table.rows[1]._tr),
        copy.deepcopy(table.rows[2]._tr),
        copy.deepcopy(table.rows[3]._tr),
        copy.deepcopy(table.rows[4]._tr),
        copy.deepcopy(table.rows[-1]._tr),
    ]
    for row in list(table.rows):
        table._tbl.remove(row._tr)
    for row in keep_rows:
        table._tbl.append(row)

    safe_rows = [
        (
            "主持人：",
            [
                "宣布会议开始。（会议时间：2026年1月8日10：00开始）",
                "欢迎各位董事出席公司第一届董事会第一次会议。本次会议的召开符合《公司法》和《公司章程》的规定。",
                "本次董事会应到董事9名，实到董事9名。",
            ],
        ),
        ("主持人：", ["现在按照会议议程进行各项议案的审议。"]),
        ("主持人：", ["议案1是《关于示例事项的议案》（董事会审议）。"]),
        ("议案1", ["本段为模板占位内容，生成文件时将替换为用户填写的议案正文。"]),
        ("主持人：", ["请各位董事对议案1进行讨论、表决。", "表决结果：同意9票、反对0票、弃权0票、回避0票。"]),
        ("主持人：", ["本次会议闭幕，感谢各位出席本次会议。请各位董事会后及时签署相关文件。"]),
    ]
    for row, (left, right_lines) in zip(table.rows, safe_rows):
        set_cell_paragraphs(row.cells[0], [left])
        set_cell_paragraphs(row.cells[-1], right_lines)

    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.with_suffix(".staged.docx")
    doc.save(staged)
    privacy_scrub = privacy_scrub_script()
    if privacy_scrub:
        subprocess.run([sys.executable, str(privacy_scrub), str(staged), "--out", str(target)], check=True)
        staged.unlink()
    else:
        staged.replace(target)

    manifest_path = target.parents[1] / "template_hashes.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    digest = hashlib.sha256(target.read_bytes()).hexdigest().upper()
    manifest.setdefault("board", {})["host_script"] = digest
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="导入并脱敏董事会主持人串词 Word 模板")
    parser.add_argument("source", type=Path)
    parser.add_argument("--target", type=Path, default=DEFAULT_TARGET)
    args = parser.parse_args()
    build_sanitized_template(args.source.resolve(), args.target.resolve())
    print(args.target.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
