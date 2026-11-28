# -*- coding: utf-8 -*-
"""补值底稿：估补口径、名册合并、快照一致性、按区下载与原子性。"""

import sqlite3

import pytest

from app import services
from app.imputation import (
    STATUS_ACTUAL,
    STATUS_IMPUTED,
    STATUS_PENDING,
    basis_to_csv,
    build_basis_entry,
    build_rows,
    median_twice,
    rows_to_csv,
)
from tests.conftest import upload


# --------------------------------------------------------------------------
# 纯计算：中位数与合并
# --------------------------------------------------------------------------


def test_median_twice_basic_and_zero_counts():
    assert median_twice([]) is None
    # 奇数户：中位数就是中间值
    assert median_twice([0]) == 0
    assert median_twice([100, 0, 300]) == 200
    # 零收入与普通收入一起参与
    assert median_twice([0, 0, 100]) == 0
    # 偶数户：取中间两户平均，x.5 保留在 2 倍值里
    assert median_twice([0, 1]) == 1
    assert median_twice([0, 100, 300, 400]) == 400


def test_half_yuan_rounds_up():
    # 中位数 0.5 -> 向上取整 1
    entry = build_basis_entry("甲区", [0, 1], 1)
    assert entry.median_label == "0.5"
    assert entry.imputed_income == 1
    # 中位数 100.5 -> 101
    entry = build_basis_entry("乙区", [100, 101], 1)
    assert entry.imputed_income == 101
    # 整数中位数不额外进位
    entry = build_basis_entry("丙区", [10, 10, 20], 1)
    assert entry.imputed_income == 10


def test_build_rows_merges_actual_roster_and_pending():
    households = [
        {"id": "A1", "district": "甲", "income": 100},
        {"id": "A2", "district": "甲", "income": 0},
    ]
    roster = [
        {"id": "A1", "district": "甲"},  # 已有实报：只按实报出一行
        {"id": "A2", "district": "乙"},  # 名册区与实报区不同，仍按实报区
        {"id": "R1", "district": "甲"},  # 缺报，按甲区中位数估补（0 与 100 -> 50）
        {"id": "R2", "district": "乙"},  # 乙区无实报 -> 待补采
    ]
    basis = {
        "甲": build_basis_entry("甲", [0, 100], 7),
    }
    rows = build_rows(households, roster, basis)
    by_id = {r.id: r for r in rows}
    assert len(rows) == 4  # A1、A2 各一行；R1、R2 各一行；名册不额外重复 A1
    assert by_id["A1"].status == STATUS_ACTUAL
    assert (by_id["A1"].district, by_id["A1"].income) == ("甲", 100)
    assert by_id["A2"].status == STATUS_ACTUAL
    assert (by_id["A2"].district, by_id["A2"].income) == ("甲", 0)
    assert by_id["R1"].status == STATUS_IMPUTED
    assert (by_id["R1"].district, by_id["R1"].income) == ("甲", 50)
    assert by_id["R2"].status == STATUS_PENDING
    assert by_id["R2"].district == "乙"
    assert by_id["R2"].income is None


def test_actual_outside_roster_still_listed():
    rows = build_rows(
        [{"id": "X1", "district": "甲", "income": 5}],
        [{"id": "R1", "district": "甲"}],
        {"甲": build_basis_entry("甲", [5], 1)},
    )
    assert {r.id for r in rows} == {"X1", "R1"}
    assert all(r.district == "甲" for r in rows)


def test_rows_to_csv_marks_status_and_blank_pending():
    rows = build_rows(
        [{"id": "A1", "district": "甲", "income": 0}],
        [{"id": "R1", "district": "甲"}, {"id": "R2", "district": "乙"}],
        {"甲": build_basis_entry("甲", [0], 1)},
    )
    text = rows_to_csv(rows)
    lines = text.strip().splitlines()
    assert lines[0] == "户号,区,年收入,状态"
    assert "A1,甲,0,实报" in text
    assert "R1,甲,0,估补" in text
    assert "R2,乙,,待补采" in text


# --------------------------------------------------------------------------
# 解析名册
# --------------------------------------------------------------------------


def test_parse_roster_basic_and_headerless():
    from app.parsing import parse_roster_csv

    recs = parse_roster_csv("户号,区\nR1,甲区\nR2,乙区\n".encode())
    assert [(r.id, r.district) for r in recs] == [("R1", "甲区"), ("R2", "乙区")]

    recs = parse_roster_csv("R1,甲区\nR2,乙区\n".encode())
    assert len(recs) == 2


def test_parse_roster_rejects_duplicate_and_missing():
    from app.parsing import CsvValidationError, parse_roster_csv

    with pytest.raises(CsvValidationError) as ei:
        parse_roster_csv("户号,区\nR1,甲\nR1,乙\n".encode())
    assert "重复" in "\n".join(ei.value.issues)

    with pytest.raises(CsvValidationError) as ei:
        parse_roster_csv("户号,区\n,甲\nR2,\n".encode())
    joined = "\n".join(ei.value.issues)
    assert "户号为空" in joined and "区为空" in joined


def test_parse_roster_rejects_wrong_header():
    from app.parsing import CsvValidationError, parse_roster_csv

    with pytest.raises(CsvValidationError):
        parse_roster_csv("编号,颜色\n1,红\n".encode())


# --------------------------------------------------------------------------
# HTTP：名册、下载、选区
# --------------------------------------------------------------------------


BASE = """\
户号,区,年收入
A1,甲区,0
A2,甲区,100
A3,甲区,300
B1,乙区,50
C1,丙区,0
"""

ROSTER = """\
户号,区
R1,甲区
R2,乙区
R3,丙区
R4,丁区
A1,甲区
A2,乙区
"""


def _load(client, base=BASE):
    resp = upload(client, "/households/import", base)
    assert resp.status_code == 200


def _roster(client, text=ROSTER):
    resp = upload(client, "/roster/upload", text, field="file")
    assert resp.status_code == 200
    return resp


def test_roster_upload_and_download_all(client):
    _load(client)
    _roster(client)
    resp = client.get("/imputation/download.csv")
    assert resp.status_code == 200
    text = resp.get_data(as_text=True).lstrip("﻿")
    lines = text.strip().splitlines()
    assert lines[0] == "户号,区,年收入,状态"
    # 甲区实报 0,100,300 -> 中位数 100；R1 估补 100
    assert "R1,甲区,100,估补" in text
    # 乙区实报 50 -> R2 估补 50
    assert "R2,乙区,50,估补" in text
    # 丙区实报 0（零收入照算）-> R3 估补 0
    assert "R3,丙区,0,估补" in text
    # 丁区无实报 -> 收入留空
    assert "R4,丁区,,待补采" in text
    # 名册中已有实报的 A1/A2：不按名册区重复出一行
    assert text.count("A1,甲区,0,实报") == 1
    assert "A2,乙区" not in text  # 只按实报甲区
    assert "A2,甲区,100,实报" in text


def test_download_by_district_only_contains_that_district(client):
    _load(client)
    _roster(client)
    text = client.get("/imputation/download.csv?district=甲区").get_data(as_text=True)
    text = text.lstrip("﻿")
    assert "甲区" in text
    assert "乙区" not in text and "丙区" not in text and "丁区" not in text
    assert "R1,甲区,100,估补" in text


def test_download_multiple_districts(client):
    _load(client)
    _roster(client)
    text = client.get(
        "/imputation/download.csv?districts=乙区,丁区"
    ).get_data(as_text=True).lstrip("﻿")
    assert "乙区" in text and "丁区" in text
    assert "甲区" not in text and "丙区" not in text


def test_imputation_page_and_api(client):
    _load(client)
    _roster(client)
    page = client.get("/imputation").get_data(as_text=True)
    for token in ("补值底稿", "实报", "估补", "待补采", "R1", "R4", "甲区"):
        assert token in page
    # 选区看板
    page = client.get("/imputation?district=乙区").get_data(as_text=True)
    assert "乙区" in page and "R2" in page
    api = client.get("/api/imputation?district=乙区").get_json()
    assert {r["id"] for r in api["rows"]} == {"B1", "R2"}

    payload = client.get("/api/imputation?district=甲区").get_json()
    assert payload["ok"] is True
    assert payload["district"] == "甲区"
    assert payload["counts"]["total"] == 4  # A1,A2,A3 实报 + R1 估补
    statuses = {r["id"]: r["status"] for r in payload["rows"]}
    assert statuses == {"A1": "实报", "A2": "实报", "A3": "实报", "R1": "估补"}


def test_basis_download_shows_snapshot(client):
    _load(client)
    _roster(client)
    text = client.get("/imputation/basis.csv").get_data(as_text=True).lstrip("﻿")
    assert text.startswith("区,实报户数,实报收入中位数,估补取值,依据版本")
    assert "甲区,3,100,100" in text
    assert "乙区,1,50,50" in text
    assert "丙区,1,0,0" in text
    assert "丁区" not in text  # 丁区无实报，没有依据


# --------------------------------------------------------------------------
# 同一提交快照：下载不得从实报明细现算
# --------------------------------------------------------------------------


def test_download_uses_committed_basis_not_live_median(app, client):
    _load(client)
    _roster(client)
    db_path = app.config["DB_PATH"]
    # 直接改实报明细但不动已提交依据，模拟“下载时若现算就会变”的情形。
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE households SET income = 1000 WHERE id = 'A2'")
        conn.commit()

    text = client.get("/imputation/download.csv?district=甲区").get_data(as_text=True)
    assert "R1,甲区,100,估补" in text  # 仍用提交时的中位数 100，而非现算的 300

    # 依据下载同样来自快照
    basis = client.get("/imputation/basis.csv").get_data(as_text=True)
    assert "甲区,3,100,100" in basis


def test_download_is_single_committed_state(client, monkeypatch):
    """实报、名册、依据均来自同一连接/同一读事务。"""
    _load(client)
    _roster(client)
    seen = {}
    real = services.build_imputation_workbook

    def spy(households, roster, basis, seq=0):
        seen["households"] = len(households)
        seen["roster"] = len(roster)
        seen["basis"] = sorted(basis)
        return real(households, roster, basis, seq)

    monkeypatch.setattr(services, "build_imputation_workbook", spy)
    client.get("/imputation/download.csv")
    assert seen == {"households": 5, "roster": 6, "basis": ["丙区", "乙区", "甲区"]}


# --------------------------------------------------------------------------
# 勘误只重算受影响区；换区含迁出、迁入
# --------------------------------------------------------------------------


def _basis_versions(app):
    with sqlite3.connect(app.config["DB_PATH"]) as conn:
        rows = conn.execute(
            "SELECT district, median_twice, updated_seq FROM imputation_basis"
        ).fetchall()
    return {d: (m, s) for d, m, s in rows}


def test_errata_recomputes_only_affected_district(app, client):
    _load(client)
    _roster(client)
    before = _basis_versions(app)
    # 只改甲区 A2 的收入：甲区依据重算，乙/丙区版本不变
    resp = upload(client, "/errata/upload", "户号,区,年收入\nA2,甲区,200\n")
    assert resp.status_code == 200
    after = _basis_versions(app)
    assert after["甲区"] != before["甲区"]
    assert after["甲区"][0] != before["甲区"][0]
    assert after["乙区"] == before["乙区"]
    assert after["丙区"] == before["丙区"]

    text = client.get("/imputation/download.csv?district=甲区").get_data(as_text=True)
    # 甲区实报 0,200,300 -> 中位数 200
    assert "R1,甲区,200,估补" in text


def test_errata_district_move_recomputes_origin_and_destination(app, client):
    _load(client)
    _roster(client)
    before = _basis_versions(app)
    # A1 从甲区搬到乙区：甲（迁出）与乙（迁入）两区都要重算
    resp = upload(client, "/errata/upload", "户号,区,年收入\nA1,乙区,\n")
    assert resp.status_code == 200
    after = _basis_versions(app)
    assert after["甲区"] != before["甲区"]
    assert after["乙区"] != before["乙区"]
    assert after["丙区"] == before["丙区"]

    # 甲区剩 100,300 -> 中位数 200；乙区 0,50 -> 中位数 25
    text = client.get("/imputation/download.csv").get_data(as_text=True)
    assert "R1,甲区,200,估补" in text
    assert "R2,乙区,25,估补" in text
    assert "A1,乙区,0,实报" in text


def test_move_empties_origin_district_makes_pending(app, client):
    _load(client)
    _roster(client)
    # 把丙区唯一实报户 C1 搬走：丙区没有实报 -> R3 变待补采
    upload(client, "/errata/upload", "户号,区,年收入\nC1,甲区,0\n")
    text = client.get("/imputation/download.csv?district=丙区").get_data(as_text=True)
    assert "R3,丙区,,待补采" in text


# --------------------------------------------------------------------------
# 整表重导沿用名册、按新底表估补
# --------------------------------------------------------------------------


def test_reimport_keeps_roster_and_rebuilds_basis(client):
    _load(client)
    _roster(client)
    new_base = """户号,区,年收入
A1,甲区,400
A2,甲区,500
A3,甲区,600
B1,乙区,10
"""
    resp = upload(client, "/households/import", new_base)
    assert resp.status_code == 200
    # 名册沿用
    roster = client.get("/roster/download.csv").get_data(as_text=True).lstrip("﻿")
    assert "R1,甲区" in roster and "R4,丁区" in roster
    # 甲区新中位数 500；乙区 10；丙区已无实报 -> 待补采
    text = client.get("/imputation/download.csv").get_data(as_text=True)
    assert "R1,甲区,500,估补" in text
    assert "R2,乙区,10,估补" in text
    assert "R3,丙区,,待补采" in text
    # C1 已不在新底表，不再作为实报出现
    assert "C1," not in text


def test_reimport_failure_keeps_roster_and_basis(client, app):
    _load(client)
    _roster(client)
    before_basis = _basis_versions(app)
    bad = "户号,区,年收入\nA1,甲区,10000001\n"
    upload(client, "/households/import", bad)
    roster = client.get("/roster/download.csv").get_data(as_text=True)
    assert "R1,甲区" in roster
    text = client.get("/imputation/download.csv").get_data(as_text=True)
    assert "R1,甲区,100,估补" in text
    assert _basis_versions(app) == before_basis


def test_roster_failure_keeps_old_roster(client):
    _load(client)
    _roster(client)
    bad = "户号,区\nR9,甲区\nR9,乙区\n"
    resp = upload(client, "/roster/upload", bad)
    assert resp.status_code == 200
    assert "重复" in resp.get_data(as_text=True)
    roster = client.get("/roster/download.csv").get_data(as_text=True)
    assert "R1,甲区" in roster and "R9" not in roster
    text = client.get("/imputation/download.csv").get_data(as_text=True)
    assert "R1,甲区,100,估补" in text


def test_errata_failure_keeps_supply_and_basis(app, client):
    _load(client)
    _roster(client)
    before_basis = _basis_versions(app)
    before_text = client.get("/imputation/download.csv").get_data(as_text=True)
    # 一行合法、一行未知户号 -> 整批退回
    upload(client, "/errata/upload", "户号,区,年收入\nA2,甲区,999\nNOPE,甲区,1\n")
    after_text = client.get("/imputation/download.csv").get_data(as_text=True)
    assert after_text == before_text
    assert _basis_versions(app) == before_basis


def test_roster_write_failure_rolls_back(app, client, monkeypatch):
    _load(client)
    _roster(client)
    before_roster = client.get("/roster/download.csv").get_data(as_text=True)
    before_text = client.get("/imputation/download.csv").get_data(as_text=True)

    from app.parsing import RosterRecord

    monkeypatch.setattr(
        services,
        "parse_roster_csv",
        lambda raw: [RosterRecord(id="X", district="甲区")],
    )

    with sqlite3.connect(app.config["DB_PATH"]) as conn:
        conn.execute(
            "CREATE TRIGGER roster_fail BEFORE INSERT ON roster "
            "BEGIN SELECT RAISE(ABORT, 'boom'); END"
        )
        conn.commit()
    try:
        resp = client.post(
            "/api/roster",
            data="anything".encode(),
            headers={"Content-Type": "text/csv"},
        )
        assert resp.status_code == 500
    finally:
        with sqlite3.connect(app.config["DB_PATH"]) as conn:
            conn.execute("DROP TRIGGER roster_fail")
            conn.commit()

    assert client.get("/roster/download.csv").get_data(as_text=True) == before_roster
    assert client.get("/imputation/download.csv").get_data(as_text=True) == before_text


# --------------------------------------------------------------------------
# 已有底表可直接使用（无需重导）
# --------------------------------------------------------------------------


def test_existing_households_without_basis_are_migrated_on_startup(tmp_path):
    from app import create_app
    from app.db import init_db

    db_path = str(tmp_path / "old.db")
    init_db(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.executemany(
            "INSERT INTO households (id, district, income) VALUES (?, ?, ?)",
            [("O1", "甲区", 10), ("O2", "甲区", 20), ("O3", "乙区", 30)],
        )
        conn.commit()

    app = create_app(db_path)
    client = app.test_client()
    # 未重导底表，直接上传名册即可出底稿
    upload(client, "/roster/upload", "户号,区\nR1,甲区\nR2,乙区\nR3,丙区\n")
    text = client.get("/imputation/download.csv").get_data(as_text=True)
    assert "O1,甲区,10,实报" in text
    assert "R1,甲区,15,估补" in text
    assert "R2,乙区,30,估补" in text
    assert "R3,丙区,,待补采" in text


def test_empty_database_imputation_page_is_empty(client):
    page = client.get("/imputation").get_data(as_text=True)
    assert "暂无底稿行" in page


def test_status_counts_total(client):
    _load(client)
    _roster(client)
    payload = client.get("/api/imputation").get_json()
    counts = payload["counts"]
    assert counts["total"] == counts["actual"] + counts["imputed"] + counts["pending"]
    assert counts["pending"] == 1


def test_basis_csv_helper():
    entries = [
        build_basis_entry("甲", [0, 10], 5),
        build_basis_entry("乙", [7], 5),
    ]
    text = basis_to_csv(entries)
    assert "甲,2,5,5,5" in text
    assert "乙,1,7,7,5" in text
