from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path

from .config import settings


_ENTROPY = b"BoardMeetingDocGenerator:v2"


def _fallback_key() -> bytes:
    """Non-Windows development fallback; production Windows uses DPAPI."""
    key_path = settings.data_dir / "secrets" / "development.key"
    key_path.parent.mkdir(parents=True, exist_ok=True)
    if not key_path.exists():
        key_path.write_bytes(os.urandom(32))
    return key_path.read_bytes()


def protect_bytes(value: bytes) -> bytes:
    if os.name == "nt":
        import win32crypt

        return bytes(win32crypt.CryptProtectData(value, None, _ENTROPY, None, None, 0))
    # This authenticated fallback exists only for tests/development on non-Windows.
    key = _fallback_key()
    stream = hashlib.shake_256(key + b"encrypt").digest(len(value))
    cipher = bytes(a ^ b for a, b in zip(value, stream))
    tag = hashlib.sha256(key + cipher).digest()
    return b"DEV1" + tag + cipher


def unprotect_bytes(value: bytes) -> bytes:
    if os.name == "nt":
        import win32crypt

        return bytes(win32crypt.CryptUnprotectData(value, _ENTROPY, None, None, 0)[1])
    if not value.startswith(b"DEV1") or len(value) < 36:
        raise ValueError("加密内容格式无效")
    key = _fallback_key()
    tag, cipher = value[4:36], value[36:]
    if hashlib.sha256(key + cipher).digest() != tag:
        raise ValueError("加密内容校验失败")
    stream = hashlib.shake_256(key + b"encrypt").digest(len(cipher))
    return bytes(a ^ b for a, b in zip(cipher, stream))


def protect_text(value: str) -> bytes:
    return protect_bytes(value.encode("utf-8"))


def unprotect_text(value: bytes) -> str:
    return unprotect_bytes(value).decode("utf-8")


def save_secret(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(protect_text(value))


def load_secret(path: Path) -> str:
    return unprotect_text(path.read_bytes()) if path.exists() else ""


def masked_secret(value: str) -> str:
    if not value:
        return ""
    tail = value[-4:] if len(value) >= 4 else value[-1:]
    return f"••••••••{tail}"
