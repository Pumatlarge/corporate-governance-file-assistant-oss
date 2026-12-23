from __future__ import annotations

from zipfile import ZipFile
import hashlib
import json

from app.config import settings
from app.template_manifest import MEETING_TEMPLATES, template_path, verify_templates


SENSITIVE_MARKERS = (
    "真实公司全称",
    "真实公司简称",
    "真实证券代码",
    "真实人员姓名",
    "真实办公地址",
    "真实联系电话",
)


def test_template_bundle_contains_only_shareable_files():
    files = [path for path in settings.template_dir.rglob("*") if path.is_file()]
    docx_files = [path for path in files if path.suffix.lower() == ".docx"]
    assert len(docx_files) == 45
    assert not [path for path in files if path.suffix.lower() in {".pdf", ".doc"}]

    for path in docx_files:
        assert not any(marker in str(path) for marker in SENSITIVE_MARKERS)
        with ZipFile(path) as archive:
            names = archive.namelist()
            assert not [
                name
                for name in names
                if name.startswith(("word/media/", "word/embeddings/"))
            ]
            searchable = "\n".join(
                archive.read(name).decode("utf-8", errors="ignore")
                for name in names
                if name.endswith((".xml", ".rels"))
            )
        assert not [marker for marker in SENSITIVE_MARKERS if marker in searchable]


def test_every_shareable_template_has_a_valid_hash():
    for meeting_type, specs in MEETING_TEMPLATES.items():
        assert verify_templates(
            settings.template_dir,
            include_host_script=meeting_type == "board",
            meeting_type=meeting_type,
        ) == []
        for spec in specs.values():
            assert template_path(
                settings.template_dir,
                spec["filename"],
                spec.get("folder", ""),
            ).is_file()


def test_shareholder_templates_have_local_hashes_and_no_media():
    folder = settings.template_dir / "shareholder_meeting"
    hashes = json.loads((folder / "template_hashes.json").read_text(encoding="utf-8"))
    assert set(hashes) == {"01-股东会决议.docx", "02-股东会会议记录.docx"}
    for filename, expected in hashes.items():
        path = folder / filename
        assert hashlib.sha256(path.read_bytes()).hexdigest().upper() == expected
        with ZipFile(path) as archive:
            assert not [name for name in archive.namelist() if name.startswith(("word/media/", "word/embeddings/"))]
