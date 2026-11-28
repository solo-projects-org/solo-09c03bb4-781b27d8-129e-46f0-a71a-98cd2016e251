"""业务服务：整批导入、整批勘误、名册换报、取数统计、样例生成。

原子性约定
----------
* 先在内存中完整解析 + 校验上传文件（含户号重复检查），通过后才碰数据库；
* 导入底表：同一事务内 DELETE + 批量 INSERT，任何写入失败整体回滚，旧底表保留；
* 勘误：先按勘误表中的户号做点查存在性，再在同一事务内逐行 UPDATE；
  任一户号不存在或写入失败 -> 抛异常 -> ROLLBACK，底表与页面结果均不变；
* 换报名册：同一事务内 DELETE + 批量 INSERT，失败回滚，旧名册保留；
* 统计结果不落地，每次从事务提交后的底表只读重算，因此“底表不变”时结果必然不变。

勘误写入只按主键更新勘误表内的户号，不读取、不重写未更正户的明细。
补值依据（分区实报收入中位数）在提交事务内写入 ``imputation_basis``：
导入时全部重算；勘误只重算受影响区（换区时含迁出、迁入两区）；
下载只读已提交的依据快照，不现算中位数。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from .db import db_conn, resolve_db_path
from .imputation import (
    BasisEntry,
    ImputationRow,
    basis_to_csv,
    build_basis_entry,
    build_rows,
    rows_to_csv,
)
from .parsing import (
    HouseholdRecord,
    parse_household_csv,
    parse_roster_csv,
    records_to_csv,
)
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


# ---------------------------------------------------------------------------
# 估补依据：已在提交事务内按区取实报收入快照。
# ---------------------------------------------------------------------------


def _next_seq(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT value FROM app_state WHERE key = 'data_seq'"
    ).fetchone()
    return int(row[0]) + 1 if row else 1


def _set_seq(conn: sqlite3.Connection, seq: int) -> None:
    conn.execute(
        "INSERT INTO app_state (key, value) VALUES ('data_seq', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (str(seq),),
    )


def _district_incomes(
    conn: sqlite3.Connection, districts: Iterable[str]
) -> dict:
    """从当前实报底表按区取收入；只查指定区（勘误时只碰受影响区）。"""
    wanted = {str(d) for d in districts}
    incomes: dict = {d: [] for d in wanted}
    if not wanted:
        return incomes
    ordered = sorted(wanted)
    # 大勘误批次可能涉及很多区；分块避免 SQLite 绑定参数上限。
    chunk_size = 500
    for start in range(0, len(ordered), chunk_size):
        chunk = ordered[start : start + chunk_size]
        placeholders = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT district, income FROM households "
            f"WHERE district IN ({placeholders})",
            tuple(chunk),
        ).fetchall()
        for row in rows:
            incomes.setdefault(str(row["district"]), []).append(int(row["income"]))
    return incomes


def _write_basis(
    conn: sqlite3.Connection, districts: Iterable[str], seq: int
) -> None:
    """按区重算并写入估补依据；只碰传入的区，其他区快照不受影响。"""
    districts = sorted({str(d) for d in districts})
    for district in districts:
        conn.execute("DELETE FROM imputation_basis WHERE district = ?", (district,))
    incomes_by_district = _district_incomes(conn, districts)
    for district in districts:
        entry = build_basis_entry(district, incomes_by_district[district], seq)
        if entry is not None:
            conn.execute(
                "INSERT INTO imputation_basis "
                "(district, report_count, median_twice, updated_seq) "
                "VALUES (?, ?, ?, ?)",
                (entry.district, entry.report_count, entry.median_twice, entry.updated_seq),
            )


def _reset_basis(conn: sqlite3.Connection, seq: int) -> None:
    """整表重导后按新底表全量重建估补依据（户号/区可能变化）。"""
    conn.execute("DELETE FROM imputation_basis")
    new_districts = [
        str(r["district"])
        for r in conn.execute("SELECT DISTINCT district FROM households").fetchall()
    ]
    _write_basis(conn, new_districts, seq)


def load_basis(
    conn: sqlite3.Connection, districts: Optional[Iterable[str]] = None
) -> dict:
    sql = "SELECT district, report_count, median_twice, updated_seq FROM imputation_basis"
    params: Tuple = ()
    if districts is not None:
        wanted = {str(d) for d in districts}
        if not wanted:
            return {}
        sql += " WHERE district IN (" + ", ".join("?" for _ in wanted) + ")"
        params = tuple(sorted(wanted))
    rows = conn.execute(sql, params).fetchall()
    return {
        str(r["district"]): BasisEntry(
            district=str(r["district"]),
            report_count=int(r["report_count"]),
            median_twice=int(r["median_twice"]),
            updated_seq=int(r["updated_seq"]),
        )
        for r in rows
    }


def load_roster(conn: sqlite3.Connection) -> List[dict]:
    rows = conn.execute("SELECT id, district FROM roster ORDER BY id ASC").fetchall()
    return [dict(r) for r in rows]


def load_households(conn: sqlite3.Connection) -> List[dict]:
    rows = conn.execute(
        "SELECT id, district, income FROM households ORDER BY id ASC"
    ).fetchall()
    return [dict(r) for r in rows]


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
    """解析 + 整批替换底表。返回导入户数。

    底表与估补依据在同一事务内替换：整表重导后按新底表全量重算依据，
    名册不随底表重导清空，因此会沿用旧名册按新底表估补。
    """
    records = parse_household_csv(raw)  # 校验失败直接抛 CsvValidationError
    path = resolve_db_path(db_path)
    try:
        with db_conn(path) as conn:
            seq = _next_seq(conn)
            conn.execute("DELETE FROM households")
            conn.executemany(
                "INSERT INTO households (id, district, income) VALUES (?, ?, ?)",
                [(r.id, r.district, r.income) for r in records],
            )
            _reset_basis(conn, seq)
            _set_seq(conn, seq)
    except sqlite3.Error as exc:
        raise WriteFailed(f"写入底表失败，已回滚，原底表与结果不变：{exc}") from exc
    return len(records)


def save_roster_bytes(raw, db_path=None) -> int:
    """解析 + 整批替换缺报名册。返回名册户数。

    名册只存户号与区；校验失败或写入失败时旧名册保留，供数仍用原名册。
    """
    records = parse_roster_csv(raw)
    path = resolve_db_path(db_path)
    try:
        with db_conn(path) as conn:
            conn.execute("DELETE FROM roster")
            conn.executemany(
                "INSERT INTO roster (id, district) VALUES (?, ?)",
                [(r.id, r.district) for r in records],
            )
            seq = _next_seq(conn)
            _set_seq(conn, seq)
    except sqlite3.Error as exc:
        raise WriteFailed(f"写入名册失败，已回滚，原名册与供数不变：{exc}") from exc
    return len(records)


def clear_roster(db_path=None) -> None:
    path = resolve_db_path(db_path)
    with db_conn(path) as conn:
        conn.execute("DELETE FROM roster")
        _set_seq(conn, _next_seq(conn))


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
            affected: Set[str] = set()  # 需要重算估补依据的区
            for r in records:
                old_district, old_income = existing[r.id]
                new_district = r.district if r.district is not None else old_district
                new_income = r.income if r.income is not None else old_income
                affected.add(str(old_district))
                affected.add(str(new_district))  # 换区时迁出、迁入两区都重算
                cur = conn.execute(
                    "UPDATE households SET district = ?, income = ? WHERE id = ?",
                    (new_district, new_income, r.id),
                )
                if cur.rowcount != 1:  # 并发删除等极端情况
                    raise WriteFailed(
                        f"更新户号 {r.id} 时影响行数异常（{cur.rowcount}），整批回滚"
                    )

            # 3) 只重算受影响区；其他区的依据快照保持原版本。
            seq = _next_seq(conn)
            _write_basis(conn, affected, seq)
            _set_seq(conn, seq)
    except BatchRejected:
        raise
    except WriteFailed:
        raise
    except sqlite3.Error as exc:
        raise WriteFailed(f"写入勘误失败，已回滚，底表与结果不变：{exc}") from exc

    return stats_from_db(path)


# ---------------------------------------------------------------------------
# 补值底稿：同一提交状态内取实报、名册与估补依据。
# ---------------------------------------------------------------------------


@dataclass
class ImputationWorkbook:
    rows: List[ImputationRow]
    basis: List[BasisEntry]
    roster: List[dict]
    households: List[dict]
    seq: int

    @property
    def roster_count(self) -> int:
        return len(self.roster)

    @property
    def households_count(self) -> int:
        return len(self.households)

    @property
    def csv_text(self) -> str:
        return rows_to_csv(self.rows)

    @property
    def basis_csv_text(self) -> str:
        return basis_to_csv(self.basis)

    def districts(self) -> List[str]:
        found: Set[str] = set()
        for row in self.rows:
            found.add(row.district)
        for entry in self.basis:
            found.add(entry.district)
        return sorted(found)


def build_imputation_workbook(
    households: Sequence[Mapping],
    roster: Sequence[Mapping],
    basis: Mapping[str, BasisEntry],
    seq: int = 0,
) -> ImputationWorkbook:
    within_basis = [basis[d] for d in sorted(basis)]
    rows = build_rows(households, roster, basis)
    return ImputationWorkbook(
        rows=rows,
        basis=within_basis,
        roster=[dict(r) for r in roster],
        households=[dict(h) for h in households],
        seq=seq,
    )


def load_imputation_workbook(db_path=None, districts: Optional[Iterable[str]] = None):
    """在一个只读事务里同时读实报、名册与已提交的估补依据。

    三份数据来自同一 SQLite 快照（同一连接、同一读事务），
    下载时不会从实报明细重新计算中位数。传入 districts 时只输出该区的行。
    """
    path = resolve_db_path(db_path)
    with db_conn(path) as conn:
        conn.execute("BEGIN")  # 显式读事务，拿到一致的快照
        households = load_households(conn)
        roster = load_roster(conn)
        basis = load_basis(conn)
        row = conn.execute(
            "SELECT value FROM app_state WHERE key = 'data_seq'"
        ).fetchone()
        seq = int(row[0]) if row else 0
    workbook = build_imputation_workbook(households, roster, basis, seq)
    if districts is not None:
        wanted = sorted({str(d) for d in districts})
        workbook.rows = [r for r in workbook.rows if r.district in wanted]
        workbook.basis = [b for b in workbook.basis if b.district in wanted]
    return workbook


def ensure_imputation_ready(db_path=None) -> bool:
    """已有底表可直接使用：库中已有 households 但依据为空时惰性补建一次。

    仅在启动/首次访问时执行；依据一旦建立就只由导入、勘误在各自事务内更新，
    不会在下载或页面浏览时从实报明细现算。返回是否执行了补建。
    """
    path = resolve_db_path(db_path)
    with db_conn(path) as conn:
        has_households = (
            int(conn.execute("SELECT COUNT(*) FROM households").fetchone()[0]) > 0
        )
        has_basis = (
            int(conn.execute("SELECT COUNT(*) FROM imputation_basis").fetchone()[0]) > 0
        )
        if not has_households or has_basis:
            return False
        seq = _next_seq(conn)
        districts = [
            str(r["district"])
            for r in conn.execute(
                "SELECT DISTINCT district FROM households"
            ).fetchall()
        ]
        _write_basis(conn, districts, seq)
        _set_seq(conn, seq)
    return True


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
