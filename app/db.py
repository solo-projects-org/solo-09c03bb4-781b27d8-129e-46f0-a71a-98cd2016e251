"""SQLite 连接与底表结构。"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

DEFAULT_DB_PATH = str(Path(__file__).resolve().parent.parent / "data" / "survey.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS households (
    id       TEXT PRIMARY KEY,
    district TEXT NOT NULL,
    income   INTEGER NOT NULL CHECK (income >= 0 AND income <= 10000000)
);

-- 缺报名册：只有户号与区，不含收入；整份替换时沿用本表。
CREATE TABLE IF NOT EXISTS roster (
    id       TEXT PRIMARY KEY,
    district TEXT NOT NULL
);

-- 估补依据：按区保存实报户数与实报收入中位数的“已提交快照”。
-- median_twice 存 2 × 中位数，便于精确保留 x.5 并在估补时向上取整。
CREATE TABLE IF NOT EXISTS imputation_basis (
    district     TEXT PRIMARY KEY,
    report_count INTEGER NOT NULL,
    median_twice INTEGER NOT NULL,
    updated_seq  INTEGER NOT NULL
);

-- 数据版本：每次成功提交（导入/勘误/换报名册）递增；
-- 下载在同一读事务内读取 households + roster + imputation_basis。
CREATE TABLE IF NOT EXISTS app_state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def resolve_db_path(db_path: str | os.PathLike | None = None) -> str:
    path = db_path or os.environ.get("GINI_DB_PATH") or DEFAULT_DB_PATH
    return str(path)


def ensure_parent_dir(db_path: str) -> None:
    if db_path != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)


@contextmanager
def db_conn(db_path: str | os.PathLike | None = None) -> Iterator[sqlite3.Connection]:
    """提交/回滚/关闭一体化连接上下文。

    正常退出 -> COMMIT；抛异常 -> ROLLBACK，保证整批原子性。
    """
    path = resolve_db_path(db_path)
    ensure_parent_dir(path)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: str | os.PathLike | None = None) -> None:
    path = resolve_db_path(db_path)
    ensure_parent_dir(path)
    with db_conn(path) as conn:
        conn.executescript(SCHEMA)
