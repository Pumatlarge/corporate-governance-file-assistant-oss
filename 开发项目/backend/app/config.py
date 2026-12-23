from __future__ import annotations

import os
import secrets
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path


APP_NAME = "CorporateGovernanceFileAssistant"


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _resource_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return _project_root()


def _portable_root() -> Path | None:
    if not getattr(sys, "frozen", False):
        return None
    executable_root = Path(sys.executable).resolve().parent
    return executable_root if (executable_root / "portable.flag").is_file() else None


@dataclass(frozen=True)
class Settings:
    project_root: Path
    resource_root: Path
    data_dir: Path
    db_path: Path
    backup_dir: Path
    output_root: Path
    template_dir: Path
    frontend_dist: Path
    session_token: str
    server_mode: bool
    server_username: str
    server_password: str
    backup_retention_days: int


def load_settings() -> Settings:
    project_root = _project_root()
    resource_root = _resource_root()
    portable_root = _portable_root()
    local_app_data = Path(
        os.getenv("LOCALAPPDATA", str(project_root / ".local-data"))
    )
    current_data_dir = local_app_data / APP_NAME
    legacy_data_dirs = (
        local_app_data / "GovernanceWenshu",
        local_app_data / "BoardMeetingDocGenerator",
    )
    if not portable_root and not current_data_dir.exists():
        legacy_data_dir = next((path for path in legacy_data_dirs if path.exists()), None)
        if legacy_data_dir:
            shutil.move(str(legacy_data_dir), str(current_data_dir))
    data_dir = Path(
        os.getenv(
            "BOARD_DOC_DATA_DIR",
            portable_root / "data" if portable_root else current_data_dir,
        )
    ).resolve()
    template_dir = Path(
        os.getenv(
            "BOARD_DOC_TEMPLATE_DIR",
            resource_root / "会议文件模板-脱敏版",
        )
    ).resolve()
    output_root = Path(
        os.getenv(
            "BOARD_DOC_OUTPUT_DIR",
            portable_root / "output" if portable_root else data_dir / "generated",
        )
    ).resolve()
    backup_dir = Path(
        os.getenv("BOARD_DOC_BACKUP_DIR", data_dir / "backups")
    ).resolve()
    try:
        backup_retention_days = max(
            1, min(3650, int(os.getenv("BOARD_DOC_BACKUP_RETENTION_DAYS", "30")))
        )
    except ValueError:
        backup_retention_days = 30
    server_mode = os.getenv("BOARD_DOC_SERVER_MODE", "").strip().lower() in {
        "1", "true", "yes", "on"
    }
    for path in (data_dir, backup_dir, output_root):
        path.mkdir(parents=True, exist_ok=True)
    return Settings(
        project_root=project_root,
        resource_root=resource_root,
        data_dir=data_dir,
        db_path=data_dir / "board-docs.sqlite3",
        backup_dir=backup_dir,
        output_root=output_root,
        template_dir=template_dir,
        frontend_dist=resource_root / "frontend" / "dist",
        session_token=secrets.token_urlsafe(32),
        server_mode=server_mode,
        server_username=os.getenv("BOARD_DOC_SERVER_USERNAME", "").strip(),
        server_password=os.getenv("BOARD_DOC_SERVER_PASSWORD", ""),
        backup_retention_days=backup_retention_days,
    )


settings = load_settings()
