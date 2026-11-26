"""pytest 公共夹具：每个测试一个全新的临时 SQLite 文件。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "test_geo.db"
    monkeypatch.setenv("DB_PATH", str(db_path))
    # ALLOW_RESET 保持测试间可按需开启
    from app.main import app

    with TestClient(app) as c:
        yield c
