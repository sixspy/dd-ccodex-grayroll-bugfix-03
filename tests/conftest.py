"""测试隔离：每个用例使用独立的临时 SQLite，避免共享 data/app.db 造成假绿/假红。"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch):
    import db

    monkeypatch.setattr(db, "DB_PATH", tmp_path / "app.db")
    db.init_db()
    yield
