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
