"""补值（估补）口径：中位数、实报/估补/待补采合并与 CSV 输出。

补值口径
--------
* 底表 ``households`` 是实报户；名册 ``roster`` 是缺报（或待核对）户；
* 名册户若已在底表有实报，则只按实报的“区 + 年收入”输出一行（实报）；
* 名册户若没有实报：取“同区实报收入”的中位数作为估补值；
  - 零收入与普通收入一样参与中位数（“零收入照算”）；
  - 中位数若落在半元（x.5），向上取整到 x+1（“半元向上取整”）；
  - 该区没有任何实报户时，收入留空，标为“待补采”；
* 底表中不在名册的实报户也作为“实报”输出，保证合并底稿不丢实报。

本模块只做纯计算；中位数由调用方从 ``imputation_basis`` 中读取已提交快照，
下载时不会从实报明细现算。
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

STATUS_ACTUAL = "实报"
STATUS_IMPUTED = "估补"
STATUS_PENDING = "待补采"

STATUS_KEYS = {
    STATUS_ACTUAL: "actual",
    STATUS_IMPUTED: "imputed",
    STATUS_PENDING: "pending",
}


@dataclass(frozen=True)
class BasisEntry:
    """某区的估补依据：实报户数与实报收入中位数（以 2 倍存储避免小数）。"""

    district: str
    report_count: int
    median_twice: int  # 2 × 中位数；奇数表示 x.5
    updated_seq: int

    @property
    def median(self) -> float:
        return self.median_twice / 2.0

    @property
    def median_label(self) -> str:
        if self.median_twice % 2:
            return f"{self.median_twice / 2:.1f}"
        return str(self.median_twice // 2)

    @property
    def imputed_income(self) -> int:
        # 半元向上取整：ceil(median_twice / 2)
        return (self.median_twice + 1) // 2

    def to_dict(self) -> dict:
        return {
            "district": self.district,
            "report_count": self.report_count,
            "median_twice": self.median_twice,
            "median": self.median,
            "median_label": self.median_label,
            "imputed_income": self.imputed_income,
            "updated_seq": self.updated_seq,
        }


@dataclass(frozen=True)
class ImputationRow:
    id: str
    district: str
    income: Optional[int]  # 待补采时为空
    status: str

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "district": self.district,
            "income": self.income,
            "status": self.status,
        }


def median_twice(values: Sequence[int]) -> Optional[int]:
    """返回 2 × 中位数；空集合返回 None。

    用 2 倍值保存可精确保留偶数户数时 x.5 的中位数，估补时向上取整。
    """
    ys = sorted(int(v) for v in values)
    n = len(ys)
    if n == 0:
        return None
    mid = n // 2
    if n % 2:
        return 2 * ys[mid]
    return ys[mid - 1] + ys[mid]


def build_basis_entry(
    district: str, incomes: Iterable[int], updated_seq: int
) -> Optional[BasisEntry]:
    values = [int(v) for v in incomes]
    twice = median_twice(values)
    if twice is None:
        return None
    return BasisEntry(
        district=district,
        report_count=len(values),
        median_twice=twice,
        updated_seq=int(updated_seq),
    )


def build_rows(
    households: Iterable[Mapping],
    roster: Iterable[Mapping],
    basis: Mapping[str, BasisEntry],
) -> List[ImputationRow]:
    """合并底表实报 + 名册，返回去重后的估补底稿行。

    * 底表每一户都输出一行实报（包括不在名册的实报户）；
    * 名册户若已有实报则跳过（只按实报的区与收入出一行）；
    * 其余名册户按名册区取已提交的估补依据：有依据 -> 估补，无 -> 待补采。
    """
    actual_by_id: Dict[str, Tuple[str, int]] = {}
    rows: List[ImputationRow] = []
    for h in households:
        hid = str(h["id"])
        district = str(h["district"])
        income = int(h["income"])
        actual_by_id[hid] = (district, income)
        rows.append(ImputationRow(hid, district, income, STATUS_ACTUAL))

    for r in roster:
        hid = str(r["id"])
        if hid in actual_by_id:
            # 名册户已有实报：不再按名册区生成估补行。
            continue
        district = str(r["district"])
        entry = basis.get(district)
        if entry is None or entry.report_count <= 0:
            rows.append(ImputationRow(hid, district, None, STATUS_PENDING))
        else:
            rows.append(
                ImputationRow(hid, district, entry.imputed_income, STATUS_IMPUTED)
            )

    rows.sort(key=lambda row: (row.district, row.id))
    return rows


def district_summary(rows: Sequence[ImputationRow]) -> List[dict]:
    grouped: Dict[str, Dict[str, int]] = {}
    for row in rows:
        item = grouped.setdefault(
            row.district,
            {"actual_count": 0, "imputed_count": 0, "pending_count": 0},
        )
        item[f"{STATUS_KEYS[row.status]}_count"] += 1
    summary = []
    for district in sorted(grouped):
        item = {"name": district, "total": 0, **grouped[district]}
        item["total"] = (
            item["actual_count"] + item["imputed_count"] + item["pending_count"]
        )
        summary.append(item)
    return summary


def status_counts(rows: Sequence[ImputationRow]) -> Dict[str, int]:
    counts = {"actual": 0, "imputed": 0, "pending": 0, "total": 0}
    for row in rows:
        counts[STATUS_KEYS[row.status]] += 1
        counts["total"] += 1
    return counts


def rows_to_csv(rows: Sequence[ImputationRow]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["户号", "区", "年收入", "状态"])
    for row in rows:
        writer.writerow(
            [
                row.id,
                row.district,
                "" if row.income is None else row.income,
                row.status,
            ]
        )
    return buf.getvalue()


def basis_to_csv(basis: Sequence[BasisEntry]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        ["区", "实报户数", "实报收入中位数", "估补取值", "依据版本"]
    )
    for entry in basis:
        writer.writerow(
            [
                entry.district,
                entry.report_count,
                entry.median_label,
                entry.imputed_income,
                entry.updated_seq,
            ]
        )
    return buf.getvalue()
