# -*- coding: utf-8 -*-
"""HTTP 层关键流程与原子性测试。"""

import io
import re

from tests.conftest import BASE_CSV, upload

import pytest


# --------------------------------------------------------------------------
# 空状态 / 页面
# --------------------------------------------------------------------------


def test_empty_page_shows_no_data(client):
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "无数据" in body
    assert 'id="gini-value"' in body
    stats = client.get("/api/stats").get_json()
    assert stats["status"] == "no_data"
    assert stats["gini"] is None


def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "ok"


@pytest.mark.parametrize("path", ["/result", "/results", "/gini", "/stats"])
def test_page_aliases(client, path):
    assert client.get(path).status_code == 200


def test_post_api_households_alias(client):
    resp = client.post(
        "/api/households",
        data="户号,区,年收入\nP1,A,1\nP2,B,2\n".encode(),
        headers={"Content-Type": "text/csv"},
    )
    assert resp.status_code == 200
    assert resp.get_json()["stats"]["count"] == 2


# --------------------------------------------------------------------------
# 导入与结果
# --------------------------------------------------------------------------


def test_import_valid_csv_shows_expected_gini(loaded_client):
    stats = loaded_client.get("/api/stats").get_json()
    assert stats["status"] == "ok"
    assert stats["count"] == 3
    # 0,100,100 -> G=1/3，同区=1/6，跨区=1/6
    assert stats["gini"] == pytest.approx(1 / 3, abs=1e-12)
    assert stats["same_district_contribution"] == pytest.approx(1 / 6, abs=1e-12)
    assert stats["cross_district_contribution"] == pytest.approx(1 / 6, abs=1e-12)

    page = loaded_client.get("/").get_data(as_text=True)
    assert "0.333333" in page
    assert "H1" in page and "甲区" in page


def test_api_import_raw_body(app):
    c = app.test_client()
    resp = c.post(
        "/api/import",
        data="id,district,income\nX1,A,5000\nX2,B,7000\n".encode(),
        headers={"Content-Type": "text/csv"},
    )
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["ok"] is True
    assert payload["stats"]["count"] == 2


def test_duplicate_ids_rejected_and_state_unchanged(loaded_client):
    before = loaded_client.get("/api/stats").get_json()
    bad = "户号,区,年收入\nH9,甲区,10\nH9,乙区,20\n"
    resp = upload(loaded_client, "/households/import", bad)
    assert resp.status_code == 200
    assert "重复" in resp.get_data(as_text=True)
    after = loaded_client.get("/api/stats").get_json()
    # 整表导入失败 -> 旧底表仍在
    assert after["count"] == before["count"] == 3
    assert after["gini"] == before["gini"]


def test_invalid_income_rejected_json_api(client):
    resp = client.post(
        "/api/import",
        data="户号,区,年收入\nH1,A,-5\n".encode(),
        headers={"Content-Type": "text/csv"},
    )
    assert resp.status_code == 400
    payload = resp.get_json()
    assert payload["ok"] is False
    assert any("范围" in x or "整数" in x for x in payload["issues"])
    assert client.get("/api/stats").get_json()["status"] == "no_data"


def test_failed_reimport_preserves_previous_table(loaded_client):
    bad = "户号,区,年收入\nH1,甲区,10000001\n"
    upload(loaded_client, "/households/import", bad)
    rows = loaded_client.get("/api/households").get_json()["households"]
    assert {r["id"] for r in rows} == {"H1", "H2", "H3"}


# --------------------------------------------------------------------------
# 勘误
# --------------------------------------------------------------------------


def test_errata_income_change_updates_results(loaded_client):
    before = loaded_client.get("/api/stats").get_json()
    err = "户号,区,年收入\nH1,甲区,50\n"  # 0 -> 50
    resp = upload(loaded_client, "/errata/upload", err)
    assert resp.status_code == 200
    assert "勘误整批应用成功" in resp.get_data(as_text=True)
    after = loaded_client.get("/api/stats").get_json()
    assert after["gini"] != before["gini"]
    hh = {r["id"]: r for r in loaded_client.get("/api/households").get_json()["households"]}
    assert hh["H1"]["income"] == 50


def test_errata_district_only_keeps_gini_changes_split(loaded_client):
    before = loaded_client.get("/api/stats").get_json()
    # H2(100) 甲 -> 乙：甲只剩 H1=0，乙为 H3,H2 两个 100
    err = "户号,区,年收入\nH2,乙区,100\n"
    resp = upload(loaded_client, "/errata/upload", err)
    assert resp.status_code == 200
    after = resp.get_json() if False else loaded_client.get("/api/stats").get_json()

    assert after["gini"] == pytest.approx(before["gini"], abs=1e-15)
    assert after["same_district_contribution"] == pytest.approx(0.0, abs=1e-12)
    assert after["cross_district_contribution"] == pytest.approx(1 / 3, abs=1e-12)

    page = loaded_client.get("/").get_data(as_text=True)
    match = re.search(r'<tr data-id="H2">.*?</tr>', page, flags=re.S)
    assert match is not None
    assert "乙区" in match.group(0)


def test_errata_unknown_id_rejected_atomically(loaded_client):
    before = loaded_client.get("/api/stats").get_json()
    # 一行合法改动 H1，一行未知户号 H404：整批都不得生效
    err = "户号,区,年收入\nH1,甲区,999\nH404,丁区,12345\n"
    resp = upload(loaded_client, "/errata/upload", err)
    body = resp.get_data(as_text=True)
    assert "整批退回" in body
    assert "H404" in body

    hh = {r["id"]: r for r in loaded_client.get("/api/households").get_json()["households"]}
    assert hh["H1"]["income"] == 0  # 未被部分更新
    after = loaded_client.get("/api/stats").get_json()
    assert after["gini"] == before["gini"]


def test_errata_duplicate_ids_rejected(loaded_client):
    before = loaded_client.get("/api/stats").get_json()
    err = "户号,区,年收入\nH1,甲区,1\nH1,甲区,2\n"
    upload(loaded_client, "/errata/upload", err)
    hh = {r["id"]: r for r in loaded_client.get("/api/households").get_json()["households"]}
    assert hh["H1"]["income"] == 0
    after = loaded_client.get("/api/stats").get_json()
    assert after["gini"] == before["gini"]


def test_errata_before_import_gives_clear_error(client):
    err = "户号,区,年收入\nH1,甲区,1\n"
    resp = upload(client, "/errata/upload", err)
    assert resp.status_code == 200
    assert "不存在" in resp.get_data(as_text=True)
    assert client.get("/api/stats").get_json()["status"] == "no_data"


def test_all_zero_sample_shows_zero_items(client):
    csv = "户号,区,年收入\nA1,甲,0\nA2,甲,0\nB1,乙,0\n"
    upload(client, "/households/import", csv)
    stats = client.get("/api/stats").get_json()
    assert stats["status"] == "all_zero"
    assert stats["gini"] == 0
    assert stats["same_district_contribution"] == 0
    assert stats["cross_district_contribution"] == 0
    page = client.get("/").get_data(as_text=True)
    assert "收入全为零" in page


# --------------------------------------------------------------------------
# 样例按钮
# --------------------------------------------------------------------------


def test_income_example_changes_gini(loaded_client):
    before = loaded_client.get("/api/stats").get_json()
    resp = loaded_client.post("/examples/apply", data={"kind": "income"})
    assert resp.status_code == 200
    after = loaded_client.get("/api/stats").get_json()
    assert after["gini"] != pytest.approx(before["gini"])
    assert "改收入" in resp.get_data(as_text=True)


def test_district_example_keeps_gini_and_recomputes_split(app):
    c = app.test_client()
    # 用一个换区必然改变拆分的非对称样本
    upload(c, "/households/import",
           "户号,区,年收入\nH1,A,0\nH2,A,100\nH3,B,100\n")
    before = c.get("/api/stats").get_json()
    resp = c.post("/examples/apply", data={"kind": "district"})
    assert resp.status_code == 200
    after = c.get("/api/stats").get_json()
    assert after["gini"] == pytest.approx(before["gini"], abs=1e-15)
    assert (
        after["same_district_contribution"]
        != pytest.approx(before["same_district_contribution"], abs=1e-12)
        or after["cross_district_contribution"]
        != pytest.approx(before["cross_district_contribution"], abs=1e-12)
    )


def test_example_on_empty_db_seeds_demo(client):
    assert client.get("/api/stats").get_json()["status"] == "no_data"
    resp = client.post("/examples/apply", data={"kind": "income"})
    assert resp.status_code == 200
    stats = client.get("/api/stats").get_json()
    assert stats["count"] == 6  # 先载入演示底表并应用 1 行勘误，户数仍为 6
    assert "演示底表" in resp.get_data(as_text=True)


def test_example_download_matches_current_ids(loaded_client):
    resp = loaded_client.get("/examples/income.csv")
    assert resp.status_code == 200
    text = resp.get_data(as_text=True).lstrip("﻿")
    assert text.startswith("户号,区,年收入")
    # 最高收入户是 H2/H3(100)，按 id 升序取 H2
    assert "H2" in text


# --------------------------------------------------------------------------
# 写入失败回滚
# --------------------------------------------------------------------------


def test_write_failure_rolls_back_import(app, client, monkeypatch):
    upload(client, "/households/import", BASE_CSV)
    before = client.get("/api/stats").get_json()

    # 让“解析”绕过业务校验，返回一条违反 SQLite CHECK 约束的记录，
    # 以制造真实的写入失败，验证 DELETE+INSERT 事务整体回滚。
    import app.services as services
    from app.parsing import HouseholdRecord

    monkeypatch.setattr(
        services,
        "parse_household_csv",
        lambda raw: [HouseholdRecord(id="BAD", district="X", income=10**12)],
    )

    resp = client.post(
        "/api/import",
        data="anything".encode(),
        headers={"Content-Type": "text/csv"},
    )
    assert resp.status_code == 500
    assert resp.get_json()["ok"] is False

    after = client.get("/api/stats").get_json()
    assert after["count"] == before["count"] == 3
    assert after["gini"] == before["gini"]
    rows = client.get("/api/households").get_json()["households"]
    assert all(r["id"] != "BAD" for r in rows)


# --------------------------------------------------------------------------
# 别名 / 分发
# --------------------------------------------------------------------------


def test_root_post_dispatch_errata(loaded_client):
    resp = loaded_client.post(
        "/",
        data={
            "form_type": "errata",
            "file": (io.BytesIO("户号,区,年收入\nH1,甲区,77\n".encode()), "e.csv"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    hh = {r["id"]: r for r in loaded_client.get("/api/households").get_json()["households"]}
    assert len(hh) == 3
    assert hh["H1"]["income"] == 77


def test_errata_json_api(loaded_client):
    resp = loaded_client.post(
        "/api/errata",
        data="户号,区,年收入\nH3,乙区,123\n".encode(),
        headers={"Content-Type": "text/csv"},
    )
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["ok"] is True
    assert payload["stats"]["count"] == 3
    assert "H3,乙区,123" in payload["applied_errata_csv"]


def test_errata_blank_income_means_keep_old_value(loaded_client):
    before = loaded_client.get("/api/stats").get_json()
    # 只改区，年收入留空 -> 收入沿用 100，基尼必须不变
    err = "户号,区,年收入\nH2,乙区,\n"
    resp = upload(loaded_client, "/errata/upload", err)
    assert resp.status_code == 200
    assert "校验未通过" not in resp.get_data(as_text=True)
    hh = {r["id"]: r for r in loaded_client.get("/api/households").get_json()["households"]}
    assert hh["H2"]["district"] == "乙区"
    assert hh["H2"]["income"] == 100
    after = loaded_client.get("/api/stats").get_json()
    assert after["gini"] == pytest.approx(before["gini"], abs=1e-15)
    assert after["same_district_contribution"] == pytest.approx(0.0, abs=1e-12)


def test_errata_two_columns_only(loaded_client):
    # 只有 户号,年收入 两列：只改收入，区不变
    err = "户号,年收入\nH1,77\n"
    resp = upload(loaded_client, "/errata/upload", err)
    assert resp.status_code == 200
    hh = {r["id"]: r for r in loaded_client.get("/api/households").get_json()["households"]}
    assert hh["H1"]["income"] == 77
    assert hh["H1"]["district"] == "甲区"


def test_errata_blank_both_fields_rejected(loaded_client):
    err = "户号,区,年收入\nH1,,\n"
    resp = upload(loaded_client, "/errata/upload", err)
    assert "没有任何更正内容" in resp.get_data(as_text=True)
    hh = {r["id"]: r for r in loaded_client.get("/api/households").get_json()["households"]}
    assert hh["H1"]["income"] == 0
