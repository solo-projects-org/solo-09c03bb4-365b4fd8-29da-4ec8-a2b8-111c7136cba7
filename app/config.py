"""全局配置：全部可由环境变量覆盖，便于容器与测试使用。"""
from __future__ import annotations

import os
from pathlib import Path


def _default_db_path() -> str:
    # 容器内通过 DB_PATH=/data/geo_supply.db 指向数据卷；
    # 本地直接运行时落在工作目录的 data/ 下。
    return os.environ.get("DB_PATH") or str(Path("data") / "geo_supply.db")


class Settings:
    def __init__(self) -> None:
        self.db_path: str = _default_db_path()
        self.allow_reset: bool = os.environ.get("ALLOW_RESET", "0").lower() in {
            "1",
            "true",
            "yes",
            "on",
        }

    def refresh(self) -> "Settings":
        # 测试中用 monkeypatch.setenv 后可重新读取。
        self.db_path = _default_db_path()
        self.allow_reset = os.environ.get("ALLOW_RESET", "0").lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        return self


settings = Settings()
