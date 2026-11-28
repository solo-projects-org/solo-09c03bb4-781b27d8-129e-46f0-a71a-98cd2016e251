"""业务服务：整批导入、整批勘误、取数统计、样例生成。

原子性约定
----------
* 先在内存中完整解析 + 校验上传文件（含户号重复检查），通过后才碰数据库；
* 导入底表：同一事务内 DELETE + 批量 INSERT，任何写入失败整体回滚，旧底表保留；
* 勘误：先按勘误表中的户号做点查存在性，再在同一事务内逐行 UPDATE；
  任一户号不存在或写入失败 -> 抛异常 -> ROLLBACK，底表与页面结果均不变；
* 统计结果不落地，每次从事务提交后的底表只读重算，因此“底表不变”时结果必然不变。

勘误写入只按主键更新勘误表内的户号，不读取、不重写未更正户的明细。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import List, Optional

from .db import db_conn, resolve_db_path
from .parsing import HouseholdRecord, parse_household_csv, records_to_csv
from .stats import (
    Stats,
    compute_stats,
    sum_abs_to_sorted,
)


class BatchRejected(Exception):
    """整批业务校验未通过（如勘误户号不存在），数据库未被修改。"""

    def __init__(self, message: str, issues: Optional[List[str]] = None):
        super().__init__(message)
        self.message = message
        self.issues = issues or [message]


class WriteFailed(Exception):
    """SQLite 写入失败；事务已回滚。"""


# 首次进入、库中无样本时，样例按钮使用的内置演示底表。
DEMO_CSV = """\
户号,区,年收入
H001,甲区,180000
H002,甲区,90000
H003,乙区,320000
H004,乙区,60000
H005,丙区,150000
H006,丙区,0
"""


@dataclass
class ErrataOutcome:
    applied: List[HouseholdRecord]
    stats: Stats
    csv_text: str


def stats_from_db(db_path=None) -> Stats:
    path = resolve_db_path(db_path)
    with db_conn(path) as conn:
        rows = conn.execute("SELECT district, income FROM households").fetchall()
    return compute_stats([(r["district"], r["income"]) for r in rows])


def list_households(db_path=None, limit: Optional[int] = None) -> List[dict]:
    path = resolve_db_path(db_path)
    sql = "SELECT id, district, income FROM households ORDER BY id ASC"
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    with db_conn(path) as conn:
        rows = conn.execute(sql).fetchall()
    return [dict(r) for r in rows]


def count_households(db_path=None) -> int:
    path = resolve_db_path(db_path)
    with db_conn(path) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM households").fetchone()[0])


def import_csv_bytes(raw, db_path=None) -> int:
    """解析 + 整批替换底表。返回导入户数。"""
    records = parse_household_csv(raw)  # 校验失败直接抛 CsvValidationError
    path = resolve_db_path(db_path)
    try:
        with db_conn(path) as conn:
            conn.execute("DELETE FROM households")
            conn.executemany(
                "INSERT INTO households (id, district, income) VALUES (?, ?, ?)",
                [(r.id, r.district, r.income) for r in records],
            )
    except sqlite3.Error as exc:
        raise WriteFailed(f"写入底表失败，已回滚，原底表与结果不变：{exc}") from exc
    return len(records)


def apply_errata_bytes(raw, db_path=None) -> ErrataOutcome:
    records = parse_household_csv(raw, partial=True)
    stats = apply_errata_records(records, db_path)
    return ErrataOutcome(applied=records, stats=stats, csv_text=records_to_csv(records))


def apply_errata_records(
    records: List[HouseholdRecord], db_path=None
) -> Stats:
    path = resolve_db_path(db_path)
    try:
        with db_conn(path) as conn:
            # 1) 只点查勘误表里出现的户号；同时取出原值，用于“留空=不变”合并。
            existing: dict = {}
            missing: List[str] = []
            for r in records:
                row = conn.execute(
                    "SELECT district, income FROM households WHERE id = ?", (r.id,)
                ).fetchone()
                if row is None:
                    missing.append(r.id)
                else:
                    existing[r.id] = (row["district"], int(row["income"]))
            if missing:
                preview = "、".join(missing[:10])
                more = f" 等 {len(missing)} 户" if len(missing) > 10 else ""
                raise BatchRejected(
                    "勘误表整批退回：以下户号不在当前底表中，底表与结果均未改变",
                    issues=[
                        f"户号“{hid}”在当前底表中不存在" for hid in missing[:50]
                    ]
                    + ([f"……另有 {len(missing) - 50} 个未知户号"] if len(missing) > 50 else [])
                    + [f"未知户号：{preview}{more}"],
                )

            # 2) 全部存在才逐行更新（同一事务；留空字段沿用原值）。
            for r in records:
                old_district, old_income = existing[r.id]
                new_district = r.district if r.district is not None else old_district
                new_income = r.income if r.income is not None else old_income
                cur = conn.execute(
                    "UPDATE households SET district = ?, income = ? WHERE id = ?",
                    (new_district, new_income, r.id),
                )
                if cur.rowcount != 1:  # 并发删除等极端情况
                    raise WriteFailed(
                        f"更新户号 {r.id} 时影响行数异常（{cur.rowcount}），整批回滚"
                    )
    except BatchRejected:
        raise
    except WriteFailed:
        raise
    except sqlite3.Error as exc:
        raise WriteFailed(f"写入勘误失败，已回滚，底表与结果不变：{exc}") from exc

    return stats_from_db(path)


# ---------------------------------------------------------------------------
# 网页“可试”样例：根据当前底表实时生成一定能对上户号的改收入 / 换区单行勘误。
# ---------------------------------------------------------------------------


def _all_rows(db_path) -> List[dict]:
    path = resolve_db_path(db_path)
    with db_conn(path) as conn:
        rows = conn.execute(
            "SELECT id, district, income FROM households "
            "ORDER BY income DESC, id ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def build_income_example(db_path=None) -> Optional[HouseholdRecord]:
    rows = _all_rows(db_path)
    return income_example_from_rows(rows) if rows else None


def income_example_from_rows(rows: List[dict]) -> Optional[HouseholdRecord]:
    if not rows:
        return None
    # 调用方通常已按收入降序排列；这里不依赖该顺序，直接选最高收入户。
    target = max(rows, key=lambda r: (int(r["income"]),))
    old = int(target["income"])
    new_income = old // 2 if old > 0 else 60_000
    if new_income == old:  # 防御：保证样例确实改了收入
        new_income = 0 if old != 0 else 1
    return HouseholdRecord(
        id=target["id"], district=target["district"], income=new_income
    )


def build_district_example(db_path=None) -> Optional[HouseholdRecord]:
    rows = _all_rows(db_path)
    return district_example_from_rows(rows) if rows else None


def district_example_from_rows(rows: List[dict]) -> Optional[HouseholdRecord]:
    if not rows:
        return None

    # 构造每个区的有序收入 + 前缀和，用于快速评估换区引起的同区绝对差变化。
    district_values: dict = {}
    for r in rows:
        district_values.setdefault(r["district"], []).append(int(r["income"]))
    sorted_map = {d: sorted(v) for d, v in district_values.items()}
    prefix_map = {}
    for d, vals in sorted_map.items():
        pref = [0]
        s = 0
        for v in vals:
            s += v
            pref.append(s)
        prefix_map[d] = pref

    districts = sorted(district_values.keys())
    ordered = sorted(rows, key=lambda r: (-int(r["income"]), str(r["id"])))

    best = None  # (abs_delta, hid, x, target_d)
    checked = 0
    for r in ordered:  # 已按收入降序
        if checked >= 500:
            break
        checked += 1
        hid, cur_d, x = r["id"], r["district"], int(r["income"])
        q_own = sum_abs_to_sorted(sorted_map[cur_d], prefix_map[cur_d], x)
        for target_d in districts:
            if target_d == cur_d:
                continue
            q_target = sum_abs_to_sorted(
                sorted_map[target_d], prefix_map[target_d], x
            )
            delta = q_target - q_own  # 无序口径下 P_same 的变化量
            cand = (abs(delta), hid, x, target_d)
            if best is None or cand[0] > best[0]:
                best = cand
        if best is not None and best[0] > 0:
            break  # 已找到会让同区/跨区项明显变化的走法

    if best is not None and best[0] > 0:
        _, hid, x, target_d = best
        return HouseholdRecord(id=hid, district=target_d, income=x)

    # 所有收入相同（或只有一个区）等无法评估出差异的情形：给一个确定可用的走法。
    target = ordered[0]
    cur_d = target["district"]
    other = next((d for d in districts if d != cur_d), None)
    if other is None:
        used = set(districts)
        other = next(
            name
            for name in ("样例新区", "其他区", "乙区", "B区")
            if name not in used
        )
    return HouseholdRecord(
        id=target["id"], district=other, income=int(target["income"])
    )


def ensure_demo_data(db_path=None) -> bool:
    """库为空时载入内置演示底表；返回是否执行了载入。"""
    if count_households(db_path) > 0:
        return False
    import_csv_bytes(DEMO_CSV.encode("utf-8"), db_path)
    return True
