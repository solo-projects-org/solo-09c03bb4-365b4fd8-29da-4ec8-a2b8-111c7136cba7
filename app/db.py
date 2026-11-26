"""SQLite 连接与表结构。

深度一律用整数厘米存储，区间 [start_cm, end_cm)，含起不含止。
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS archive (
    id             INTEGER PRIMARY KEY CHECK (id = 1),  -- 单孔、单指标：只允许一行
    hole_code      TEXT    NOT NULL UNIQUE,
    indicator_code TEXT    NOT NULL,
    total_depth_m  INTEGER NOT NULL CHECK (total_depth_m > 0),  -- 整米孔深（米数）
    created_at     TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS assay (
    seg_no     TEXT    PRIMARY KEY,           -- 样段号（业务主键）
    start_cm   INTEGER NOT NULL,
    end_cm     INTEGER NOT NULL,
    grade      REAL    NOT NULL,              -- 品位
    kind       TEXT    NOT NULL CHECK (kind IN ('original', 'retest')),
    status     TEXT    NOT NULL DEFAULT 'active'
                       CHECK (status IN ('active', 'canceled')),
    created_at TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT    NOT NULL DEFAULT (datetime('now')),
    CHECK (start_cm >= 0 AND start_cm < end_cm)
);

-- 新增 / 更正 / 撤销的操作留痕（快照为当时整条化验的 JSON）
CREATE TABLE IF NOT EXISTS assay_revision (
    rev_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    seg_no       TEXT    NOT NULL,
    op           TEXT    NOT NULL CHECK (op IN ('add', 'correct', 'cancel')),
    snapshot_json TEXT   NOT NULL,
    reason       TEXT,
    created_at   TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- 每个米段每一版供数内容（只在内容变化时追加一版）
CREATE TABLE IF NOT EXISTS supply_version (
    meter_no     INTEGER NOT NULL,            -- 1 起：第 n 米 = [(n-1)*100, n*100) cm
    version      INTEGER NOT NULL,
    content_json TEXT    NOT NULL,
    content_hash TEXT    NOT NULL,
    change_note  TEXT,
    created_at   TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (meter_no, version)
);

-- 米段的待处理状态。pending_version 非空表示该版仍待地质建模员处理/确认。
CREATE TABLE IF NOT EXISTS meter_state (
    meter_no          INTEGER PRIMARY KEY,
    latest_version    INTEGER NOT NULL DEFAULT 0,
    pending_version   INTEGER,
    confirmed_version INTEGER,
    updated_at        TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- 单孔的高品位段下限（单例；未设置时不划段）
CREATE TABLE IF NOT EXISTS segment_config (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    min_grade  REAL    NOT NULL,             -- 品位下限；>= 下限即为高品位
    updated_at TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- 高品位段。segment_id 一经分配即不再复用；退役段保留行以便追溯。
CREATE TABLE IF NOT EXISTS segment (
    segment_id  INTEGER PRIMARY KEY,
    start_meter INTEGER NOT NULL CHECK (start_meter >= 1),
    end_meter   INTEGER NOT NULL CHECK (end_meter >= start_meter),
    status      TEXT    NOT NULL DEFAULT 'active'
                        CHECK (status IN ('active', 'retired')),
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    retired_at  TEXT
);

-- 编号只增不减的持久序号。即使某编号对应的段已退役，重启后也不会再分配。
CREATE TABLE IF NOT EXISTS segment_id_seq (
    id      INTEGER PRIMARY KEY CHECK (id = 1),
    last_id INTEGER NOT NULL DEFAULT 0 CHECK (last_id >= 0)
);

CREATE INDEX IF NOT EXISTS idx_assay_status ON assay(status);
CREATE INDEX IF NOT EXISTS idx_revision_seg ON assay_revision(seg_no);
CREATE INDEX IF NOT EXISTS idx_state_pending ON meter_state(pending_version);
CREATE INDEX IF NOT EXISTS idx_segment_status ON segment(status, start_meter);
"""


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    """新建一个 SQLite 连接。

    isolation_level=None => 驱动不自动开事务，由 service 显式
    BEGIN IMMEDIATE / COMMIT / ROLLBACK，保证“化验变动 + 供数状态”同生共死。
    """
    path = str(db_path or settings.db_path)
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    if path != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    init_db(conn)
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def get_db() -> Iterator[sqlite3.Connection]:
    """FastAPI 依赖：每请求一连接。"""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()
