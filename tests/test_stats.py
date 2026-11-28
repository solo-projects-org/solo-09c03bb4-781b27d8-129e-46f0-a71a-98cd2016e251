"""统计分解的正确性测试，含 O(n^2) 暴力对照。"""

import random

from app.stats import compute_stats, unordered_abs_sum, sum_abs_to_sorted


def brute_unordered(values):
    return sum(
        abs(values[i] - values[j])
        for i in range(len(values))
        for j in range(i + 1, len(values))
    )


def test_unordered_abs_sum_known():
    assert unordered_abs_sum([0, 10]) == 10
    assert unordered_abs_sum([0, 10, 10]) == 20
    assert unordered_abs_sum([3, 1, 2]) == brute_unordered([3, 1, 2])
    assert unordered_abs_sum([]) == 0
    assert unordered_abs_sum([7]) == 0


def test_unordered_abs_sum_matches_brute_force():
    rng = random.Random(20261126)
    for n in range(0, 40):
        vals = [rng.randint(0, 10_000_000) for _ in range(n)]
        assert unordered_abs_sum(vals) == brute_unordered(vals)


def test_sum_abs_to_sorted_helper():
    vals = sorted([3, 1, 4, 1, 5, 9, 2])
    pref = [0]
    s = 0
    for v in vals:
        s += v
        pref.append(s)
    for x in (0, 1, 4, 7, 100):
        assert sum_abs_to_sorted(vals, pref, x) == sum(abs(x - v) for v in vals)


def test_no_data():
    st = compute_stats([])
    d = st.to_dict()
    assert st.status == "no_data"
    assert d["gini"] is None
    assert d["same_district_contribution"] is None
    assert d["cross_district_contribution"] is None


def test_all_zero_everything_is_zero():
    st = compute_stats([("A", 0), ("A", 0), ("B", 0)])
    assert st.status == "all_zero"
    d = st.to_dict()
    assert d["gini"] == 0
    assert d["same_district_contribution"] == 0
    assert d["cross_district_contribution"] == 0
    assert d["denominator"] == 0


def test_two_households_same_and_cross():
    # n=2, S=10, 统一有序分母 2*2*10=40；|0-10| 有序合计 20 -> G=0.5
    same = compute_stats([("A", 0), ("A", 10)])
    assert abs(same.gini - 0.5) < 1e-12
    assert abs(same.same_contribution - 0.5) < 1e-12
    assert abs(same.cross_contribution - 0.0) < 1e-12

    cross = compute_stats([("A", 0), ("B", 10)])
    assert abs(cross.gini - 0.5) < 1e-12
    assert abs(cross.same_contribution - 0.0) < 1e-12
    assert abs(cross.cross_contribution - 0.5) < 1e-12


def test_three_households_known_split():
    # A:0,100  B:100 -> P_total=200, nS=600 -> G=1/3
    st = compute_stats([("A", 0), ("A", 100), ("B", 100)])
    assert abs(st.gini - 1 / 3) < 1e-12
    assert abs(st.same_contribution - 1 / 6) < 1e-12
    assert abs(st.cross_contribution - 1 / 6) < 1e-12
    assert abs(st.same_contribution + st.cross_contribution - st.gini) < 1e-12


def test_decomposition_matches_brute_force_random():
    rng = random.Random(424242)
    districts = ["甲", "乙", "丙"]
    for _ in range(30):
        n = rng.randint(1, 60)
        rows = [
            (rng.choice(districts), rng.randint(0, 1000)) for _ in range(n)
        ]
        st = compute_stats(rows)
        incomes = [y for _, y in rows]
        s_total = sum(incomes)
        if s_total == 0:
            assert st.gini == 0
            continue
        ordered_total = sum(
            abs(incomes[i] - incomes[j]) for i in range(n) for j in range(n)
        )
        ordered_same = sum(
            abs(incomes[i] - incomes[j])
            for i in range(n)
            for j in range(n)
            if rows[i][0] == rows[j][0]
        )
        denom = 2 * n * s_total
        assert st.abs_diff_sum_ordered == ordered_total
        assert st.same_ordered == ordered_same
        assert st.cross_ordered == ordered_total - ordered_same
        assert abs(st.gini - ordered_total / denom) < 1e-12
        assert abs(st.same_contribution - ordered_same / denom) < 1e-12
        assert abs(st.cross_contribution - (ordered_total - ordered_same) / denom) < 1e-12
        assert abs(st.same_contribution + st.cross_contribution - st.gini) < 1e-12


def test_district_only_move_keeps_gini_changes_split():
    rows_before = [("A", 0), ("A", 100), ("B", 100)]
    before = compute_stats(rows_before)
    # 仅把 H2(收入100) 从 A 移到 B
    rows_after = [("A", 0), ("B", 100), ("B", 100)]
    after = compute_stats(rows_after)

    assert before.abs_diff_sum_ordered == after.abs_diff_sum_ordered
    assert abs(before.gini - after.gini) < 1e-15
    assert abs(after.same_contribution - 0.0) < 1e-12
    assert abs(after.cross_contribution - 1 / 3) < 1e-12
    assert before.same_contribution != after.same_contribution
    assert before.cross_contribution != after.cross_contribution


def test_single_household_is_zero_not_error():
    st = compute_stats([("A", 12345)])
    assert st.status == "ok"
    assert st.gini == 0
    assert st.same_contribution == 0
    assert st.cross_contribution == 0
