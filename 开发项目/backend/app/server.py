from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import uvicorn


def _runtime_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def _load_config() -> tuple[Path, dict[str, Any]]:
    root = _runtime_root()
    config_path = root / "server-config.json"
    if not config_path.is_file():
        raise RuntimeError("缺少 server-config.json，请先运行“初始化服务器.ps1”。")
    config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    username = str(config.get("username", "")).strip()
    password = str(config.get("password", ""))
    if not username or len(password) < 12:
        raise RuntimeError("服务器账号不能为空，密码至少需要12个字符。请重新初始化服务器。")
    return root, config


def _resolve_folder(root: Path, value: Any, default: str) -> Path:
    path = Path(str(value or default))
    return (path if path.is_absolute() else root / path).resolve()


def _apply_environment(root: Path, config: dict[str, Any]) -> None:
    data_dir = _resolve_folder(root, config.get("data_directory"), "data")
    output_dir = _resolve_folder(root, config.get("output_directory"), "output")
    backup_dir = _resolve_folder(root, config.get("backup_directory"), "backups")
    for path in (data_dir, output_dir, backup_dir, root / "logs"):
        path.mkdir(parents=True, exist_ok=True)
    os.environ.update(
        {
            "BOARD_DOC_SERVER_MODE": "1",
            "BOARD_DOC_SERVER_USERNAME": str(config["username"]),
            "BOARD_DOC_SERVER_PASSWORD": str(config["password"]),
            "BOARD_DOC_DATA_DIR": str(data_dir),
            "BOARD_DOC_OUTPUT_DIR": str(output_dir),
            "BOARD_DOC_BACKUP_DIR": str(backup_dir),
            "BOARD_DOC_BACKUP_RETENTION_DAYS": str(config.get("backup_retention_days", 30)),
        }
    )


def _configure_logging(root: Path) -> None:
    logging.basicConfig(
        filename=root / "logs" / "server.log",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        encoding="utf-8",
    )


def main() -> int:
    root, config = _load_config()
    _apply_environment(root, config)
    _configure_logging(root)
    pid_path = root / "server.pid"
    pid_path.write_text(str(os.getpid()), encoding="ascii")
    try:
        from .main import app

        uvicorn.run(
            app,
            host=str(config.get("host", "0.0.0.0")),
            port=int(config.get("port", 8765)),
            log_config=None,
            access_log=False,
        )
        return 0
    finally:
        pid_path.unlink(missing_ok=True)


def backup_main() -> int:
    root, config = _load_config()
    _apply_environment(root, config)
    _configure_logging(root)
    from . import database

    database.initialize_database()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = database.export_backup(Path(os.environ["BOARD_DOC_BACKUP_DIR"]) / f"manual-{stamp}.zip")
    (root / "last-manual-backup.txt").write_text(str(target), encoding="utf-8")
    return 0
