"""基尼系数及其同区/跨区贡献分解（精确、非分档算法）。

口径（按户等权）
----------------
设样本有 n 户，年收入为 x_1 ... x_n，总收入 S = Σx_i。

    全市基尼 G = Σ_i Σ_j |x_i - x_j| / (2 n S)      （S > 0）

把有序户对 (i, j) 按“是否同区”拆成两个互斥集合：

    A_same  = Σ_{i,j 同区} |x_i - x_j|
    A_cross = Σ_{i,j 跨区} |x_i - x_j|
    A_total = A_same + A_cross = Σ_i Σ_j |x_i - x_j|

则两项贡献沿用同一个全市分母 2 n S：

    C_same  = A_same  / (2 n S)
    C_cross = A_cross / (2 n S)
    G       = C_same + C_cross

若按无序户对 i < j 计算 P = Σ_{i<j}|x_i-x_j|，则 A = 2P，
代入后 G = P / (n S)，与上式完全等价。本模块内部用“排序 + 前缀和”
O(n log n) 精确计算 P，不逐档扫描收入分布；所有绝对差合计均为 Python
大整数，不存在累计浮点误差。
"""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Sequence, Tuple

INCOME_MIN = 0
INCOME_MAX = 10_000_000  # 1000 万（整数元）


def unordered_abs_sum(values: Sequence[int]) -> int:
    """返回 Σ_{i<j} |v_i - v_j|（无序户对绝对差之和，精确整数）。

    排序后，第 i 个值（从 0 起）与之前 i 个值的绝对差合计为
        i * v_i - prefix_i
    其中 prefix_i 是之前所有值之和。
    """
    ys = sorted(values)
    acc = 0
    prefix = 0
    for i, y in enumerate(ys):
        acc += i * y - prefix
        prefix += y
    return acc


def sum_abs_to_sorted(
    sorted_values: Sequence[int], prefix_sums: Sequence[int], x: int
) -> int:
    """给定已排序集合及其前缀和，计算 Σ_j |x - v_j|（精确整数）。"""
    m = len(sorted_values)
    k = bisect_left(sorted_values, x)
    # 前 k 个值 < x（bisect_left 下等于 x 的也在右侧，但差值为 0，不影响）
    left = x * k - prefix_sums[k]
    right = (prefix_sums[m] - prefix_sums[k]) - x * (m - k)
    return left + right


@dataclass
class DistrictStat:
    name: str
    count: int
    income_sum: int
    pair_abs_sum_unordered: int  # 区内无序户对绝对差之和

    def to_dict(self, denominator: int) -> dict:
        ordered = 2 * self.pair_abs_sum_unordered
        contribution = (ordered / denominator) if denominator > 0 else 0.0
        return {
            "name": self.name,
            "count": self.count,
            "income_sum": self.income_sum,
            "pair_abs_sum": self.pair_abs_sum_unordered,  # 无序口径
            "abs_diff_sum_ordered": ordered,
            "same_district_contribution": contribution,
        }


@dataclass
class Stats:
    status: str  # "no_data" | "all_zero" | "ok"
    count: int = 0
    district_count: int = 0
    total_income: int = 0
    pair_abs_sum_unordered: int = 0
    same_unordered: int = 0
    cross_unordered: int = 0
    districts: List[DistrictStat] = field(default_factory=list)

    # ---- 派生口径 ----
    @property
    def denominator_ordered(self) -> int:
        """全市统一分母：2 n S。"""
        return 2 * self.count * self.total_income

    @property
    def abs_diff_sum_ordered(self) -> int:
        return 2 * self.pair_abs_sum_unordered

    @property
    def same_ordered(self) -> int:
        return 2 * self.same_unordered

    @property
    def cross_ordered(self) -> int:
        return 2 * self.cross_unordered

    @property
    def gini(self):
        d = self.denominator_ordered
        if d <= 0:
            return None
        return self.abs_diff_sum_ordered / d

    @property
    def same_contribution(self):
        d = self.denominator_ordered
        if d <= 0:
            return None
        return self.same_ordered / d

    @property
    def cross_contribution(self):
        d = self.denominator_ordered
        if d <= 0:
            return None
        return self.cross_ordered / d

    @property
    def has_data(self) -> bool:
        return self.status != "no_data"

    @property
    def all_zero(self) -> bool:
        return self.status == "all_zero"

    def to_dict(self) -> dict:
        denom = self.denominator_ordered
        if self.status == "no_data":
            return {
                "status": "no_data",
                "has_data": False,
                "message": "无数据",
                "count": 0,
                "district_count": 0,
                "total_income": 0,
                "gini": None,
                "same_district_contribution": None,
                "cross_district_contribution": None,
                "denominator": None,
                "districts": [],
            }
        if self.status == "all_zero":
            gini = same = cross = 0.0
        else:
            gini = self.gini
            same = self.same_contribution
            cross = self.cross_contribution
        return {
            "status": self.status,
            "has_data": True,
            "all_zero": self.all_zero,
            "count": self.count,
            "district_count": self.district_count,
            "total_income": self.total_income,
            # 统一的全市分母（有序户对公式 2nS）
            "denominator": denom,
            "denominator_ordered": denom,
            "denominator_unordered": self.count * self.total_income,
            # 绝对差分子：同时给有序和无序口径，便于核对
            "abs_diff_sum_ordered": self.abs_diff_sum_ordered,
            "same_abs_diff_sum_ordered": self.same_ordered,
            "cross_abs_diff_sum_ordered": self.cross_ordered,
            "pair_abs_sum_unordered": self.pair_abs_sum_unordered,
            "same_pair_abs_sum_unordered": self.same_unordered,
            "cross_pair_abs_sum_unordered": self.cross_unordered,
            # 三项系数
            "gini": gini,
            "same_district_contribution": same,
            "cross_district_contribution": cross,
            # 兼容更短的键名
            "same_contribution": same,
            "cross_contribution": cross,
            "districts": [d.to_dict(denom) for d in self.districts],
        }


def compute_stats(rows: Iterable[Tuple[str, int]]) -> Stats:
    """rows: (district, income) 二元组的可迭代对象，必须是整批勘误后的样本。"""
    rows = list(rows)
    n = len(rows)
    if n == 0:
        return Stats(status="no_data")

    by_district: Dict[str, List[int]] = defaultdict(list)
    total_income = 0
    for district, income in rows:
        by_district[district].append(int(income))
        total_income += int(income)

    district_stats: List[DistrictStat] = []
    same_unordered = 0
    for name in sorted(by_district.keys()):
        vals = by_district[name]
        p = unordered_abs_sum(vals)
        same_unordered += p
        district_stats.append(
            DistrictStat(
                name=name,
                count=len(vals),
                income_sum=sum(vals),
                pair_abs_sum_unordered=p,
            )
        )

    # 收入非负，S == 0 当且仅当所有收入为 0：按需求各项记 0。
    if total_income == 0:
        return Stats(
            status="all_zero",
            count=n,
            district_count=len(by_district),
            total_income=0,
            pair_abs_sum_unordered=0,
            same_unordered=0,
            cross_unordered=0,
            districts=district_stats,
        )

    total_unordered = unordered_abs_sum([y for _, y in rows])
    cross_unordered = total_unordered - same_unordered
    # 整数运算保证 cross 不会为负；防御性钳制无必要，但保留断言意图：
    if cross_unordered < 0:  # pragma: no cover - 数学上不可能
        raise ArithmeticError("跨区绝对差合计为负，分解不一致")

    return Stats(
        status="ok",
        count=n,
        district_count=len(by_district),
        total_income=total_income,
        pair_abs_sum_unordered=total_unordered,
        same_unordered=same_unordered,
        cross_unordered=cross_unordered,
        districts=district_stats,
    )
