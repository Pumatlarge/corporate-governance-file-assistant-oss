from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
TEST_DATA = Path(tempfile.mkdtemp(prefix="board-doc-generator-tests-"))
os.environ["BOARD_DOC_DATA_DIR"] = str(TEST_DATA)
os.environ["BOARD_DOC_OUTPUT_DIR"] = str(TEST_DATA / "generated")
os.environ["BOARD_DOC_TEMPLATE_DIR"] = str(ROOT / "会议文件模板-脱敏版")


@pytest.fixture(scope="session", autouse=True)
def initialize_test_database():
    from app import database

    database.initialize_database()
