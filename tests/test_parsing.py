# -*- coding: utf-8 -*-
import pytest

from app.parsing import (
    CsvValidationError,
    parse_household_csv,
    parse_income,
)


def test_parse_basic_headers():
    text = "户号,区,年收入\nH1,东城区,120000\nH2,西城区,0\n"
    recs = parse_household_csv(text.encode("utf-8"))
    assert [(r.id, r.district, r.income) for r in recs] == [
        ("H1", "东城区", 120000),
        ("H2", "西城区", 0),
    ]


def test_parse_utf8_bom_and_reordered_english_headers():
    text = "income,id,district\n100,HH-9,B区\n"
    recs = parse_household_csv("﻿".encode("utf-8") + text.encode("utf-8"))
    assert recs[0].id == "HH-9"
    assert recs[0].income == 100
    assert recs[0].district == "B区"


def test_parse_gb18030_encoding():
    text = "户号,区,年收入\nH1,朝阳区,8888\n"
    recs = parse_household_csv(text.encode("gb18030"))
    assert recs[0].district == "朝阳区"
    assert recs[0].income == 8888


def test_headerless_csv():
    recs = parse_household_csv("H1,甲区,100\nH2,乙区,200\n".encode())
    assert len(recs) == 2
    assert recs[1].income == 200


def test_duplicate_ids_rejected_with_line_info():
    text = "户号,区,年收入\nH1,A,100\nH2,A,200\nH1,B,300\n"
    with pytest.raises(CsvValidationError) as ei:
        parse_household_csv(text.encode())
    joined = "\n".join(ei.value.issues)
    assert "重复" in joined
    assert "H1" in joined


def test_empty_id_and_district_rejected():
    text = "户号,区,年收入\n,A,100\nH2,,200\n"
    with pytest.raises(CsvValidationError) as ei:
        parse_household_csv(text.encode())
    assert any("户号为空" in x for x in ei.value.issues)
    assert any("区为空" in x for x in ei.value.issues)


@pytest.mark.parametrize(
    "raw",
    ["-1", "10000001", "12.5", "abc", "", "1e400"],
)
def test_bad_incomes_rejected(raw):
    text = f"户号,区,年收入\nH1,A,{raw}\n"
    with pytest.raises(CsvValidationError):
        parse_household_csv(text.encode())


def test_income_lenient_formats():
    assert parse_income("1,200,000") == 1_200_000
    assert parse_income("￥50000") == 50000
    assert parse_income("88000元") == 88000
    assert parse_income("120000.0") == 120000
    assert parse_income("  777 ") == 777


def test_boundary_incomes_accepted():
    text = "户号,区,年收入\nL,A,0\nU,A,10000000\n"
    recs = parse_household_csv(text.encode())
    assert [r.income for r in recs] == [0, 10_000_000]


def test_unrecognized_header_rejected():
    text = "编号,颜色,重量\n1,红,10\n"
    with pytest.raises(CsvValidationError) as ei:
        parse_household_csv(text.encode())
    assert any("表头" in x for x in ei.value.issues)


def test_empty_file_rejected():
    with pytest.raises(CsvValidationError):
        parse_household_csv(b"")
    with pytest.raises(CsvValidationError):
        parse_household_csv(b"\n\n\n")


def test_loose_chinese_headers():
    text = "住户ID,所在区县,家庭年收入(元)\nH1,朝阳区,120000\n"
    recs = parse_household_csv(text.encode())
    assert (recs[0].id, recs[0].district, recs[0].income) == ("H1", "朝阳区", 120000)


def test_tab_delimited():
    text = "户号\t区\t年收入\nH1\t甲区\t100\nH2\t乙区\t200\n"
    recs = parse_household_csv(text.encode())
    assert len(recs) == 2 and recs[1].district == "乙区"
