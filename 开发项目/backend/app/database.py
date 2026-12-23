from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from .config import settings


SCHEMA_VERSION = 3


def utc_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(settings.db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def initialize_database() -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    if settings.db_path.exists():
        _pre_migration_backup()
    with connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS companies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS people (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS personnel_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                source_kind TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS meetings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE RESTRICT,
                status TEXT NOT NULL DEFAULT 'draft',
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS generation_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_id INTEGER NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
                status TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS host_attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_id INTEGER NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
                payload_blob BLOB NOT NULL,
                encrypted_path TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS host_drafts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_id INTEGER NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
                proposal_key TEXT NOT NULL,
                version INTEGER NOT NULL,
                parent_id INTEGER REFERENCES host_drafts(id) ON DELETE SET NULL,
                selected INTEGER NOT NULL DEFAULT 0,
                payload_blob BLOB NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_host_drafts_meeting_key
                ON host_drafts(meeting_id, proposal_key, version);
            CREATE TABLE IF NOT EXISTS host_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_id INTEGER NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
                status TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ai_consents (
                fingerprint TEXT PRIMARY KEY,
                confirmed_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS shareholder_meetings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE RESTRICT,
                status TEXT NOT NULL DEFAULT 'draft',
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS shareholder_sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shareholder_meeting_id INTEGER NOT NULL REFERENCES shareholder_meetings(id) ON DELETE CASCADE,
                payload_blob BLOB NOT NULL,
                encrypted_path TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS shareholder_versions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shareholder_meeting_id INTEGER NOT NULL REFERENCES shareholder_meetings(id) ON DELETE CASCADE,
                version INTEGER NOT NULL,
                reason TEXT NOT NULL,
                payload_blob BLOB NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_shareholder_versions_project_version
                ON shareholder_versions(shareholder_meeting_id, version);
            CREATE TABLE IF NOT EXISTS shareholder_generation_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shareholder_meeting_id INTEGER NOT NULL REFERENCES shareholder_meetings(id) ON DELETE CASCADE,
                status TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
    create_daily_backup()


def _pre_migration_backup() -> None:
    with sqlite3.connect(settings.db_path) as conn:
        has_metadata = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='metadata'"
        ).fetchone()
        if not has_metadata:
            return
        row = conn.execute(
            "SELECT value FROM metadata WHERE key='schema_version'"
        ).fetchone()
    current = int(row[0]) if row else 0
    if current < SCHEMA_VERSION:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(
            settings.db_path,
            settings.backup_dir / f"pre-migration-v{current}-{stamp}.sqlite3",
        )


def create_daily_backup() -> Path | None:
    if not settings.db_path.exists():
        return None
    day = datetime.now().strftime("%Y%m%d")
    target = settings.backup_dir / f"daily-{day}.zip"
    if not target.exists():
        export_backup(target)
    backups = sorted(settings.backup_dir.glob("daily-*.zip"), key=lambda p: p.stat().st_mtime)
    for old in backups[:-settings.backup_retention_days]:
        old.unlink(missing_ok=True)
    return target


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def export_backup(target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.suffix.lower() == ".sqlite3":
        with connection() as conn:
            backup_conn = sqlite3.connect(target)
            try:
                conn.backup(backup_conn)
            finally:
                backup_conn.close()
        return target
    if target.suffix.lower() != ".zip":
        target = target.with_suffix(".zip")
    with tempfile.TemporaryDirectory(prefix="board-backup-") as temp_name:
        temp = Path(temp_name)
        database_copy = temp / "board-docs.sqlite3"
        with connection() as conn:
            backup_conn = sqlite3.connect(database_copy)
            try:
                conn.backup(backup_conn)
            finally:
                backup_conn.close()
        from .security import protect_bytes

        encrypted_database = temp / "board-docs.sqlite3.dpapi"
        encrypted_database.write_bytes(protect_bytes(database_copy.read_bytes()))
        database_copy.unlink()
        files = [encrypted_database]
        for folder_name in ("host-attachments", "shareholder-sources"):
            attachments = settings.data_dir / folder_name
            if attachments.exists():
                for source in attachments.rglob("*.bin"):
                    relative = Path(folder_name) / source.relative_to(attachments)
                    destination = temp / relative
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, destination)
                    files.append(destination)
        manifest = {
            "format": "board-doc-generator-encrypted-backup",
            "schema_version": SCHEMA_VERSION,
            "created_at": utc_now(),
            "files": [
                {"path": path.relative_to(temp).as_posix(), "sha256": _sha256(path), "bytes": path.stat().st_size}
                for path in files
            ],
            "notes": "API Key 未包含；加密内容仅当前 Windows 用户可解密。",
        }
        manifest_path = temp / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(manifest_path, "manifest.json")
            for path in files:
                archive.write(path, path.relative_to(temp).as_posix())
    return target


def restore_backup(source: Path) -> None:
    source = source.resolve()
    if not source.exists():
        raise FileNotFoundError(source)
    if source.suffix.lower() == ".zip":
        _restore_zip_backup(source)
        return
    check = sqlite3.connect(source)
    try:
        integrity = check.execute("PRAGMA integrity_check").fetchone()
        if not integrity or integrity[0] != "ok":
            raise ValueError("备份文件未通过 SQLite 完整性检查")
        tables = {
            row[0]
            for row in check.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        required = {"companies", "people", "meetings", "generation_jobs"}
        if not required.issubset(tables):
            raise ValueError("所选文件不是公司治理文件助手备份")
    finally:
        check.close()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if settings.db_path.exists():
        export_backup(settings.backup_dir / f"before-restore-{stamp}.sqlite3")
    _restore_sqlite_contents(source)
    for suffix in ("-wal", "-shm"):
        try:
            Path(str(settings.db_path) + suffix).unlink(missing_ok=True)
        except PermissionError:
            pass
    initialize_database()


def _restore_zip_backup(source: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="board-restore-") as temp_name:
        temp = Path(temp_name)
        with zipfile.ZipFile(source) as archive:
            names = archive.namelist()
            for name in names:
                candidate = (temp / name).resolve()
                try:
                    candidate.relative_to(temp.resolve())
                except ValueError as exc:
                    raise ValueError("备份 ZIP 包含不安全路径") from exc
            archive.extractall(temp)
        manifest_path = temp / "manifest.json"
        if not manifest_path.exists():
            raise ValueError("备份 ZIP 缺少校验清单")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("format") != "board-doc-generator-encrypted-backup":
            raise ValueError("不是受支持的公司治理文件助手备份")
        if int(manifest.get("schema_version", 0)) > SCHEMA_VERSION:
            raise ValueError("备份数据库版本高于当前程序，请先升级程序")
        for item in manifest.get("files") or []:
            path = (temp / item["path"]).resolve()
            if not path.is_file() or _sha256(path) != item["sha256"]:
                raise ValueError(f"备份文件校验失败：{item['path']}")
        encrypted_database = temp / "board-docs.sqlite3.dpapi"
        if not encrypted_database.exists():
            raise ValueError("备份 ZIP 缺少加密数据库")
        from .security import unprotect_bytes

        database_copy = temp / "board-docs.sqlite3"
        try:
            database_copy.write_bytes(unprotect_bytes(encrypted_database.read_bytes()))
        except Exception as exc:
            raise ValueError("加密数据库无法解密；该备份仅能由创建它的 Windows 用户恢复") from exc
        check = sqlite3.connect(database_copy)
        try:
            integrity = check.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise ValueError("备份数据库未通过完整性检查")
        finally:
            check.close()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        if settings.db_path.exists():
            export_backup(settings.backup_dir / f"before-restore-{stamp}.zip")
        for folder_name in ("host-attachments", "shareholder-sources"):
            restored_attachments = temp / folder_name
            live_attachments = settings.data_dir / folder_name
            previous = settings.data_dir / f"{folder_name}-before-restore-{stamp}"
            if live_attachments.exists():
                shutil.move(str(live_attachments), str(previous))
            if restored_attachments.exists():
                shutil.copytree(restored_attachments, live_attachments)
        _restore_sqlite_contents(database_copy)
        for suffix in ("-wal", "-shm"):
            try:
                Path(str(settings.db_path) + suffix).unlink(missing_ok=True)
            except PermissionError:
                pass
    initialize_database()


def _restore_sqlite_contents(source: Path) -> None:
    """Restore through SQLite's backup API so Windows need not replace an open DB file."""
    source_conn = sqlite3.connect(source)
    destination_conn = sqlite3.connect(settings.db_path)
    try:
        source_conn.backup(destination_conn)
    finally:
        destination_conn.close()
        source_conn.close()


def _decode(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    if "payload" in result:
        result.update(json.loads(result.pop("payload")))
    return result


def list_records(table: str, where: str = "", params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    sql = f"SELECT * FROM {table}"
    if where:
        sql += f" WHERE {where}"
    sql += " ORDER BY id DESC"
    with connection() as conn:
        return [_decode(row) for row in conn.execute(sql, params).fetchall()]


def get_record(table: str, record_id: int) -> dict[str, Any] | None:
    with connection() as conn:
        row = conn.execute(f"SELECT * FROM {table} WHERE id=?", (record_id,)).fetchone()
        return _decode(row) if row else None


def insert_record(
    table: str,
    payload: dict[str, Any],
    *,
    foreign: dict[str, Any] | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    now = utc_now()
    foreign = foreign or {}
    columns = [*foreign.keys()]
    values: list[Any] = [*foreign.values()]
    if status is not None:
        columns.append("status")
        values.append(status)
    columns.extend(["payload", "created_at", "updated_at"])
    values.extend([json.dumps(payload, ensure_ascii=False), now, now])
    placeholders = ",".join("?" for _ in columns)
    with connection() as conn:
        cursor = conn.execute(
            f"INSERT INTO {table}({','.join(columns)}) VALUES({placeholders})",
            values,
        )
        record_id = int(cursor.lastrowid)
    return get_record(table, record_id) or {}


def update_record(
    table: str,
    record_id: int,
    payload: dict[str, Any],
    *,
    status: str | None = None,
) -> dict[str, Any] | None:
    parts = ["payload=?", "updated_at=?"]
    values: list[Any] = [json.dumps(payload, ensure_ascii=False), utc_now()]
    if status is not None:
        parts.append("status=?")
        values.append(status)
    values.append(record_id)
    with connection() as conn:
        conn.execute(
            f"UPDATE {table} SET {','.join(parts)} WHERE id=?",
            values,
        )
    return get_record(table, record_id)


def delete_record(table: str, record_id: int) -> bool:
    with connection() as conn:
        cursor = conn.execute(f"DELETE FROM {table} WHERE id=?", (record_id,))
        return cursor.rowcount > 0


def insert_snapshot(company_id: int, source_kind: str, payload: dict[str, Any]) -> int:
    with connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO personnel_snapshots(company_id, source_kind, payload, created_at)
            VALUES(?,?,?,?)
            """,
            (company_id, source_kind, json.dumps(payload, ensure_ascii=False), utc_now()),
        )
        return int(cursor.lastrowid)


def get_metadata(key: str, default: str = "") -> str:
    with connection() as conn:
        row = conn.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
    return str(row[0]) if row else default


def set_metadata(key: str, value: str) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES(?, ?)",
            (key, value),
        )


def current_output_root() -> Path:
    configured = get_metadata("output_root").strip()
    root = Path(configured).expanduser().resolve() if configured else settings.output_root
    root.mkdir(parents=True, exist_ok=True)
    return root
