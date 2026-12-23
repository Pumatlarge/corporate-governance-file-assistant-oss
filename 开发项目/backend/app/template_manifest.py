from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path


TEMPLATE_BUNDLE_NAME = "会议文件模板-脱敏版"

FILENAMES = {
    "notice": "01-会议通知.docx",
    "agenda": "02-会议议程.docx",
    "proposal": "03-议案模板.docx",
    "attendance": "04-签到册.docx",
    "ballot": "05-表决票.docx",
    "resolution": "06-会议决议.docx",
    "minutes": "07-会议记录.docx",
    "host_script": "08-主持人串词.docx",
}

MEETING_TYPE_KEYS = (
    "board",
    "audit_committee",
    "strategy_committee",
    "nomination_committee",
    "remuneration_committee",
    "independent_director_meeting",
)


def _resource_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parents[2]


def _default_template_dir() -> Path:
    return Path(
        os.getenv(
            "BOARD_DOC_TEMPLATE_DIR",
            _resource_root() / TEMPLATE_BUNDLE_NAME,
        )
    ).resolve()


def _load_hashes() -> dict[str, dict[str, str]]:
    manifest = _default_template_dir() / "template_hashes.json"
    if not manifest.is_file():
        return {}
    return json.loads(manifest.read_text(encoding="utf-8"))


TEMPLATE_HASHES = _load_hashes()


def _templates_for_type(meeting_type: str) -> dict[str, dict[str, str]]:
    keys = list(FILENAMES)
    if meeting_type != "board":
        keys.remove("host_script")
    hashes = TEMPLATE_HASHES.get(meeting_type, {})
    return {
        key: {
            "filename": FILENAMES[key],
            "folder": meeting_type,
            "sha256": hashes.get(key, ""),
        }
        for key in keys
    }


MEETING_TEMPLATES = {
    meeting_type: _templates_for_type(meeting_type)
    for meeting_type in MEETING_TYPE_KEYS
}

TEMPLATES = MEETING_TEMPLATES["board"]
AUDIT_COMMITTEE_TEMPLATES = MEETING_TEMPLATES["audit_committee"]
STRATEGY_COMMITTEE_TEMPLATES = MEETING_TEMPLATES["strategy_committee"]
NOMINATION_COMMITTEE_TEMPLATES = MEETING_TEMPLATES["nomination_committee"]
REMUNERATION_COMMITTEE_TEMPLATES = MEETING_TEMPLATES["remuneration_committee"]
INDEPENDENT_DIRECTOR_TEMPLATES = MEETING_TEMPLATES["independent_director_meeting"]


def templates_for(meeting_type: str = "board") -> dict[str, dict[str, str]]:
    return MEETING_TEMPLATES.get(meeting_type, TEMPLATES)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def template_path(template_dir: Path, filename: str, folder: str = "") -> Path:
    if folder:
        scoped = template_dir / folder / filename
        if scoped.exists():
            return scoped
    direct = template_dir / filename
    if direct.exists():
        return direct
    matches = sorted(
        template_dir.rglob(filename),
        key=lambda path: (len(path.relative_to(template_dir).parts), str(path)),
    )
    return matches[0] if matches else direct


def verify_templates(
    template_dir: Path,
    include_host_script: bool = False,
    meeting_type: str = "board",
) -> list[str]:
    errors: list[str] = []
    templates = templates_for(meeting_type)
    keys = [key for key in templates if include_host_script or key != "host_script"]
    for key in keys:
        spec = templates[key]
        path = template_path(template_dir, spec["filename"], spec.get("folder", ""))
        if not path.exists():
            errors.append(f"缺少模板：{path.name}")
            continue
        expected = spec.get("sha256", "")
        if not expected:
            errors.append(f"模板缺少校验值：{path.name}")
            continue
        actual = sha256(path)
        if actual != expected:
            errors.append(f"模板已变化：{path.name}（SHA-256 不匹配）")
    return errors
