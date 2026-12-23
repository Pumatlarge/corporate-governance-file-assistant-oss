from __future__ import annotations

import base64

from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.server import _resolve_folder


def _basic(username: str, password: str) -> dict[str, str]:
    value = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    return {"Authorization": f"Basic {value}"}


def test_server_mode_requires_basic_authentication():
    original = (settings.server_mode, settings.server_username, settings.server_password)
    object.__setattr__(settings, "server_mode", True)
    object.__setattr__(settings, "server_username", "admin")
    object.__setattr__(settings, "server_password", "strong-test-password")
    try:
        with TestClient(app) as client:
            denied = client.get("/api/health")
            assert denied.status_code == 401
            assert denied.headers["www-authenticate"].startswith("Basic ")
            assert client.get(
                "/api/health", headers=_basic("admin", "wrong-password")
            ).status_code == 401
            accepted = client.get(
                "/api/health", headers=_basic("admin", "strong-test-password")
            )
            assert accepted.status_code == 200
            assert accepted.json()["server_mode"] is True
    finally:
        object.__setattr__(settings, "server_mode", original[0])
        object.__setattr__(settings, "server_username", original[1])
        object.__setattr__(settings, "server_password", original[2])


def test_server_relative_directories_stay_inside_delivery_folder(tmp_path):
    assert _resolve_folder(tmp_path, "backups", "unused") == (tmp_path / "backups").resolve()
    absolute = (tmp_path / "external").resolve()
    assert _resolve_folder(tmp_path, absolute, "unused") == absolute
