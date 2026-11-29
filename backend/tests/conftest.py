# -*- coding: utf-8 -*-
"""pytest 公共夹具：临时 SQLite 库 + 种子数据，全程不依赖 LLM。"""
import sys
import tempfile
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import db  # noqa: E402
import seed  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def setup_db():
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    db.DB_PATH = Path(tmp.name)
    db.init_db()
    seed.init_seed()
    yield
