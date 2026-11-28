"""住户 / 勘误 CSV 的解析与整批校验。

规则：
* 三列：户号、区、年收入（列名支持常见中英文别名，列序可识别）；
* 户号在同一份表内不得重复；
* 户号、区非空；
* 年收入为 0～10,000,000 的整数元（容忍千分位、￥、末尾“元”、Excel 的 "12.0"）；
* 任何一行有问题都收集起来并抛出 CsvValidationError，调用方不得写入底表，
  从而保证“整批退回”。
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import List, Optional

from .stats import INCOME_MAX, INCOME_MIN

MAX_ISSUES = 50


class CsvValidationError(ValueError):
    """整份文件未通过校验；issues 为逐行/汇总错误说明。"""

    def __init__(self, message: str, issues: Optional[List[str]] = None):
        super().__init__(message)
        self.message = message
        self.issues = issues or [message]


@dataclass(frozen=True)
class HouseholdRecord:
    id: str
    # partial（勘误）模式下，None 表示该字段留空、沿用底表原值。
    district: Optional[str] = None
    income: Optional[int] = None


@dataclass(frozen=True)
class RosterRecord:
    """缺报名册的一行：只有户号与区，没有收入。"""

    id: str
    district: str


def decode_csv_bytes(raw) -> str:
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    if isinstance(raw, bytearray):
        raw = bytes(raw)
    # 中文环境下 Excel 常导出 GB18030/GBK；先试带 BOM 的 UTF-8。
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def _norm_header(cell: str) -> str:
    return re.sub(r"[\s_\-（）()\[\]【】:：./\\、*]+", "", str(cell).strip().lower())


_ID_ALIASES = {
    "户号", "住户号", "户编号", "住户编号", "家庭户号", "编号", "住户id", "家庭id",
    "id", "householdid", "hhid", "householdno", "houseno", "code", "hhcode",
}
_DISTRICT_ALIASES = {
    "区", "区县", "区域", "行政区", "所在区", "辖区", "地区", "所属区", "所在区县",
    "区县长", "district", "area", "region", "county",
}
_INCOME_ALIASES = {
    "年收入", "家庭年收入", "全年收入", "年收入元", "家庭年收入元", "全年收入元",
    "收入", "income", "annualincome", "yearlyincome", "annualrevenue",
}


def _match_header(header: List[str]) -> Optional[dict]:
    """识别 户号/区/年收入 列：先精确别名，再做宽松子串匹配。"""
    mapping: dict = {}
    normalized = [_norm_header(c) for c in header]

    # 第一轮：精确别名
    for idx, name in enumerate(normalized):
        if not name:
            continue
        if "id" not in mapping and name in _ID_ALIASES:
            mapping["id"] = idx
        elif "district" not in mapping and name in _DISTRICT_ALIASES:
            mapping["district"] = idx
        elif "income" not in mapping and name in _INCOME_ALIASES:
            mapping["income"] = idx

    # 第二轮：宽松规则，只补尚未识别的角色、且不与已识别列冲突
    used = set(mapping.values())
    for idx, name in enumerate(normalized):
        if not name or idx in used:
            continue
        if "id" not in mapping and (
            "户号" in name or "编号" in name or name == "id"
            or name.endswith("id") or "household" in name
        ):
            mapping["id"] = idx
            used.add(idx)
        elif "district" not in mapping and (
            "district" in name or "region" in name or "area" in name
            or ("区" in name) or "县" in name
        ):
            mapping["district"] = idx
            used.add(idx)
        elif "income" not in mapping and ("收入" in name or "income" in name or "revenue" in name):
            mapping["income"] = idx
            used.add(idx)

    if not mapping:
        return None
    return mapping


def _detect_delimiter(text: str) -> str:
    first_line = ""
    for line in text.splitlines():
        if line.strip():
            first_line = line
            break
    if not first_line:
        return ","
    candidates = [",", "\t", ";", "|"]
    best = max(candidates, key=lambda d: first_line.count(d))
    return best if first_line.count(best) > 0 else ","


def parse_income(value) -> int:
    """把单元格解析为整数元；无法解析或不是整数时抛 ValueError。"""
    if value is None:
        raise ValueError("年收入为空")
    s = str(value).strip()
    if not s:
        raise ValueError("年收入为空")
    s = s.replace(",", "").replace("，", "").replace(" ", "").replace("　", "")
    s = s.lstrip("¥￥$")
    if s.endswith("元"):
        s = s[:-1].strip()
    if re.fullmatch(r"[+-]?\d+", s):
        return int(s)
    # 容忍 "120000.0" 这类整数值浮点写法，但拒绝 12.5。
    try:
        d = Decimal(s)
    except (InvalidOperation, ValueError):
        raise ValueError(f"年收入“{value}”不是整数")
    if not d.is_finite() or d != d.to_integral_value():
        raise ValueError(f"年收入“{value}”不是整数元")
    return int(d)


def _looks_like_data_row(row: List[str]) -> bool:
    if len(row) < 3:
        return False
    if not row[0].strip() or not row[1].strip():
        return False
    try:
        parse_income(row[2])
    except ValueError:
        return False
    return True


def parse_household_csv(raw, *, partial: bool = False) -> List[HouseholdRecord]:
    """解析并整批校验，返回记录列表；不做任何数据库写入。

    partial=False（底表导入）：必须有 户号/区/年收入 三列且每行完整。
    partial=True（勘误）：必须有户号列；区或年收入至少有一列；
        行内留空的字段记为 None，合并时沿用底表原值。
    """
    text = decode_csv_bytes(raw)
    if not text.strip():
        raise CsvValidationError("CSV 文件为空", ["文件为空：请上传包含 户号,区,年收入 三列的 CSV"])

    delimiter = _detect_delimiter(text)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        first_row = next(reader)
    except StopIteration:
        raise CsvValidationError("CSV 文件为空", ["文件为空：没有任何内容"])

    header_mapping = _match_header(first_row)
    mapping: Optional[dict] = None
    pending_first_data = False

    if header_mapping is not None and "id" in header_mapping:
        if partial:
            if not ("district" in header_mapping or "income" in header_mapping):
                raise CsvValidationError(
                    "勘误表缺少更正列",
                    ["勘误表除“户号”外，至少还要包含“区”或“年收入”中的一列。"],
                )
            mapping = header_mapping
        elif all(k in header_mapping for k in ("id", "district", "income")):
            mapping = header_mapping

    if mapping is None:
        # 可能是无表头文件：首行本身就是数据，按 户号,区,年收入 固定顺序。
        if _looks_like_data_row(first_row):
            mapping = {"id": 0, "district": 1, "income": 2}
            pending_first_data = True
        else:
            raise CsvValidationError(
                "无法识别 CSV 表头",
                [
                    "无法识别表头：需包含“户号”“区”“年收入”三列（顺序可不同），"
                    "或使用 户号,区,年收入 顺序的无表头文件。",
                    f"读到的首行：{', '.join(c.strip() for c in first_row)[:200]}",
                ],
            )

    records: List[HouseholdRecord] = []
    seen: dict = {}
    issues: List[str] = []

    def handle_row(line_no: int, row: List[str]):
        # 完全空行跳过（不计为错误）。
        if not row or all(not str(c).strip() for c in row):
            return

        def cell(key: str) -> str:
            idx = mapping.get(key)
            if idx is None or idx >= len(row):
                return ""
            return row[idx]

        hid = cell("id").strip()
        district_raw = cell("district")
        district = district_raw.strip() or None
        income_raw = cell("income")
        income_blank = not str(income_raw).strip()

        row_errors: List[str] = []
        if not hid:
            row_errors.append("户号为空")

        if not partial:
            if district is None:
                row_errors.append("区为空")
            if income_blank:
                row_errors.append("年收入为空")

        income: Optional[int] = None
        if not income_blank:
            try:
                income = parse_income(income_raw)
                if income < INCOME_MIN or income > INCOME_MAX:
                    row_errors.append(
                        f"年收入 {income} 超出允许范围 "
                        f"{INCOME_MIN}～{INCOME_MAX:,} 元"
                    )
            except ValueError as exc:
                row_errors.append(str(exc))

        if partial and hid and district is None and income is None:
            row_errors.append("区与年收入均为空，没有任何更正内容（如需保持不变可照抄原值）")

        if hid and hid in seen:
            row_errors.append(
                f"户号“{hid}”在本表中重复（首次出现于第 {seen[hid]} 行）"
            )
        elif hid:
            seen[hid] = line_no

        if row_errors:
            for err in row_errors:
                issues.append(f"第 {line_no} 行：{err}")
        else:
            records.append(
                HouseholdRecord(id=hid, district=district, income=income)
            )

    if pending_first_data:
        handle_row(1, first_row)

    for row in reader:
        handle_row(reader.line_num, row)
        if len(issues) >= MAX_ISSUES:
            issues.append(f"错误过多，仅显示前 {MAX_ISSUES} 条……")
            break

    if not records and not issues:
        issues.append("文件只有表头，没有任何住户数据行")

    if issues:
        raise CsvValidationError(
            f"CSV 校验未通过（{len(issues)} 个问题），整批退回，未写入底表",
            issues,
        )

    return records


def records_to_csv(records: List[HouseholdRecord]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["户号", "区", "年收入"])
    for r in records:
        writer.writerow([r.id, r.district, r.income])
    return buf.getvalue()


def _is_header_cell(cell: str) -> bool:
    """首行单元格是否像一个列名（命中任一已知别名即视为表头行）。"""
    name = _norm_header(cell)
    if not name:
        return False
    return (
        name in _ID_ALIASES
        or name in _DISTRICT_ALIASES
        or name in _INCOME_ALIASES
    )


def _looks_like_header_row(row: List[str]) -> bool:
    return any(_is_header_cell(c) for c in row)


def parse_roster_csv(raw) -> List[RosterRecord]:
    """解析缺报名册 CSV（户号、区；户号表内不得重复）。

    名册只决定“谁缺报、属于哪个区”，不含收入；多余的列忽略。
    与底表解析一样，整份文件先校验，任何一行有问题都整批退回。
    """
    text = decode_csv_bytes(raw)
    if not text.strip():
        raise CsvValidationError(
            "名册 CSV 文件为空",
            ["文件为空：请上传包含 户号,区 两列的名册 CSV"],
        )

    delimiter = _detect_delimiter(text)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        first_row = next(reader)
    except StopIteration:
        raise CsvValidationError("名册 CSV 文件为空", ["文件为空：没有任何内容"])

    header_mapping = _match_header(first_row)
    mapping: Optional[dict] = None
    pending_first_data = False

    if header_mapping is not None and "id" in header_mapping and "district" in header_mapping:
        mapping = header_mapping
    elif _looks_like_header_row(first_row):
        # 首行含有可识别的列名，但不是“户号 + 区”：
        # 例如只有“户号,颜色”或“编号,区,年收入”，报“表头不完整”。
        raise CsvValidationError(
            "名册表头不完整",
            [
                "名册表头需同时包含“户号”和“区”两个列名。",
                f"读到的首行：{', '.join(c.strip() for c in first_row)[:200]}",
            ],
        )

    if mapping is None:
        # 无表头：按 户号,区 固定顺序识别；首行就是数据。
        if (
            len(first_row) >= 2
            and str(first_row[0]).strip()
            and str(first_row[1]).strip()
        ):
            mapping = {"id": 0, "district": 1}
            pending_first_data = True
        else:
            raise CsvValidationError(
                "无法识别名册表头",
                [
                    "无法识别表头：需包含“户号”“区”两列（顺序可不同），"
                    "或使用 户号,区 顺序的无表头文件。",
                    f"读到的首行：{', '.join(c.strip() for c in first_row)[:200]}",
                ],
            )

    records: List[RosterRecord] = []
    seen: dict = {}
    issues: List[str] = []

    def handle_row(line_no: int, row: List[str]):
        if not row or all(not str(c).strip() for c in row):
            return

        def cell(key: str) -> str:
            idx = mapping.get(key)
            if idx is None or idx >= len(row):
                return ""
            return str(row[idx]).strip()

        hid = cell("id")
        district = cell("district")

        row_errors: List[str] = []
        if not hid:
            row_errors.append("户号为空")
        if not district:
            row_errors.append("区为空")
        if hid and hid in seen:
            row_errors.append(
                f"户号“{hid}”在本名册中重复（首次出现于第 {seen[hid]} 行）"
            )
        elif hid:
            seen[hid] = line_no

        if row_errors:
            for err in row_errors:
                issues.append(f"第 {line_no} 行：{err}")
        else:
            records.append(RosterRecord(id=hid, district=district))

    if pending_first_data:
        handle_row(1, first_row)

    for row in reader:
        handle_row(reader.line_num, row)
        if len(issues) >= MAX_ISSUES:
            issues.append(f"错误过多，仅显示前 {MAX_ISSUES} 条……")
            break

    if not records and not issues:
        issues.append("名册只有表头，没有任何住户数据行")

    if issues:
        raise CsvValidationError(
            f"名册校验未通过（{len(issues)} 个问题），整批退回，未替换名册",
            issues,
        )

    return records


def roster_to_csv(records: List[RosterRecord]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["户号", "区"])
    for r in records:
        writer.writerow([r.id, r.district])
    return buf.getvalue()
